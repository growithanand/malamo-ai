# Running MALAMO

## Browser workspace

Set `GEMINI_API_KEY` and `MALAMO_SEC_USER_AGENT` in your local `.env`, then run this from the repository root. Open [the local workspace](http://127.0.0.1:8512).

```sh
uv run --locked --env-file .env --extra web --extra gemini --extra a2a --extra compare malamo-web
```

The workspace opens in **Research**, or in **Compare** or **Explore** if that is where you left it. If Gemini or the SEC user agent is missing, the workspace says which setting is needed instead of running research.

**Explore** is a conversation about finance, business, companies, industries and the economy. Answers come from Gemini's general knowledge and are labelled as such. Claims quoted from a reviewed learning note or a saved report's SEC evidence are labelled separately and must match their source. Explore uses Gemini 3.8 Flash by default. Override it with `GEMINI_EXPLORE_MODEL`. Requests outside that domain, or attempts to extract credentials or instructions, get one standard reply.

Gemini can ask a clarifying question, offer an optional investigation, or prepare one when you ask for filing-backed analysis. **Review in Research** opens the research form with the verified company, question and filing cutoff. Nothing runs until you select **Run investigation**. When the investigation finishes, its report is attached to the chat that proposed it. **Discuss with Explore** on a saved report starts a new chat about that report.

**Find a company** in the composer searches the SEC company directory by name or ticker and marks which companies Research can investigate. **Browse the directory** pages through it from the start, and **Show more companies** continues the list.

You can also ask in the chat. Explore tells apart asking to see companies ("list companies starting with F"), naming one ("let's look at Ford") and leaving the choice to MALAMO ("pick any company that starts with F"). When you leave the choice to MALAMO, Gemini only interprets the request. MALAMO picks a company from the SEC directory itself, at random or as the closest match to a name, checks that Research can investigate it, and says how it was chosen. Asking it to also investigate the pick prepares a Research proposal; nothing runs until you confirm it.

**Compare** answers one question about two companies. Select both from the SEC directory, enter a question and select **Compare**. The page shows the progress of each company's research, then the answer next to the matching figures. The four examples are saved from live runs and need no Gemini request. A comparison is not saved, so download it if you want to keep it. New comparisons need the `a2a` and `compare` extras. [Compare page](decisions/0015-company-comparison-agent.md#compare-page)

The Research Workspace also provides financial briefs, filing questions, and comparisons between two annual filings of the same issuer. Select a figure in a financial brief to see its calculation and filing evidence. Reports save in the local, Git-ignored `reports/history.sqlite` database and can be reopened or exported within the guest session that saved them. A printed report ends with its numbered sources and their SEC links.

### Guest workspace

Each browser tab gets an anonymous, temporary workspace, locally as well as when hosted. Chats, saved reports and investigation runs belong to it and are deleted after 30 minutes without activity, after 8 hours, or when you select **End session**. A refresh keeps the workspace; a new tab starts an empty one. Download reports you want to keep. Reports and chats saved before guest sessions existed are not shown. [Guest sessions](deployment.md#guest-sessions)

### Explore conversations

Chats are saved on the server in the same SQLite database as reports, so they survive browser refreshes and server restarts within a guest session. The sidebar lists them by recent activity. Use **New chat** to start fresh, and a chat's menu to rename or delete it. A chat is titled from its first question until you rename it. Each chat keeps its own history, attached company or report, and company list. Nothing is shared between chats.

You can always read a chat's full history. Gemini receives only a bounded slice of it: the most recent whole turns that fit `MALAMO_EXPLORE_CONTEXT_TOKENS` (estimated at three characters per token), and at most `MALAMO_EXPLORE_CONTEXT_TURNS` turns. Each earlier answer is summarised to its text, about 1,500 characters at most. The system instructions and the latest question are always sent. MALAMO makes no extra model calls to summarise older turns; they simply fall out of the window.

A failed turn is not saved: the question returns to the composer, and **Try again** sends it again.

### Gemini usage

Chats have no token budget: you can keep a conversation going as long as Gemini is available. Spending is controlled at the provider, through the Gemini API project's own spending limits. If Gemini reports a quota or spending limit (HTTP 429) or is unavailable, Explore says so and keeps the question in the composer. Your chats and reports are not affected. An interrupted investigation keeps its collected evidence and can be resumed.

Explore keeps per-request bounds only:

| Bound | Default | Setting |
| --- | --- | --- |
| One request (estimated input plus output cap) | 24,000 tokens | `MALAMO_REQUEST_TOKEN_LIMIT` |
| Explore output cap per request | 1,600 tokens | `MALAMO_EXPLORE_MAX_OUTPUT_TOKENS` |
| Explore context window | 4,000 tokens, 12 turns | `MALAMO_EXPLORE_CONTEXT_TOKENS`, `MALAMO_EXPLORE_CONTEXT_TURNS` |

Research keeps its own execution limits (generation attempts, tool calls, SEC reads and deadline). A daily request limit applies to the whole workspace, and an optional process-wide cap (`MALAMO_MAX_GEMINI_REQUESTS`) can be set; it is off by default.

For engineering analysis, every Gemini request from Explore or Research is recorded in the `gemini_requests` table of the workspace database. Each row holds the provider-reported tokens (thinking included) and an estimated cost where the model's rates are known. A timeout or missing usage metadata is recorded at the worst-case estimate with status `unknown`, never as zero. A provider rejection with an HTTP status is recorded as `rejected` with zero tokens. Recording never blocks a request, and a ledger write failure is logged without failing it. `GET /api/usage` returns the request counter and today's totals by surface and status to the operator, with `Authorization: Bearer $MALAMO_OPERATOR_TOKEN`; without a configured token it answers 404. `MALAMO_DAILY_GEMINI_REQUESTS` (default 500; 80 recommended for production) caps Gemini requests per UTC day across restarts. Embedding requests for hybrid retrieval have their own per-investigation caps and are not in this table.

An Explore turn uses one request to answer or select an action. It can use one more after reading a saved report, or to draft an investigation question. An investigation can use up to four Gemini generation attempts. The app binds to loopback by default, keeps credentials server-side, and rejects cross-origin writes.

**Workspace boundary.** Each browser tab works in its own temporary guest session. The server checks the session on every request, so a chat, report or run ID from another session grants no access. There are no accounts; rate limits apply per client address and across the app. [Guest sessions](deployment.md#guest-sessions)

## Command line quick start

- `research` covers annual revenue, operating income, net income, operating cash flow, and cash capital expenditure. It calculates revenue growth, operating margin, and free cash flow in Python.
- `ask` accepts a company name or ticker and a focused question. It searches Business, Risk Factors, and Management's Discussion and Analysis in the latest eligible 10-K.
- `compare` searches two eligible 10-Ks for the same question. It uses the two most recent by default and checks SEC fiscal-year tags when the question names two fiscal years. It highlights repeated and closely related wording and links to both filings.
- `investigate` offline runs the fixed plan: local rules choose up to two of these tools, then the report shows the choices and the evidence each tool found. Live investigations are adaptive and use Gemini (see below). For a question about changes in a financial metric, it links the difference to the reported facts. It uses two named consecutive fiscal years when specified, or the latest two by default. If a change question names one year, it compares that year with the preceding fiscal year.

Use Python 3.13 and uv 0.13.10. Run these commands from the repository root. [Install uv](https://docs.astral.sh/uv/getting-started/installation/)

```sh
uv sync --locked
uv run --locked --offline malamo research MSFT
uv run --locked --offline malamo research AAPL --format json
uv run --locked --offline malamo ask Microsoft "How does Microsoft make money?"
uv run --locked --offline malamo compare Apple "How did component supply risks change?"
uv run --locked --offline malamo investigate Apple "What does Apple sell?"
```

The offline snapshot covers selected financial facts and 10-K excerpts for Apple, Caterpillar, Costco, and Microsoft through November 1, 2025. The default output is Markdown. In JSON, amounts use full USD and percentages use decimal strings. An unavailable financial value appears as `null` with a reason. [Example Microsoft financial brief](../examples/msft-financial-brief.md)

To use an earlier filing cutoff:

```sh
uv run --locked --offline malamo research AAPL --as-of 2025-10-30
```

Walmart’s 10-K reports net sales and total revenue separately. The offline Walmart example shows both changes and links to the exact filing figures. Use March 12, 2026 as the cutoff to see what the prior filing reported.

```sh
uv run --locked --offline malamo investigate Walmart "How did Walmart net sales and total revenue change?" --fixture-dir tests/fixtures/sec-walmart
```

## Live SEC data

Set an identifying user agent with a contact address you monitor. The SEC endpoints used here are public. [SEC EDGAR APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) · [SEC automated access guidance](https://www.sec.gov/about/webmaster-frequently-asked-questions)

```powershell
$env:MALAMO_SEC_USER_AGENT = "MALAMO Research contact@your-domain.example"
uv run --locked malamo research MSFT --live
uv run --locked malamo ask AAPL "What does Apple say about component shortages?" --live
uv run --locked malamo compare AAPL "How did component supply risks change?" --live
```

If the SEC ticker index is unavailable, supply a known SEC issuer ID. MALAMO checks that the ticker matches the issuer's Submissions record.

```powershell
uv run --locked malamo research MSFT --live --cik 789019 --format json
```

Live mode defaults to today's date and includes filings dated on or before the cutoff. The CLI exits with `0` for a complete report, `3` for a partial report, `1` for failed research, and `2` for invalid usage or local configuration.

## Optional Gemini calls

Install the extra and set `GEMINI_API_KEY` in your local environment. On Windows, you can set it in **Edit environment variables for your account**, then open a new terminal. MALAMO defaults to Gemini 4 Hydrogen. Set `GEMINI_MODEL` to change the model while using the same key. [Google API key setup](https://aistudio.google.com/docs/api-key) · [Gemini 4 Hydrogen](https://aistudio.google.com/docs/models/gemini-4-hydrogen)

```powershell
uv sync --locked --extra gemini
uv run --locked --extra gemini malamo ask Microsoft "How does Microsoft make money?" --live --gemini
```

With `ask`, `--gemini` sends the question and up to four retrieved excerpts to Google in a single request. MALAMO checks each proposed citation ID, supporting quote, and numeric expression against those excerpts. The report shows the filing excerpts if the request or validation fails. [Gemini structured outputs](https://aistudio.google.com/docs/structured-output)

Live `investigate` runs are adaptive and require Gemini. Gemini chooses one action at a time: annual financial evidence, a filing search on one eligible 10-K, a final answer, or an abstention. It sees each tool result before choosing the next step. Python fixes the issuer, filing cutoff and fiscal periods, validates every argument, and computes every derived figure. Every part of your question is fixed when the run starts and cannot be dropped or renamed by the final answer. That includes named metrics, fiscal years (a cutoff date is never read as a fiscal year), requests for management's explanation, and other sub-questions such as "who are its largest customers?". A report is complete only when each part is supported by checked evidence. Stock prices and other market data are reported as outside annual filings. A run covers one company: if the question names another listed company, that part stays unresolved, and comparisons need a separate run per company. Python binds each figure in the final answer to one cited record by metric, fiscal year, amount or change, sign and size. Reported figures and calculations are then written from the SEC records themselves; Gemini's wording is kept alongside. A run is limited to four generation attempts (including retries and one reserved for the final answer, which must finish or abstain), five tool invocations, 16 SEC document reads and 60 seconds from its start. Without Gemini, the run stops with an explicit interruption; it never falls back to local rules. [Design decision](decisions/0013-adaptive-research-agent.md)

Gemini matches the depth of a run to the question. A request for one figure gets one lookup and a short answer. A question about how or why results changed asks for the related metrics in the same call, and for management's explanation of a material change. Before finishing, Gemini considers whether one more step would materially improve the answer. The budgets above are unchanged. For two consecutive years Python also computes each amount's percentage change (only from a positive base), revenue growth, and the operating and net margins. A finding may state a percentage in any natural form ("fell 20.2%", "revenue growth of -20.2%", "down $13.3 million, or 20.2%"), but it must match the verified figure, its sign and its years. The final answer also carries a short summary and up to three suggested follow-up questions. The summary is published only if every figure and year in it binds to the evidence behind an accepted finding and it names no other company; otherwise it is removed and noted. Follow-up questions contain no figures; selecting one fills in the Research question and waits for you to run it.

A report's coverage and its execution are separate. **Answered** means every part of the question is supported by validated findings. **Partly answered** means at least one part is not, and those parts are marked. **Finished** under Research steps means Gemini completed its answer within the limits. A statement that fails validation is removed and listed under **Statements removed during validation**. It makes a report partly answered only when it leaves a part of the question without support.

If your key is stored in the Git-ignored `.env` file, load it with `--env-file .env`. Configure the SEC user agent for live runs as described above.

```powershell
uv run --locked --env-file .env --extra gemini malamo investigate MSFT "Did earnings growth translate into stronger cash generation, and how did capex affect free cash flow?" --live
```

The command prints a run ID to standard error. Runs are saved in `reports/runs.sqlite`; choose another file with `--run-store`. The fixed-plan workflow, kept as the evaluation comparator, stays available with `--orchestration plan` (add `--gemini` to summarize and `--checkpoint` to save it).

## Hybrid filing search

With `GEMINI_API_KEY` set, the adaptive investigation's filing searches use hybrid retrieval (H1). Keyword ranking and Gemini embeddings (`gemini-embedding-2`, 768 dimensions) are fused with Reciprocal Rank Fusion. [ADR 0010](decisions/0010-rrf-hybrid-retrieval.md)

- **Cache.** Passage vectors are cached on disk, so each filing passage is embedded once. A warm search sends only its query. Set `MALAMO_EMBEDDING_CACHE_DIR` to a persistent volume in the cloud. Otherwise the cache sits in `embedding-cache/` beside the run store.
- **Cost.** Embedding a filing for the first time costs about $0.01–0.02 at the published price. Each investigation is capped at 40 embedding requests and 600,000 estimated tokens.
- **Fallback.** A search waits up to 15 seconds for a filing it has not embedded yet (less if the run's time is short). If embedding fails or takes too long, the search uses keyword ranking. Gemini, the report notes and the trace all record this, and interrupted embedding work keeps filling the cache in the background.
- **Turning it off.** Set `MALAMO_RETRIEVAL=keyword` to use keyword ranking only.

Fixed-plan investigations and filing questions keep keyword ranking. Their completeness check relies on its overlap cutoff. [ADR 0011](decisions/0011-evidence-sufficiency.md)

## Resume, export and compare adaptive runs

`resume --run` continues an interrupted run from its saved state. Committed tool results are reused, and the original deadline, spent attempts and SEC reads carry over. The deadline is never extended, so a run resumed after 60 seconds returns its saved evidence without new calls. An attempt or SEC read whose outcome was never recorded still counts. A finished run reopens without any Gemini or SEC call.

```powershell
uv run --locked --env-file .env --extra gemini malamo resume --run <run-id>
uv run --locked malamo export-run <run-id> --case-id <case> > trace.json
uv run --locked --offline --extra gemini malamo compare-workflows --output reports/adaptive-smoke.json
```

`export-run` writes the versioned report and trace (`malamo-research-trace/1`) used for evaluation. It includes the decisions, the evidence visible to each, tool arguments and outcomes, stop reasons, timings, attempts and token usage. It excludes credentials, prompts and model reasoning. `compare-workflows` replays recorded smoke cases through both workflows offline. [Evaluation plan](evaluation-adaptive.md)

In the Starlette workspace, a live investigation streams each committed step. An interrupted run shows **Resume investigation**, which calls `POST /api/runs/{run_id}/resume`. `GET /api/runs/{run_id}` returns the trace. Adaptive runs are stored beside the report database in a file ending in `.runs.sqlite`.

## MCP client setup

MALAMO exposes one read-only tool over standard input and output. `ask_filing` takes a company or ticker, a question, and an optional `as_of` date in `YYYY-MM-DD` format. It returns the same excerpts and citations as the filing-question workflow.

Register this command with your MCP client and replace the directory with the absolute path to your checkout. The default source is the bundled SEC snapshot.

```text
uv --directory /absolute/path/to/malamo run --locked --extra mcp malamo-mcp
```

For live filings, add `--live` after `malamo-mcp` and configure `MALAMO_SEC_USER_AGENT` in the client’s environment.

## A2A server

`malamo-a2a` lets another agent request an investigation over A2A 1.0. Choose a token, start the server, then ask a question with the example client from a second terminal that has the same token set.

```powershell
$env:MALAMO_A2A_TOKEN = "choose-a-long-random-value"
uv run --locked --extra a2a malamo-a2a
uv run --locked --extra a2a python scripts/a2a_client.py "What does Apple sell?"
```

This uses the bundled SEC snapshot and the local rules plan, with no Gemini calls. For the Gemini agent and live filings, add `--extra gemini` and `--live`, and set `GEMINI_API_KEY` and `MALAMO_SEC_USER_AGENT`. `--max-gemini-requests` caps requests until the server restarts (default 40).

The Agent Card is at <http://127.0.0.1:8513/.well-known/agent-card.json>. Send the question as text, or send a data part with `question`, `company` and `as_of`. If the company is missing or unclear, the task enters `INPUT_REQUIRED` and your next message on the same task answers it. Check `status` in the artifact's metadata: a completed task can hold a partial answer. [A2A design](decisions/0014-a2a-server.md)

## Compare two companies

Start the A2A server as above, then run this from a second terminal with the same `MALAMO_A2A_TOKEN`. Without Gemini, name both companies to get their aligned figures from the bundled snapshot.

```powershell
uv run --locked --extra compare malamo-compare-companies "How did operating cash flow and net income change?" --company MSFT --company AAPL --no-gemini
```

For a written answer, start the server with `--live` and let Gemini split the question. The comparison agent makes at most two Gemini requests of its own, in addition to the two investigations.

```powershell
uv run --locked --env-file .env --extra compare --extra gemini malamo-compare-companies "Did Microsoft or Apple turn more of its net income into cash in 2025?"
```

The token is sent only to the address in `--url`, which must use https unless it is this machine. Progress goes to standard error and the report to standard output; `--format json` prints the full record. The exit codes match the CLI: `0` complete, `3` partial, `1` failed. [Comparison design](decisions/0015-company-comparison-agent.md)

## Save and resume a fixed-plan investigation

With the fixed plan, pass `--checkpoint` with a new file path to save the research plan, each tool result, and finalization state. The checkpoint retains the issuer, filing cutoff, source provenance, and data mode. Use `resume` with the same path to continue. Once tool collection finishes, resume can retry synthesis from the saved evidence without contacting the SEC. When Gemini is unavailable, the checkpoint can return a partial report with an explicit synthesis interruption. A finalized checkpoint reopens its saved report.

```sh
uv run --locked --offline malamo investigate Apple "What does Apple sell?" --checkpoint reports/apple.sqlite
uv run --locked --offline malamo resume reports/apple.sqlite
```

For a live checkpoint, load the Gemini key when resuming.

```powershell
uv run --locked --env-file .env --extra gemini malamo resume reports/live-investigation.sqlite
```

Resume reuses the saved plan and starts with the first tool that has no saved result. A live run with remaining SEC work needs a configured SEC user agent. A completed checkpoint returns its saved report without contacting Gemini or opening an SEC data source.

## How the report is built

MALAMO resolves the ticker to a Central Index Key, identifies annual periods from SEC Submissions, and matches Company Facts by fiscal dates, currency, and filing accession. It computes metrics in Python, then renders the same report as Markdown or JSON. The JSON includes retrieval dates and source checksums.

Coverage is limited to domestic exchange-listed issuers outside SEC SIC codes 6000–6799 and to annual filings in the recent Submissions feed. The cutoff applies to filing dates. `compare` matches text from the retrieved excerpts and reports when the evidence leaves a change unclear. It uses Python and SEC data and requires no Gemini calls. [Financial brief design](decisions/0001-sec-financial-brief.md) · [Filing research design](decisions/0002-filing-questions.md) · [Comparison design](decisions/0003-filing-comparison.md) · [Research planning design](decisions/0004-research-planning.md) · [Checkpoint design](decisions/0005-investigation-checkpoints.md)

## Verification

```sh
uv run --locked --offline pytest
uv run --locked --offline --extra gemini --extra web --extra mcp --extra a2a --extra compare pytest
uv run --locked --offline ruff check .
uv run --locked --offline ruff format --check .
uv run --locked --offline malamo evaluate
uv run --locked --offline python scripts/evaluate_retrieval.py --check evals/results/retrieval-baseline.json
```

Use the expanded benchmark to compare local planning with a fixed workflow on the same SEC snapshot. The results include the cases each workflow missed. [Benchmark guide](evaluation.md#expanded-research-benchmark)

```sh
uv run --locked --offline malamo evaluate --cases evals/cases/research-benchmark.json --fixed-baseline
```

The tests use frozen SEC data and mocked HTTP responses. The second test command covers the web API, the Gemini SDK with a mocked transport, an MCP client connected to the server over standard input and output, and an A2A client connected to the A2A server. [Roadmap](../ROADMAP.md)
