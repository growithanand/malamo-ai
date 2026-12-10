# Deploying MALAMO

MALAMO runs as a single small container on [Fly.io](https://fly.io), with a persistent volume for its SQLite databases and embedding cache. A shared password protects the hosted workspace, because every investigation spends on the owner's Gemini key.

## What runs

- **Server.** `malamo-web` (Starlette and Uvicorn) serves the workspace and its API. The image installs the `gemini` and `web` extras.
- **Research.** Live investigations use the adaptive Gemini agent. Its filing searches use hybrid retrieval (H1), with a keyword fallback that is disclosed when it is used. [Hybrid filing search](usage.md#hybrid-filing-search)
- **Storage.** All persistent data lives in `MALAMO_DATA_DIR` (`/data`, the Fly volume):

  | Path | Contents |
  | --- | --- |
  | `history.sqlite` | Saved reports |
  | `history.sqlite.runs.sqlite` | Adaptive run store (resume, trace, export) |
  | `embedding-cache/` | Gemini passage vectors, reused across runs |

SQLite on one volume means one machine. Do not scale past one instance.

## Configuration

| Variable | Kind | Purpose |
| --- | --- | --- |
| `GEMINI_API_KEY` | Secret | Gemini planning, synthesis, Explore and embeddings |
| `MALAMO_SEC_USER_AGENT` | Secret | Identifying name and contact for SEC requests, as SEC policy requires |
| `MALAMO_ACCESS_PASSWORD` | Secret | Shared password (HTTP Basic, any user name). The server refuses to bind a public interface without it. |
| `MALAMO_ALLOWED_HOSTS` | Env | Public hostname(s), comma-separated, e.g. `malamo.fly.dev`. Other hosts get HTTP 400. |
| `MALAMO_DATA_DIR` | Env | Persistent data directory (`/data`) |
| `MALAMO_MAX_GEMINI_REQUESTS` | Env, optional | Opt-in Gemini request cap per process. Unset by default, so only the provider's spending limits apply. When set, it resets when the process restarts. |
| `MALAMO_REQUEST_TOKEN_LIMIT` | Env, optional | Ceiling for one Explore request (default 24,000 estimated tokens). [Gemini usage](usage.md#gemini-usage) |
| `MALAMO_HOST`, `PORT` | Env | Bind address and port (`0.0.0.0`, `8080` in the image) |
| `FORWARDED_ALLOW_IPS` | Env | `*` on Fly, so the same-origin check sees `https` from the proxy |
| `GEMINI_MODEL`, `GEMINI_EXPLORE_MODEL` | Env, optional | Model overrides |
| `MALAMO_RETRIEVAL=keyword` | Env, optional | Turns hybrid retrieval off |

Secrets go in `fly secrets set`, never in `fly.toml` or the image. `.dockerignore` keeps `.env`, `reports/` and local caches out of the build.

## Deploy

```sh
fly launch --copy-config --no-deploy        # choose the app name and region; updates fly.toml
fly volumes create malamo_data --size 1     # same region as the app
fly secrets set GEMINI_API_KEY=... MALAMO_SEC_USER_AGENT="MALAMO you@example.com" MALAMO_ACCESS_PASSWORD=...
# set MALAMO_ALLOWED_HOSTS = "<app>.fly.dev" under [env] in fly.toml
fly deploy
```

`/healthz` answers without the password for Fly's health check. Machines stop when idle and start on the next request. The first request after a stop takes a few seconds.

## Cost

| Item | Estimate |
| --- | --- |
| Machine (shared-cpu-1x, 512 MB), billed only while running | about $3.30 a month if always on; usually much less with auto-stop |
| Volume, 1 GB | about $0.15 a month |
| Gemini, per investigation | about $0.03 of model requests (9 live runs cost $0.255 on December 9, 2026), plus about $0.01–0.02 the first time a filing is embedded |
| Gemini, per Explore turn | one or two requests, each within the per-request limit |

Expected total for a portfolio app with light traffic: **about $1–5 a month for hosting** plus a few cents per investigation. Prices are approximate and change. Check Fly's and Google's pricing pages, and set a budget alert on the Gemini API project.

## Smoke test after deploy

Use one paid investigation, about $0.05.

1. **Hosted checks (free).** `/healthz` returns `ok`. `/api/config` returns 401 without the password. With the password, it shows `gemini_configured: true` and `live_configured: true`.
2. **One live investigation.** In Research, run Microsoft: *"What did Microsoft say drove cash from operations in fiscal 2025?"*. The activity shows **Gemini research agent**.
3. **Hybrid retrieval actually ran.** In the report's run section, each filing-search step reads **· hybrid search**, not *keyword search only*. In the API, `GET /api/reports/<report_id>` shows `retrieval: "hybrid"` on each filing-search entry of `report.agent.actions`, and the report notes contain no keyword-fallback note. A fixed-plan run or a run without filing searches proves nothing here; the question above needs a management-discussion search.
4. **Persistence.** `fly ssh console -C "ls /data /data/embedding-cache"` shows the databases and cache files. Run the same question again: the run is faster, and the cache does not grow.
5. **Restart.** `fly machine restart`. The saved report and its trace reopen.

If step 3 shows the fallback, the report note gives the reason, for example a timeout on a cold filing. Rerun once: the background embedding should have warmed the cache.

## Known limits

- One shared password and one shared workspace: everyone with the password sees the same chats and reports. There are no per-user accounts or quotas. Set spending limits on the Gemini API project; MALAMO records token usage but does not enforce a spending budget. The optional request-count cap is per process and resets on restart.
- Single instance with SQLite. No backups beyond Fly's volume snapshots.
- The documented retrieval limits still apply. H1 has not been compared with keyword ranking inside the agent, live or on held-out data. [ADR 0010](decisions/0010-rrf-hybrid-retrieval.md)
