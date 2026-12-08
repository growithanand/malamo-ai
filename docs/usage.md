# Running MALAMO

## Browser workspace

Run this from the repository root, then open [the local workspace](http://127.0.0.1:8512).

```sh
uv run --locked --extra web malamo-web
```

The browser opens in **Assistant**. Try a research example or browse **Saved reports**. From a report, select **Discuss with Assistant**, or **Save and discuss** for an unsaved result. The Assistant shows the selected company and filing cutoff. Use its suggested questions to see the saved answer, figures or SEC excerpts without making external requests. General financial education and company discovery are future capabilities.

With Gemini configured, **Use Gemini to explain** enables up to one Gemini request per typed question with matching saved evidence. The Assistant sends the relevant saved figures and excerpts and at most three recent questions from the same chat. It checks citation IDs, quotes and numeric text before displaying an explanation. If the check or model call fails, the report evidence stays available. Chat history stays in the current page and clears when the report changes or the page reloads. The offline-only demo disables Gemini.

Open **Research** to enter a company and a question, or select **Try Microsoft example** to run an investigation against the offline SEC snapshot. **Research activity** shows the tools MALAMO selects and updates as each one runs. The findings link to SEC filings and support Markdown and JSON downloads. Use **Research type** for a financial brief, a filing question, or a comparison of two annual filings.

Financial briefs include an interactive annual trend for revenue, operating cash flow, and free cash flow. Select a reported figure to open **Trace figures** for its exact value and SEC sources. When an investigation finds what drove a financial change, **Findings** shows the calculated change and a cited management quote. Findings also shows compared excerpts under their filing dates and explains coverage gaps. Select **Search filings** from a report to run a new filing question with its issuer, data source, and cutoff. This separate search makes zero Gemini requests.

Investigations save automatically to the local, Git-ignored `reports/history.sqlite` database. Use **Save report** for a financial brief, filing answer, or comparison. Reopen any report from **Saved reports** without making SEC or Gemini requests.

Open **Run details** on an investigation to see the planner, the time for each tool, and the requests, tokens, and estimated costs for planning and summarizing. If the provider returns no usage, the corresponding cost is shown as unavailable.

Set `MALAMO_SEC_USER_AGENT` and `GEMINI_API_KEY` in your local `.env` file and launch with both extras. When both are configured, an investigation starts with **Live SEC** and **Use Gemini** selected. The form shows the request limit before you submit. Clear **Use Gemini** to run with local rules, or select **Offline snapshot** to use bundled data.

```sh
uv run --locked --env-file .env --extra web --extra gemini malamo-web
```

Add the ADK extra to review a saved Gemini investigation in **Answer review**.

```sh
uv run --locked --env-file .env --extra web --extra gemini --extra adk malamo-web
```

Select **Review this answer** to check which parts of the question the answer covers, which details the saved filings support, and where evidence is missing. When the evidence can address an omission, the workflow can propose a cited revision alongside the original. Reviews make up to two Gemini requests with the existing key. Set `GEMINI_REVIEW_MODEL` to override the Gemini 3.8 Flash reviewer. The reviser uses `GEMINI_MODEL` or the default research model. Saved reports reopen with the latest review and its evidence links.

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

With `investigate`, `--gemini` sends the company and question to Gemini to choose the tools. If planning fails or MALAMO rejects the plan, local rules choose the tools. Either plan can supply passages for the Gemini request that writes the answer. MALAMO sends up to four passages from a single filing or up to four per filing for a two-filing comparison. If that request returns HTTP 503, MALAMO waits one second and retries once with the same passages. An investigation can make at most three Gemini requests, and its run details record the number of summary attempts. MALAMO checks citation IDs, supporting quotes, and numbers before adding model-written claims. A summary stays partial when Gemini lists an unanswered part or the evidence checks find a gap. Calculated figures retain their original evidence, and the report shows the SEC excerpts when synthesis fails.

If your key is stored in the Git-ignored `.env` file, load it with `--env-file .env`. Configure the SEC user agent for live runs as described above.

```powershell
uv run --locked --env-file .env --extra gemini malamo investigate MSFT "Did operating cash flow improve, and what drove the change?" --live --gemini
```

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

Pass `--checkpoint` with a new file path to save the research plan and the result of each finished step. Use `resume` with that path if the process stops. The resumed run keeps the original company, filing cutoff, and data mode.

```sh
uv run --locked --offline malamo investigate Apple "What does Apple sell?" --checkpoint reports/apple.sqlite
uv run --locked --offline malamo resume reports/apple.sqlite
```

Resuming starts with the first step that has no saved result and reuses the existing plan without calling Gemini. Opening a completed checkpoint returns its saved report without reading the SEC or local fixtures. An unfinished live run still needs a configured SEC user agent.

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
```

Use the expanded benchmark to compare local planning with a fixed workflow on the same SEC snapshot. The results include the cases each workflow missed. [Benchmark guide](evaluation.md#expanded-research-benchmark)

```sh
uv run --locked --offline malamo evaluate --cases evals/cases/research-benchmark.json --fixed-baseline
```

The tests use frozen SEC data and mocked HTTP responses. The second test command covers the web API, Streamlit, the Gemini SDK with a mocked transport, and an MCP client connected to the server over standard input and output. [Roadmap](../ROADMAP.md)
