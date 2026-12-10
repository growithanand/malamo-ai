# Running MALAMO

## Browser workspace

Set `GEMINI_API_KEY` and `MALAMO_SEC_USER_AGENT` in your local `.env`, then run this from the repository root. Open [the local workspace](http://127.0.0.1:8512).

```sh
uv run --locked --env-file .env --extra web --extra gemini --extra adk malamo-web
```

The browser opens in **Explore** with **Gemini active** when the key is configured. Ask a general question, browse example companies, or choose **Find a company** to search the SEC index by name or ticker. Explore uses Gemini 3.8 Flash by default. Override it with `GEMINI_EXPLORE_MODEL`. Explore can answer a general question from model knowledge, use a reviewed learning note, or retrieve evidence from a selected saved report. The interface labels general knowledge and hypothetical examples. Company claims require a valid quote or figure from the saved evidence. Live Explore reports provider and verification failures directly. The separate offline demo supplies scripted examples and saved evidence.

Gemini can ask a clarifying question, select a company, or propose an existing Research workflow. **Prepare investigation** opens the research form for confirmation. With live SEC and Gemini configured, the form keeps Gemini enabled at the handoff. Verify the company, question, cutoff, and data source, then select **Run investigation**. The saved result returns to the conversation. Use **Open report** to see its complete research trace. From a saved report, **Discuss with Assistant** attaches it to Explore.

Live investigations plan and write with Gemini by default. ADK automatically reviews eligible drafts against saved evidence. **Answer review** shows its outcome and any validated revision. The original remains available if review fails. Archive review and failure retries are available from the saved report. Set `GEMINI_REVIEW_MODEL` to override the Gemini 3.8 Flash reviewer. The reviser uses `GEMINI_MODEL` or the default research model.

The Research Workspace also provides financial briefs, filing questions, and comparisons between two annual filings of the same issuer. Select a figure in a financial brief to see its calculation and filing evidence. Reports save in the local, Git-ignored `reports/history.sqlite` database and can be reopened or exported. Explore's recent conversation stays in the browser page. Switching a company or report resets the evidence scope. Reloading clears the conversation.

An Explore turn uses one request to answer or select an action and can use one more after reading a saved report. A live investigation can use up to three Gemini requests for planning and writing, including a synthesis retry, plus two for review and revision. The local process caps requests at 60 by default. Set `--max-gemini-requests` to change the cap and inspect `/api/usage` to see actual attempts by stage. The app binds to loopback, keeps credentials server-side, and rejects cross-origin writes. Use the credential-free [offline demo](demo.md) to share the app. A shared live deployment needs user authentication and per-user quotas before enabling paid endpoints.

**Browse or find a company** searches the SEC issuer index by name or ticker and shows up to six eligible companies at a time. Ask for more or use **Show more companies** to continue. The four snapshot companies are also available as starter examples. Explore can use a second Gemini request to draft an investigation question after verifying the selected issuer. The proposal still requires confirmation in Research.

## Command line quick start

- `research` covers annual revenue, operating income, net income, operating cash flow, and cash capital expenditure. It calculates revenue growth, operating margin, and free cash flow in Python.
- `ask` accepts a company name or ticker and a focused question. It searches Business, Risk Factors, and Management's Discussion and Analysis in the latest eligible 10-K.
- `compare` searches two eligible 10-Ks for the same question. It uses the two most recent by default and checks SEC fiscal-year tags when the question names two fiscal years. It highlights repeated and closely related wording and links to both filings.
- `investigate` chooses up to two of these tools, then shows its choices and the evidence each tool found. For a question about changes in a financial metric, it links the difference to the reported facts. It uses two named consecutive fiscal years when specified, or the latest two by default. If a change question names one year, it compares that year with the preceding fiscal year.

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
uv run --locked --extra web malamo-web --fixture-dir tests/fixtures/sec-walmart
```

Enter Walmart and the same question in the browser workspace. Under **Research settings**, set **Include filings through** to March 12, 2026 to run it against the earlier filing.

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

If your key is stored in the Git-ignored `.env` file, load it with `--env-file .env`. Configure the SEC user agent for live runs as described above.

```powershell
uv run --locked --env-file .env --extra gemini malamo investigate MSFT "Did earnings growth translate into stronger cash generation, and how did capex affect free cash flow?" --live
```

The command prints a run ID to standard error. Runs are saved in `reports/runs.sqlite`; choose another file with `--run-store`. The Milestone 0 workflow stays available with `--orchestration plan` (add `--gemini` to summarize and `--checkpoint` to save it).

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

In the Starlette workspace, a live investigation streams each committed step. An interrupted run shows **Resume investigation**, which calls `POST /api/runs/{run_id}/resume`. `GET /api/runs/{run_id}` returns the trace. Adaptive runs are stored beside the report database in a file ending in `.runs.sqlite`, and automatic answer review is not part of this workflow.

## Review a saved Gemini investigation

Export an investigation that has a Gemini-written summary using the workspace's JSON download or `investigate --format json`. Run the reviewer against that file with your existing Gemini key in `.env`.

```sh
uv run --locked --env-file .env --extra gemini --extra adk malamo review investigation.json > review.json
```

Google ADK runs one Gemini review against the saved SEC excerpts. The review lists each requested detail and records whether the draft answers it, the saved excerpts can support a fix, or the evidence is missing. An answered detail must point to wording in the draft or to a saved calculation. If the reviewer identifies a fix supported by the excerpts and finds enough evidence for the full question, ADK allows one Gemini rewrite. The review request has a 20-second deadline and the rewrite request has a 12-second deadline. The command records this coverage alongside the original claims, review issues, evidence IDs, request deadlines, and usage. It validates each revised quote and number against the saved excerpt before returning the new claims.

Both stages default to `GEMINI_MODEL` or MALAMO's default model. Use `--model` to select the reviewer. A partial result exits with code 3, and a failed review or revision exits with code 1. In either case, consult the assessment and notes in the review JSON.

## MCP client setup

MALAMO exposes one read-only tool over standard input and output. `ask_filing` takes a company or ticker, a question, and an optional `as_of` date in `YYYY-MM-DD` format. It returns the same excerpts and citations as the filing-question workflow.

Register this command with your MCP client and replace the directory with the absolute path to your checkout. The default source is the bundled SEC snapshot.

```text
uv --directory /absolute/path/to/malamo run --locked --extra mcp malamo-mcp
```

For live filings, add `--live` after `malamo-mcp` and configure `MALAMO_SEC_USER_AGENT` in the client’s environment. [Run an MCP example](demo.md#what-the-script-checks)

## Save and resume an investigation

Pass `--checkpoint` with a new file path to save the research plan, each tool result, and finalization state. The checkpoint retains the issuer, filing cutoff, source provenance, and data mode. Use `resume` with the same path to continue. Once tool collection finishes, resume can retry synthesis from the saved evidence without contacting the SEC. When Gemini is unavailable, the checkpoint can return a partial report with an explicit synthesis interruption. A finalized checkpoint reopens its saved report.

```sh
uv run --locked --offline malamo investigate Apple "What does Apple sell?" --checkpoint reports/apple.sqlite
uv run --locked --offline malamo resume reports/apple.sqlite
```

For a live checkpoint, load the Gemini key when resuming.

```powershell
uv run --locked --env-file .env --extra gemini malamo resume reports/live-investigation.sqlite
```

In the Starlette workspace, **Retry synthesis** resumes a live run from its checkpoint. Live checkpoints are stored beside the report database in a sibling directory ending in `.checkpoints`. A successful retry saves the final report with the same SEC evidence.

Resume reuses the saved plan and starts with the first tool that has no saved result. A live run with remaining SEC work needs a configured SEC user agent. A completed checkpoint returns its saved report without contacting Gemini or opening an SEC data source.

## How the report is built

MALAMO resolves the ticker to a Central Index Key, identifies annual periods from SEC Submissions, and matches Company Facts by fiscal dates, currency, and filing accession. It computes metrics in Python, then renders the same report as Markdown or JSON. The JSON includes retrieval dates and source checksums.

Coverage is limited to domestic exchange-listed issuers outside SEC SIC codes 6000–6799 and to annual filings in the recent Submissions feed. The cutoff applies to filing dates. `compare` matches text from the retrieved excerpts and reports when the evidence leaves a change unclear. It uses Python and SEC data and requires no Gemini calls. [Financial brief design](decisions/0001-sec-financial-brief.md) · [Filing research design](decisions/0002-filing-questions.md) · [Comparison design](decisions/0003-filing-comparison.md) · [Research planning design](decisions/0004-research-planning.md) · [Checkpoint design](decisions/0005-investigation-checkpoints.md)

## Verification

```sh
uv run --locked --offline pytest
uv run --locked --offline --extra gemini --extra ui --extra web --extra mcp pytest
uv run --locked --offline ruff check .
uv run --locked --offline ruff format --check .
uv run --locked --offline malamo evaluate
uv run --locked --offline python scripts/evaluate_retrieval.py --check evals/results/retrieval-baseline.json
```

Use the expanded benchmark to compare local planning with a fixed workflow on the same SEC snapshot. The results include the cases each workflow missed. [Benchmark guide](evaluation.md#expanded-research-benchmark)

```sh
uv run --locked --offline malamo evaluate --cases evals/cases/research-benchmark.json --fixed-baseline
```

The tests use frozen SEC data and mocked HTTP responses. The second test command covers the web API, Streamlit, the Gemini SDK with a mocked transport, and an MCP client connected to the server over standard input and output. [Roadmap](../ROADMAP.md)
