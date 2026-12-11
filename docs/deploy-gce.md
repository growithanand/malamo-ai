# Deploying on Compute Engine

This guide sets up MALAMO on one Google Compute Engine VM: Docker runs the app and Caddy from `deploy/compose.yaml`, Caddy serves HTTPS, and the data stays on the VM's persistent disk. Read [Deploying MALAMO](deployment.md) first for the settings, guest sessions and limits.

Commands marked *local* run on your computer with the [gcloud CLI](https://cloud.google.com/sdk/docs/install); the rest run on the VM over SSH. Replace `PROJECT_ID`, the region and zone, and `malamo.example.com` with your own values.

## 1. Before you start

- A Google Cloud project with billing (your credits apply to it) and the Compute Engine API enabled.
- A domain name whose DNS you control. Caddy needs it to obtain a certificate.
- A Gemini API key, ideally in its own project or restricted to the Generative Language API, and an SEC user agent (`MALAMO contact@your-domain.example`).
- **Spending controls.** In Cloud Billing, create a budget with alerts at, for example, 50%, 90% and 100% of what you are willing to spend each month. A budget only alerts; it does not stop spending. The hard stop is `MALAMO_DAILY_GEMINI_REQUESTS` (recommended for production: 80 a day, as in the environment template; the application default is 500). If you use the Gemini API through AI Studio, also set its project spend limit.

## 2. Create the VM (*local*)

```sh
gcloud config set project PROJECT_ID
gcloud services enable compute.googleapis.com

gcloud compute addresses create malamo-ip --region=us-central1

gcloud compute instances create malamo \
  --zone=us-central1-a \
  --machine-type=e2-small \
  --image-family=debian-12 --image-project=debian-cloud \
  --boot-disk-size=20GB --boot-disk-type=pd-balanced \
  --address=malamo-ip \
  --tags=malamo-web \
  --shielded-secure-boot --shielded-vtpm --shielded-integrity-monitoring
```

- **Size.** `e2-small` (2 shared vCPUs, 2 GB) is enough: in a local test the app used about 45 MB and Caddy about 17 MB when idle, and the app container is limited to 1 GB. Investigations are capped at three at once.
- **Disk.** The boot disk is a persistent disk; Docker keeps the app's volume on it, so data survives restarts and VM stops. 20 GB leaves room for images and the embedding cache.
- **Address.** The reserved static address keeps DNS stable. External IPv4 addresses are billed while reserved.

## 3. Firewall (*local*)

Allow web traffic to the VM, and SSH only through Identity-Aware Proxy:

```sh
gcloud compute firewall-rules create malamo-web \
  --network=default --direction=INGRESS --action=ALLOW \
  --rules=tcp:80,tcp:443,udp:443 --source-ranges=0.0.0.0/0 --target-tags=malamo-web

gcloud compute firewall-rules create malamo-ssh-iap \
  --network=default --direction=INGRESS --action=ALLOW \
  --rules=tcp:22 --source-ranges=35.235.240.0/20 --target-tags=malamo-web
```

The default network also has a `default-allow-ssh` rule open to the whole internet. Once IAP SSH works, delete it or narrow it: `gcloud compute firewall-rules delete default-allow-ssh`. Port 8080 is never opened; the app is reachable only through Caddy.

## 4. DNS

Create an `A` record for `malamo.example.com` pointing to the static address (`gcloud compute addresses describe malamo-ip --region=us-central1 --format='value(address)'`). Wait until it resolves before starting Caddy, or certificate issuance will fail and retry.

## 5. Install Docker (on the VM)

```sh
gcloud compute ssh malamo --zone=us-central1-a --tunnel-through-iap   # local

sudo apt-get update && sudo apt-get install -y ca-certificates curl git unattended-upgrades
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
  https://download.docker.com/linux/debian $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo docker run --rm hello-world
```

`unattended-upgrades` installs Debian security updates automatically.

## 6. Code and configuration (on the VM)

```sh
sudo git clone https://github.com/growithanand/malamo-ai.git /opt/malamo   # or copy it with gcloud compute scp
cd /opt/malamo

sudo install -d -m 700 /etc/malamo
sudo install -m 600 deploy/malamo.env.example /etc/malamo/malamo.env
sudo nano /etc/malamo/malamo.env        # add the key, user agent, domain and an operator token

echo "MALAMO_DOMAIN=malamo.example.com" | sudo tee deploy/.env
```

- `/etc/malamo/malamo.env` holds the secrets. Only root can read it; Docker passes it to the app container at start. It is never in the image or the repository.
- `deploy/.env` holds only the domain, which Caddy needs. Git ignores it.
- Generate the operator token with `openssl rand -hex 32`.
- For a private workspace, remove `MALAMO_PUBLIC_ACCESS=1` and set `MALAMO_ACCESS_PASSWORD` instead.

## 7. Start

```sh
cd /opt/malamo/deploy
TAG=$(sudo git rev-parse --short HEAD)
sudo docker build --pull --no-cache -t malamo:$TAG ..
sudo MALAMO_IMAGE_TAG=$TAG docker compose up -d --no-build
sudo docker compose ps                  # app should be "healthy"
sudo docker compose logs -f caddy       # watch the certificate being issued
```

Build every production release with `--pull --no-cache`. It fetches the current base image and applies Debian's pending security updates again; a cached build would reuse the earlier ones.

Then open `https://malamo.example.com` and run the [smoke test](deployment.md#smoke-test-after-deploy). Docker restarts both containers after a crash or a VM reboot.

## 8. Monitoring

- **Health.** In Cloud Monitoring, create an uptime check for `https://malamo.example.com/healthz` with an email alert.
- **Logs.** `sudo docker compose logs --since 1h app`. Logs rotate at 10 MB, three files per container. Caddy's access log is off because request headers carry guest session tokens.
- **Usage.** `curl -s -H "Authorization: Bearer $TOKEN" https://malamo.example.com/api/usage` shows today's Gemini requests, tokens and estimated cost.
- **Disk.** `df -h /` and `sudo docker system df`. Remove old images with `sudo docker image prune` after keeping the last few tags for rollback.

## 9. Updates and rollback

```sh
cd /opt/malamo/deploy && sudo git pull
TAG=$(sudo git rev-parse --short HEAD)
sudo docker build --pull --no-cache -t malamo:$TAG ..
sudo MALAMO_IMAGE_TAG=$TAG docker compose up -d --no-build
```

Each build is tagged with its commit, so earlier images stay on the VM. To roll back, start a previous tag without rebuilding:

```sh
sudo docker image ls malamo                    # find the previous tag
sudo MALAMO_IMAGE_TAG=<tag> docker compose up -d --no-build
```

The data volume is kept across updates. Database changes so far only add tables, so an older image still opens newer data.

## 10. Backups

Guest data is temporary by design, and the filing and embedding caches can be rebuilt, so backups are optional. If you want them, use a short snapshot schedule: snapshots also capture guest data up to eight hours old.

```sh
gcloud compute resource-policies create snapshot-schedule malamo-daily \
  --region=us-central1 --daily-schedule --start-time=04:00 --max-retention-days=7
gcloud compute disks add-resource-policies malamo \
  --zone=us-central1-a --resource-policies=malamo-daily
```

## Shutting down

`sudo docker compose down` stops the app and keeps its data. To stop paying for the VM, delete it and release the address: `gcloud compute instances delete malamo --zone=us-central1-a` and `gcloud compute addresses delete malamo-ip --region=us-central1`.
