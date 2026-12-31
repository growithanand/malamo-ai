# Deploying on Compute Engine

This is how MALAMO is deployed at <https://malamo.duckdns.org>: one Compute Engine VM runs the app and Caddy with Docker Compose. Release images are built on a developer machine, tagged with the Git commit, and stored in a private Artifact Registry repository. The VM pulls them with its own service account. Read [Deploying MALAMO](deployment.md) first for the settings, guest sessions and limits.

Commands marked *local* run on your computer with the [gcloud CLI](https://cloud.google.com/sdk/docs/install) and Docker; the rest run on the VM over SSH. The values below are the ones used for the live deployment. Replace them with your own.

```sh
PROJECT_ID=malamo-ai
REGION=europe-west3
ZONE=europe-west3-a
REPO=malamo                      # Artifact Registry repository
VM=malamo-server
VM_SA=malamo-vm                  # the VM's service account
DOMAIN=malamo.duckdns.org
```

## What is deployed

| Part | Setting |
| --- | --- |
| VM | `e2-medium`, Debian 12, 20 GB boot disk, Shielded VM (secure boot, vTPM, integrity monitoring) |
| Address | A reserved static external IPv4 address, `malamo-ip` |
| Hostname | A DuckDNS name with an `A` record for that address |
| Images | A private Docker repository in Artifact Registry, with vulnerability scanning active |
| Image access | The VM's service account has `roles/artifactregistry.reader` on that repository only |
| Service account | `malamo-vm`, also holding `roles/logging.logWriter` and `roles/monitoring.metricWriter` on the project |
| Administration | SSH through Identity-Aware Proxy only. OS Login with two-step verification is enforced on the VM |
| Firewall | TCP 80 and 443 to the VM, and TCP 22 from IAP's range. The default SSH and RDP rules are disabled. Port 8080 is not open |
| Runtime | Docker Compose: the app container (non-root, read-only filesystem, no capabilities, 1 GB memory limit) and Caddy |
| Secrets | `/etc/malamo/malamo.env`, in a directory with mode 700 and a file with mode 600. Not in the image or the repository |
| Registry login | A short-lived token from the VM's service account, used for the pull and then discarded. No stored key |

Releases are built and deployed by hand. There is no CI/CD pipeline, autoscaling, load balancer or Secret Manager integration.

## 1. Before you start

- A Google Cloud project with billing and these APIs enabled: Compute Engine, Artifact Registry and Container Scanning.
- A [DuckDNS](https://www.duckdns.org) subdomain, or another domain whose DNS you control. Caddy needs it to obtain a certificate.
- A Gemini API key, ideally in its own project or restricted to the Generative Language API, and an SEC user agent (`MALAMO contact@your-domain.example`).
- Docker, gcloud and Git on your computer.
- **Spending controls.** In Cloud Billing, create a budget with alerts at, for example, 50%, 90% and 100% of what you are willing to spend each month. A budget only alerts; it does not stop spending. The hard stop is `MALAMO_DAILY_GEMINI_REQUESTS` (recommended for production: 80 a day, as in the environment template; the application default is 500). If you use the Gemini API through AI Studio, also set its project spend limit.

## 2. Identity, network and registry (*local*)

```sh
gcloud config set project $PROJECT_ID
gcloud services enable compute.googleapis.com artifactregistry.googleapis.com containerscanning.googleapis.com

# The VM's identity, with only what it needs
gcloud iam service-accounts create $VM_SA --display-name=$VM_SA
for role in roles/logging.logWriter roles/monitoring.metricWriter; do
  gcloud projects add-iam-policy-binding $PROJECT_ID \
    --member=serviceAccount:$VM_SA@$PROJECT_ID.iam.gserviceaccount.com --role=$role
done

# Private image repository; scanning covers every image pushed to it
gcloud artifacts repositories create $REPO \
  --repository-format=docker --location=$REGION --description="MALAMO images"
gcloud artifacts repositories add-iam-policy-binding $REPO --location=$REGION \
  --member=serviceAccount:$VM_SA@$PROJECT_ID.iam.gserviceaccount.com \
  --role=roles/artifactregistry.reader

# Static address
gcloud compute addresses create malamo-ip --region=$REGION
```

The reader role is granted on the repository, not the project, so the VM can pull these images and nothing else.

Firewall. The `http-server` and `https-server` tags are the ones the default network's HTTP and HTTPS rules use; create those rules if your network does not have them.

```sh
gcloud compute firewall-rules create allow-ssh-iap \
  --network=default --direction=INGRESS --action=ALLOW \
  --rules=tcp:22 --source-ranges=35.235.240.0/20

gcloud compute firewall-rules update default-allow-ssh --disabled
gcloud compute firewall-rules update default-allow-rdp --disabled
```

UDP 443 is not opened, so browsers use HTTP/1.1 or HTTP/2 over TCP.

## 3. Create the VM (*local*)

```sh
gcloud compute instances create $VM \
  --zone=$ZONE \
  --machine-type=e2-medium \
  --image-family=debian-12 --image-project=debian-cloud \
  --boot-disk-size=20GB \
  --address=malamo-ip \
  --tags=http-server,https-server \
  --service-account=$VM_SA@$PROJECT_ID.iam.gserviceaccount.com \
  --scopes=cloud-platform \
  --metadata=enable-oslogin=true,enable-oslogin-2fa=true \
  --shielded-secure-boot --shielded-vtpm --shielded-integrity-monitoring
```

- **Access scope.** `cloud-platform` lets the service account use any API its IAM roles allow, so IAM is the control. The roles above are the only ones it holds.
- **Administrators** need OS Login and IAP tunnel roles (for example `roles/compute.osAdminLogin` and `roles/iap.tunnelResourceAccessor`) on the project or instance, and a second factor on their Google account.
- **Disk.** The boot disk is a persistent disk. Docker keeps the app's data volume on it, so data survives restarts and VM stops.

## 4. DNS

Point the DuckDNS name at the static address (`gcloud compute addresses describe malamo-ip --region=$REGION --format='value(address)'`) and wait until it resolves. The address is reserved, so no dynamic-DNS updater is needed. Caddy's certificate request fails and retries if the name does not resolve yet.

## 5. Build and publish a release (*local*)

Commit and push the change first, so the tag identifies exactly what was built.

```sh
TAG=$(git rev-parse --short=12 HEAD)
IMAGE=$REGION-docker.pkg.dev/$PROJECT_ID/$REPO/malamo:$TAG

gcloud auth configure-docker $REGION-docker.pkg.dev
docker build --pull --no-cache -t $IMAGE .
docker push $IMAGE
```

Build every production release with `--pull --no-cache`. It fetches the current base image and applies Debian's pending security updates again; a cached build would reuse the earlier ones.

Artifact Registry scans the image after the push. Read the result in the console, or with:

```sh
gcloud artifacts docker images describe $IMAGE --show-package-vulnerability
```

Findings for which Debian has published no fix, such as those in Perl, ACL, attr and OpenSSL in the base image, remain until it does.

## 6. Prepare the VM

```sh
gcloud compute ssh $VM --zone=$ZONE --tunnel-through-iap   # local; asks for your second factor
```

Install Docker:

```sh
sudo apt-get update && sudo apt-get install -y ca-certificates curl git unattended-upgrades
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
  https://download.docker.com/linux/debian $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

`unattended-upgrades` installs Debian security updates on the VM.

Fetch the deployment files. They contain no secrets, and the app image comes from the registry, not from this checkout.

```sh
sudo git clone https://github.com/growithanand/malamo-ai.git /opt/malamo
```

The VM has no Docker credentials of its own. Step 8 logs in with a short-lived token from the VM's service account for the pull, then logs out.

## 7. Protected runtime configuration (on the VM)

```sh
cd /opt/malamo
sudo install -d -m 700 /etc/malamo
sudo install -m 600 deploy/malamo.env.example /etc/malamo/malamo.env
sudo nano /etc/malamo/malamo.env        # key, SEC user agent, allowed host, operator token

echo "MALAMO_DOMAIN=malamo.duckdns.org" | sudo tee deploy/.env
```

- `/etc/malamo/malamo.env` holds the secrets. Only root can read it; Docker passes it to the app container at start. It is never in the image or the repository.
- `deploy/.env` holds only the domain, which Caddy needs. Git ignores it.
- Set `MALAMO_ALLOWED_HOSTS` to the public hostname.
- Generate the operator token with `openssl rand -hex 32`.
- For a private workspace, remove `MALAMO_PUBLIC_ACCESS=1` and set `MALAMO_ACCESS_PASSWORD` instead.

## 8. Start

**Point Compose at the registry image.** The repository's `deploy/compose.yaml` builds the image locally. The deployed copy on the VM differs in two ways: the `build: ..` line is removed, and the `image` line names the release in the registry.

```yaml
services:
  app:
    # build: ..                      (removed)
    image: europe-west3-docker.pkg.dev/malamo-ai/malamo/malamo:<release tag>
```

Use the 12-character commit tag you pushed in step 5, for example `942bc9a64e26`. The image is used under its registry name; it is not retagged.

**Pull and start.** Docker authenticates to Artifact Registry with the VM service account's access token, which the metadata server issues. No `gcloud` credential helper is configured, and no long-lived key exists.

```sh
cd /opt/malamo/deploy

curl -fsS -H "Metadata-Flavor: Google" \
  http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])' \
  | sudo docker login -u oauth2accesstoken --password-stdin \
  https://europe-west3-docker.pkg.dev

sudo docker compose config --quiet                       # the edited file is valid
sudo docker compose pull
sudo docker logout europe-west3-docker.pkg.dev           # the token is not kept on disk
sudo docker compose up -d --no-build
sudo docker compose ps                                   # app should be "healthy"
sudo docker compose logs -f caddy                        # watch the certificate being issued
```

The token lasts about an hour, so log in again for each pull. Only the pull needs it; the running containers do not.

Caddy obtains and renews the certificate for `MALAMO_DOMAIN` from Let's Encrypt, redirects HTTP to HTTPS and sends `Strict-Transport-Security`. It sets the visitor's address in `X-Real-IP`, replacing any value the client sent, and the app trusts forwarded headers only from the Compose network. Docker restarts both containers after a crash or a VM reboot.

Then open `https://malamo.duckdns.org`.

## 9. Validation

Checked on the live deployment from outside: the name resolves to the reserved address, HTTPS answers with the security headers, HTTP redirects to HTTPS, port 8080 is unreachable, and `/api/usage` answers 404 without the operator token.

**Hybrid retrieval in production.** On December 31, 2026, the [smoke test](deployment.md#smoke-test-after-deploy) question about Microsoft was run on the live site. The filing search used hybrid retrieval without the keyword fallback. The run answered both parts of the question with 3 Gemini requests and 2 tool calls in 21.0 seconds. The persistence and restart steps of the smoke test were not part of this check.

## 10. Monitoring

- **Health.** In Cloud Monitoring, create an uptime check for `https://malamo.duckdns.org/healthz` with an email alert.
- **Logs.** `sudo docker compose logs --since 1h app`. Logs rotate at 10 MB, three files per container. Caddy's access log is off because request headers carry guest session tokens.
- **Usage.** `curl -s -H "Authorization: Bearer $TOKEN" https://malamo.duckdns.org/api/usage` shows today's Gemini requests, tokens and estimated cost.
- **Disk.** `df -h /` and `sudo docker system df`. Remove old images with `sudo docker image prune` after keeping the last few tags for rollback.
- **Registry.** The repository has no cleanup policy, so every pushed tag is kept.

## 11. Updates and rollback

To update, build and push the new commit on your computer (step 5), then on the VM change the tag in `deploy/compose.yaml` and repeat the login, pull and start commands of step 8:

```sh
cd /opt/malamo/deploy
TAG=<the new tag>
sudo sed -i -E "s#(malamo/malamo):[0-9a-f]{12}#\1:$TAG#" compose.yaml
grep 'image: europe-west3' compose.yaml                  # confirm the tag
# log in as in step 8, then:
sudo docker compose config --quiet
sudo docker compose pull
sudo docker logout europe-west3-docker.pkg.dev
sudo docker compose up -d --no-build
```

The VM's `compose.yaml` is a local edit of the repository file, so `git pull` in `/opt/malamo` reports a conflict for it. Update the checkout only when the deployment files change, and keep a copy of the edited file (`sudo git stash` or a copy beside it) before you do.

Every release stays in the registry under its commit tag, so a rollback is the same steps with an earlier tag (`gcloud artifacts docker tags list $REGION-docker.pkg.dev/$PROJECT_ID/$REPO/malamo` lists them). The data volume is kept across updates. Database changes so far only add tables, so an older image still opens newer data.

## 12. Backups

Guest data is temporary by design, and the filing and embedding caches can be rebuilt, so backups are optional. If you want them, use a short snapshot schedule: snapshots also capture guest data up to eight hours old.

```sh
gcloud compute resource-policies create snapshot-schedule malamo-daily \
  --region=$REGION --daily-schedule --start-time=04:00 --max-retention-days=7
gcloud compute disks add-resource-policies $VM \
  --zone=$ZONE --resource-policies=malamo-daily
```

## Shutting down

`sudo docker compose down` stops the app and keeps its data. To stop paying for the VM, delete it and release the address: `gcloud compute instances delete $VM --zone=$ZONE` and `gcloud compute addresses delete malamo-ip --region=$REGION`. The registry repository is billed for storage until it is deleted.
