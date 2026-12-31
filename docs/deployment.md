# Deploying MALAMO

MALAMO runs as one container with a persistent volume for its SQLite databases and embedding cache, behind an HTTPS reverse proxy. `deploy/` holds a Docker Compose stack that runs it behind [Caddy](https://caddyserver.com) on a single VM. The live deployment, <https://malamo.duckdns.org>, runs on Google Compute Engine; [Deploying on Compute Engine](deploy-gce.md) walks through a setup. This page describes what any host needs.

The workspace can be public, with anonymous guest sessions, or private behind a shared password. Either way every investigation spends on the owner's Gemini key, so the provider's spending limits are the main financial control.

## What runs

- **Server.** `malamo-web` (Starlette and Uvicorn) serves the workspace and its API. The image installs the `gemini`, `web`, `a2a` and `compare` extras and listens on port 8080.
- **Research.** Live investigations use the adaptive Gemini agent. Its filing searches use hybrid retrieval (H1), with a keyword fallback that is disclosed when it is used. [Hybrid filing search](usage.md#hybrid-filing-search)
- **Comparisons.** The Compare page runs the comparison agent and an A2A server inside the same process. The server listens on a free loopback port with a one-time token and stops when the comparison ends. Its two runs are deleted afterwards, and the result is only kept in the visitor's tab.
- **Storage.** All persistent data lives in `MALAMO_DATA_DIR` (`/data` in the image):

  | Path | Contents |
  | --- | --- |
  | `history.sqlite` | Guest sessions, their saved reports and chats, and aggregate token usage |
  | `history.sqlite.runs.sqlite` | Adaptive run store (resume, trace, export) |
  | `embedding-cache/` | Gemini passage vectors, reused across runs |

SQLite on one volume means one instance. Do not run more than one container against the same data.

## Guest sessions

Every visitor works in an anonymous, temporary workspace. There are no accounts.

- **Per tab.** The first API request from a tab creates a session. Its random token lives in the tab's `sessionStorage` and is sent in the `X-MALAMO-Session` header. A refresh keeps the session; a new tab, or returning after closing the browser, starts an empty workspace. The server stores only a SHA-256 digest of the token.
- **Owned records.** Chats, saved reports, investigation runs and their checkpoints are recorded against the session that created them. Every endpoint that reads, changes, resumes or discusses one checks ownership on the server and answers 404 otherwise, so knowing an ID grants nothing. Records with no owner, including reports and chats created before sessions existed, are never served.
- **Lifetime.** A session ends after `MALAMO_SESSION_IDLE_MINUTES` without a request (default 30) or `MALAMO_SESSION_MAX_HOURS` after it started (default 8). **End session** in the sidebar, or on Saved reports on a phone, ends it at once. The browser then opens a new, empty workspace.
- **Cleanup.** Ending a session removes its access first, then deletes its chats, reports, runs and checkpoints. Expired sessions are swept the same way during ordinary requests, at most every five minutes; there is no background worker. An investigation or Explore answer that finishes after its session ended stores nothing. A report that two sessions produced identically (report IDs are content hashes) is kept until neither holds it.
- **Shared and persistent.** The SEC company directory, filing and embedding caches, and aggregate token counts are shared and kept. The token ledger holds counts, not questions or answers. The theme choice stays in the browser's `localStorage`, independent of the session.

Abuse limits are per client address and app-wide, and opening new sessions does not reset them: 20 new sessions an hour per address (400 overall), 12 research runs an hour per address (120 overall), three comparisons an hour per address (6 a day overall), one active research run or comparison per session and three at once overall, 60 Explore questions an hour per address (1,200 overall) and 600 company lookups an hour per address. A session holds at most 50 saved reports and 100 chats; deleting a chat frees its place. Request bodies over 1 MB are refused. The rate limits are in memory and reset when the process restarts.

### Public access and the shared password

`MALAMO_ACCESS_PASSWORD` and public guest access are alternatives. With the password set, every visitor must know it, and guest sessions still separate their workspaces. For a public workspace, leave the password unset and set `MALAMO_PUBLIC_ACCESS=1`; the server otherwise refuses to bind a public interface without a password.

## Configuration

| Variable | Kind | Purpose |
| --- | --- | --- |
| `GEMINI_API_KEY` | Secret | Gemini planning, synthesis, Explore and embeddings |
| `MALAMO_SEC_USER_AGENT` | Secret | Identifying name and contact for SEC requests, as SEC policy requires |
| `MALAMO_ACCESS_PASSWORD` | Secret, optional | Shared password (HTTP Basic, any user name). A public interface needs this or `MALAMO_PUBLIC_ACCESS`. |
| `MALAMO_PUBLIC_ACCESS` | Optional | `1` allows a public interface without a password, for anonymous guest sessions |
| `MALAMO_ALLOWED_HOSTS` | Required when hosted | Public hostname(s), comma-separated. Other hosts get HTTP 400. |
| `MALAMO_SESSION_IDLE_MINUTES`, `MALAMO_SESSION_MAX_HOURS` | Optional | Guest session lifetime (defaults 30 and 8) |
| `MALAMO_CLIENT_IP_HEADER` | Optional | A header the proxy always sets to the visitor address, used for rate limits. See [Reverse proxy](#reverse-proxy). |
| `FORWARDED_ALLOW_IPS` | Optional | Addresses Uvicorn trusts for `X-Forwarded-*` headers (default `127.0.0.1`). See [Reverse proxy](#reverse-proxy). |
| `MALAMO_DATA_DIR` | Set in the image | Persistent data directory (`/data`) |
| `MALAMO_HOST`, `PORT` | Set in the image | Bind address and port (`0.0.0.0`, `8080`) |
| `MALAMO_DAILY_GEMINI_REQUESTS` | Optional | Gemini requests allowed per UTC day, counted from the persistent usage ledger, so restarts do not reset it (default 500; 80 recommended for production). Requests past it are refused with a clear message. Embedding requests are not counted; each investigation caps its own. |
| `MALAMO_OPERATOR_TOKEN` | Secret, optional | Enables `GET /api/usage` (app-wide token and cost totals) for requests with `Authorization: Bearer <token>`. Without it the endpoint answers 404. |
| `MALAMO_MAX_GEMINI_REQUESTS` | Optional | Gemini request cap for the life of the process. Unset by default; use the daily limit on an always-on host. |
| `MALAMO_REQUEST_TOKEN_LIMIT` | Optional | Ceiling for one Explore request (default 24,000 estimated tokens). [Gemini usage](usage.md#gemini-usage) |
| `GEMINI_MODEL`, `GEMINI_EXPLORE_MODEL` | Optional | Model overrides |
| `MALAMO_RETRIEVAL=keyword` | Optional | Turns hybrid retrieval off |

## Container

The image runs as an unprivileged user (UID 10001) that can write only to `/data`, and has a Docker health check on `GET /healthz`, which answers without a password or session. In `deploy/compose.yaml` the app container also has a read-only root filesystem, no Linux capabilities, a 1 GB memory limit and rotated logs, and it is not published on any host port: only Caddy can reach it.

Settings come from `/etc/malamo/malamo.env` on the host (template: `deploy/malamo.env.example`), so secrets never enter the image or the repository. `.dockerignore` also keeps `.env`, `reports/` and local caches out of the build, so a new deployment starts with an empty data directory.

## Reverse proxy

`deploy/Caddyfile` meets these requirements; another proxy must too. The proxy terminates HTTPS and forwards to the app. It must:

- set `Host` to the public hostname listed in `MALAMO_ALLOWED_HOSTS`, and `X-Forwarded-Proto: https`, so the same-origin check compares `https` with `https`;
- give the app the real visitor address in a way a visitor cannot forge. Either replace any incoming `X-Forwarded-For` with the client address and set `FORWARDED_ALLOW_IPS` to the address the proxy connects from, or set a header such as `X-Real-IP` to the client address and name it in `MALAMO_CLIENT_IP_HEADER`. Do not use `FORWARDED_ALLOW_IPS=*` with a proxy that passes `X-Forwarded-For` through: Uvicorn then takes the first, client-supplied entry, and per-address limits can be bypassed (the app-wide limits still apply);
- send `Strict-Transport-Security`. The app sets its own Content Security Policy, `X-Frame-Options`, `X-Content-Type-Options` and `Referrer-Policy`;
- stream responses without buffering, so research progress appears as it happens;
- leave access logging off, or exclude request headers from it: they carry guest session tokens.

In the Compose stack, Caddy sets `X-Real-IP` to the connecting address (`MALAMO_CLIENT_IP_HEADER=x-real-ip`), and Uvicorn trusts forwarded headers only from the stack's private network.

## Cost

| Item | Estimate |
| --- | --- |
| Gemini, per investigation | about $0.03 of model requests (9 live runs cost $0.255 on December 9, 2026), plus about $0.01–0.02 the first time a filing is embedded |
| Gemini, per Explore turn | one or two requests, each within the per-request limit |

At the recommended production limit of 80 requests a day, Gemini spending is bounded at roughly $1 a day at the December 2026 average of about $0.011 a request, plus embeddings. Hosting cost depends on the VM and disk chosen. Prices change; set a budget alert on the billing account and keep the daily limit as the hard stop.

## Smoke test after deploy

Use one paid investigation, about $0.05.

1. **Hosted checks (free).** `/healthz` returns `ok`. `/api/config` shows `gemini_configured: true` and `live_configured: true` (with a password set, it first returns 401 without it). `/api/reports` without a session returns 401. Two browser windows show separate, empty workspaces.
2. **One live investigation.** In Research, run Microsoft: *"What did Microsoft say drove cash from operations in fiscal 2025?"*. The activity shows **Gemini research agent**.
3. **Hybrid retrieval actually ran.** In the report, open **Research steps**. Each filing search reads **Keyword and semantic search**, not *Keyword search only*. In the API, `GET /api/reports/<report_id>` shows `retrieval: "hybrid"` on each filing-search entry of `report.agent.actions`, and the report notes contain no keyword-fallback note. A fixed-plan run or a run without filing searches proves nothing here; the question above needs a management-discussion search.
4. **Persistence.** `docker compose exec app ls /data /data/embedding-cache` shows the databases and cache files. Run the same question again: the run is faster, and the cache does not grow.
5. **Restart.** `docker compose restart app`. In the same tab, the saved report and its trace reopen.

If step 3 shows the fallback, the report note gives the reason, for example a timeout on a cold filing. Rerun once: the background embedding should have warmed the cache.

## Known limits

- Guest workspaces are temporary by design. Visitors must download reports they want to keep.
- Rate limits are per process, in memory, and keyed by client address; addresses shared by many people share a limit, and a determined visitor with many addresses can exceed it. The daily Gemini limit counts requests, not dollars, and is checked before each send, so concurrent requests can pass it by a few.
- The session token is readable by the page's own scripts. A strict Content Security Policy (scripts from the site only) limits that exposure. A duplicated tab copies `sessionStorage`, so it shares the original tab's session.
- Records created before guest sessions stay in the database but are never served.
- Single instance with SQLite. Disk snapshots also capture guest data up to eight hours old, so keep their retention short.
- The documented retrieval limits still apply. H1 has not been compared with keyword ranking inside the agent, live or on held-out data. [ADR 0010](decisions/0010-rrf-hybrid-retrieval.md)
