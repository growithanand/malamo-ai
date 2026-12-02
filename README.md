# MALAMO AI

MALAMO answers questions about U.S. companies using SEC filings. It retrieves passages, calculates financial changes in Python, and links the results to the filings. Gemini can choose which tools to run or draft an answer from the retrieved passages.

![MALAMO’s dark workspace showing a completed Microsoft cash-flow investigation, its research plan, financial figures, and a cited SEC filing excerpt](docs/images/workspace.jpg)

## Demo

Ask why Home Depot’s operating cash flow fell. MALAMO calculates the $1.362 billion decline and cites management’s explanation. The saved run shows what happens when Gemini times out and local planning takes over. A question about free installation returns **Partial** because the filing gives no price. [Watch the 75-second demo](docs/demo.mp4) · [Run it locally](docs/demo.md)

On 12 questions using complete SEC filings, local planning passed 8 and replayed Gemini plans passed 10. A separate six-question evaluation found that Gemini wrote usable answers for three of four answerable questions and made no unsupported claims in the two cases with missing evidence. [Full filing benchmark](docs/evaluation.md#full-filing-holdout) · [Answer writing results](docs/evaluation.md#gemini-answer-writing-on-fixed-excerpts)

## Browser workspace

Run this from the repository root, then open [the local workspace](http://127.0.0.1:8512).

```sh
uv run --locked --extra web malamo-web
```

Enter a company and a question, or select **Try Microsoft example** to run a complete investigation against the offline SEC snapshot. **Research activity** shows the tools MALAMO selects and updates as each one runs. The findings link to the SEC filings and support Markdown and JSON downloads. Use **Research type** for a financial brief, a filing question, or a comparison of two annual filings.

Financial briefs include an interactive annual trend for revenue, operating cash flow, and free cash flow. Select a reported figure to open **Trace figures** for its exact value and SEC sources. When an investigation finds what drove a financial change, **Findings** opens with the calculated change and a cited quote from management's discussion. Findings also shows compared excerpts under their filing dates and explains evidence gaps when an answer is partial. **Ask follow-up** starts a filing question with the current issuer, data source, and filing cutoff. Each follow-up makes zero Gemini requests.

**Save report** stores the report and its evidence in the local, Git-ignored `reports/history.sqlite` database. Reopen it from **Saved reports** without making any SEC or Gemini requests.

Open **Run details** on an investigation to see the planner, request count, reported tokens, estimated planning cost, and time for each tool. If the provider returns no usage, the cost is shown as unavailable.

Select **Live SEC** after setting the user agent described below. To enable Gemini for live questions and investigations, launch with both extras and your local `.env` file. Each run uses Gemini only when you select **Use Gemini** in **Research settings**.

```sh
uv run --locked --env-file .env --extra web --extra gemini malamo-web
```

## Command line quick start

- `research` covers annual revenue, operating income, net income, operating cash flow, and cash capital expenditure. It calculates revenue growth, operating margin, and free cash flow in Python.
- `ask` accepts a company name or ticker and a focused question. It searches Business, Risk Factors, and Management's Discussion and Analysis in the latest eligible 10-K.
- `compare` searches the two most recent eligible 10-Ks for the same question. It highlights repeated and closely related wording and links to both filings.
- `investigate` chooses up to two of these tools, then shows its choices and the evidence each tool found. For a question about changes in a financial metric, it calculates the difference between the latest two consecutive fiscal years and links to the source figures.

Use Python 3.13 and uv 0.13.10. Run these commands from the repository root. [Install uv](https://docs.astral.sh/uv/getting-started/installation/)

```sh
uv sync --locked
uv run --locked --offline malamo research MSFT
uv run --locked --offline malamo research AAPL --format json
uv run --locked --offline malamo ask Microsoft "How does Microsoft make money?"
uv run --locked --offline malamo compare Apple "How did component supply risks change?"
uv run --locked --offline malamo investigate Apple "What does Apple sell?"
```

The offline snapshot covers selected financial facts and 10-K excerpts for Apple, Caterpillar, Costco, and Microsoft through November 1, 2025. The default output is Markdown. In JSON, amounts use full USD and percentages use decimal strings. An unavailable financial value appears as `null` with a reason. [Example Microsoft financial brief](examples/msft-financial-brief.md)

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

With `investigate`, `--gemini` uses one request to choose the tools. The request contains the company and question. MALAMO runs the selected tools locally, and the report records the planner and its token usage. Without the flag, or if Gemini returns an invalid plan, MALAMO uses local rules.

If your key is stored in the Git-ignored `.env` file, load it with `--env-file .env`. Configure the SEC user agent for live runs as described above.

```powershell
uv run --locked --env-file .env --extra gemini malamo investigate MSFT "Did operating cash flow improve, and what drove the change?" --live --gemini
```

## MCP client setup

MALAMO exposes one read-only tool over standard input and output. `ask_filing` takes a company or ticker, a question, and an optional `as_of` date in `YYYY-MM-DD` format. It returns the same excerpts and citations as the filing-question workflow.

Register this command with your MCP client and replace the directory with the absolute path to your checkout. The default source is the bundled SEC snapshot.

```text
uv --directory /absolute/path/to/malamo run --locked --extra mcp malamo-mcp
```

For live filings, add `--live` after `malamo-mcp` and configure `MALAMO_SEC_USER_AGENT` in the client’s environment. [Run an MCP example](docs/demo.md#what-the-script-checks)

## Save and resume an investigation

Pass `--checkpoint` with a new file path to save the research plan and the result of each finished step. Use `resume` with that path if the process stops. The resumed run keeps the original company, filing cutoff, and data mode.

```sh
uv run --locked --offline malamo investigate Apple "What does Apple sell?" --checkpoint reports/apple.sqlite
uv run --locked --offline malamo resume reports/apple.sqlite
```

Resuming starts with the first step that has no saved result and reuses the existing plan without calling Gemini. Opening a completed checkpoint returns its saved report without reading the SEC or local fixtures. An unfinished live run still needs a configured SEC user agent.

## How the report is built

MALAMO resolves the ticker to a Central Index Key, identifies annual periods from SEC Submissions, and matches Company Facts by fiscal dates, currency, and filing accession. It computes metrics in Python, then renders the same report as Markdown or JSON. The JSON includes retrieval dates and source checksums.

Coverage is limited to domestic exchange-listed issuers outside SEC SIC codes 6000–6799 and to annual filings in the recent Submissions feed. The cutoff applies to filing dates. `compare` matches text from the retrieved excerpts and reports when the evidence leaves a change unclear. It uses Python and SEC data and requires no Gemini calls. [Financial brief design](docs/decisions/0001-sec-financial-brief.md) · [Filing research design](docs/decisions/0002-filing-questions.md) · [Comparison design](docs/decisions/0003-filing-comparison.md) · [Research planning design](docs/decisions/0004-research-planning.md) · [Checkpoint design](docs/decisions/0005-investigation-checkpoints.md)

## Verification

```sh
uv run --locked --offline pytest
uv run --locked --offline --extra gemini --extra ui --extra web --extra mcp pytest
uv run --locked --offline ruff check .
uv run --locked --offline ruff format --check .
uv run --locked --offline malamo evaluate
```

Use the expanded benchmark to compare local planning with a fixed workflow on the same SEC snapshot. The results include the cases each workflow missed. [Benchmark guide](docs/evaluation.md#expanded-research-benchmark)

```sh
uv run --locked --offline malamo evaluate --cases evals/cases/research-benchmark.json --fixed-baseline
```

The tests use frozen SEC data and mocked HTTP responses. The second test command covers the web API, Streamlit, the Gemini SDK with a mocked transport, and an MCP client connected to the server over standard input and output. [Roadmap](ROADMAP.md)
