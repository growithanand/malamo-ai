# Deploying MALAMO

MALAMO runs as a single small container on [Fly.io](https://fly.io), with a persistent volume for its SQLite databases and embedding cache. It can run as a public demo with anonymous guest sessions, or behind a shared password. Either way every investigation spends on the owner's Gemini key, so the provider's spending limits are the main financial control.

## What runs

- **Server.** `malamo-web` (Starlette and Uvicorn) serves the workspace and its API. The image installs the `gemini` and `web` extras.
- **Research.** Live investigations use the adaptive Gemini agent. Its filing searches use hybrid retrieval (H1), with a keyword fallback that is disclosed when it is used. [Hybrid filing search](usage.md#hybrid-filing-search)
- **Storage.** All persistent data lives in `MALAMO_DATA_DIR` (`/data`, the Fly volume):

  | Path | Contents |
  | --- | --- |
  | `history.sqlite` | Guest sessions, their saved reports and chats, and aggregate token usage |
  | `history.sqlite.runs.sqlite` | Adaptive run store (resume, trace, export) |
  | `embedding-cache/` | Gemini passage vectors, reused across runs |

SQLite on one volume means one machine. Do not scale past one instance.

## Guest sessions

Every visitor works in an anonymous, temporary workspace. There are no accounts.

- **Per tab.** The first API request from a tab creates a session. Its random token lives in the tab's `sessionStorage` and is sent in the `X-MALAMO-Session` header. A refresh keeps the session; a new tab, or returning after closing the browser, starts an empty workspace. The server stores only a SHA-256 digest of the token.
- **Owned records.** Chats, saved reports, investigation runs and their checkpoints are recorded against the session that created them. Every endpoint that reads, changes, resumes or discusses one checks ownership on the server and answers 404 otherwise, so knowing an ID grants nothing. Records with no owner, including reports and chats created before sessions existed, are never served.
- **Lifetime.** A session ends after `MALAMO_SESSION_IDLE_MINUTES` without a request (default 30) or `MALAMO_SESSION_MAX_HOURS` after it started (default 8). **End session** in the sidebar, or on Saved reports on a phone, ends it at once. The browser then opens a new, empty workspace.
- **Cleanup.** Ending a session removes its access first, then deletes its chats, reports, runs and checkpoints. Expired sessions are swept the same way during ordinary requests, at most every five minutes; there is no background worker. An investigation or Explore answer that finishes after its session ended stores nothing. A report that two sessions produced identically (report IDs are content hashes) is kept until neither holds it.
- **Shared and persistent.** The SEC company directory, filing and embedding caches, and aggregate token counts are shared and kept. The token ledger holds counts, not questions or answers. The theme choice stays in the browser's `localStorage`, independent of the session.

Abuse limits are per client address and app-wide, and opening new sessions does not reset them: 20 new sessions an hour per address (400 overall), 12 research runs an hour per address (120 overall), one active research run per session and three at once overall, 60 Explore questions an hour per address (1,200 overall) and 600 company lookups an hour per address. The limits are in memory and reset when the process restarts.

### Public access and the shared password

`MALAMO_ACCESS_PASSWORD` and public guest access are alternatives. With the password set, every visitor must know it, and guest sessions still separate their workspaces. For a public demo, leave the password unset and set `MALAMO_PUBLIC_ACCESS=1`; the server otherwise refuses to bind a public interface without a password.

Behind Fly's proxy, set `MALAMO_CLIENT_IP_HEADER=fly-client-ip` so limits apply to the real visitor address. `X-Forwarded-For` can be set by the client and is not used for limits.

## Configuration

| Variable | Kind | Purpose |
| --- | --- | --- |
| `GEMINI_API_KEY` | Secret | Gemini planning, synthesis, Explore and embeddings |
| `MALAMO_SEC_USER_AGENT` | Secret | Identifying name and contact for SEC requests, as SEC policy requires |
| `MALAMO_ACCESS_PASSWORD` | Secret, optional | Shared password (HTTP Basic, any user name). A public interface needs this or `MALAMO_PUBLIC_ACCESS`. |
| `MALAMO_PUBLIC_ACCESS` | Env, optional | `1` allows a public interface without a password, for anonymous guest sessions |
| `MALAMO_SESSION_IDLE_MINUTES`, `MALAMO_SESSION_MAX_HOURS` | Env, optional | Guest session lifetime (defaults 30 and 8) |
| `MALAMO_CLIENT_IP_HEADER` | Env, optional | Header the proxy sets with the visitor address, for rate limits (`fly-client-ip` on Fly) |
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
fly secrets set GEMINI_API_KEY=... MALAMO_SEC_USER_AGENT="MALAMO you@example.com"
# public demo: MALAMO_PUBLIC_ACCESS = "1" under [env]; private: fly secrets set MALAMO_ACCESS_PASSWORD=...
# set MALAMO_ALLOWED_HOSTS = "<app>.fly.dev" under [env] in fly.toml
fly deploy
```

`/healthz` answers without a password or session for Fly's health check. Machines stop when idle and start on the next request. The first request after a stop takes a few seconds.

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

1. **Hosted checks (free).** `/healthz` returns `ok`. `/api/config` shows `gemini_configured: true` and `live_configured: true` (with a password set, it first returns 401 without it). `/api/reports` without a session returns 401. Two browser windows show separate, empty workspaces.
2. **One live investigation.** In Research, run Microsoft: *"What did Microsoft say drove cash from operations in fiscal 2025?"*. The activity shows **Gemini research agent**.
3. **Hybrid retrieval actually ran.** In the report's run section, each filing-search step reads **· hybrid search**, not *keyword search only*. In the API, `GET /api/reports/<report_id>` shows `retrieval: "hybrid"` on each filing-search entry of `report.agent.actions`, and the report notes contain no keyword-fallback note. A fixed-plan run or a run without filing searches proves nothing here; the question above needs a management-discussion search.
4. **Persistence.** `fly ssh console -C "ls /data /data/embedding-cache"` shows the databases and cache files. Run the same question again: the run is faster, and the cache does not grow.
5. **Restart.** `fly machine restart`. In the same tab, the saved report and its trace reopen.

If step 3 shows the fallback, the report note gives the reason, for example a timeout on a cold filing. Rerun once: the background embedding should have warmed the cache.

## Known limits

- Guest workspaces are temporary by design. Visitors must download reports they want to keep.
- Rate limits are per process, in memory, and keyed by client address; addresses shared by many people share a limit, and a determined visitor with many addresses can exceed it. Set spending limits on the Gemini API project; MALAMO records token usage but does not enforce a spending budget. The optional request-count cap is per process and resets on restart.
- The session token is readable by the page's own scripts. A strict Content Security Policy (scripts from the site only) limits that exposure. A duplicated tab copies `sessionStorage`, so it shares the original tab's session.
- Records created before guest sessions stay in the database but are never served. Delete `history.sqlite` before a public deployment if they are not needed.
- Single instance with SQLite. No backups beyond Fly's volume snapshots.
- The documented retrieval limits still apply. H1 has not been compared with keyword ranking inside the agent, live or on held-out data. [ADR 0010](decisions/0010-rrf-hybrid-retrieval.md)
