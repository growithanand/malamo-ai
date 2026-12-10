# MALAMO

MALAMO answers research questions about U.S. public companies from their SEC filings. A Gemini research agent decides which evidence to gather and writes the answer. Python fixes the scope, retrieves the filings, computes every figure and checks every citation before a report is published.

## Explore and Research

- **Explore** is a conversation about finance, companies, industries and the economy. Answers come from Gemini's general knowledge and are labelled as such. Explore can find a company in the SEC directory, discuss a saved report, and prepare an investigation for you to review.
- **Research** runs an investigation: a verified answer about one company, built from its SEC filings, with every figure traced to its source.

The web workspace needs no account. Each browser tab gets a temporary guest workspace; its chats and reports are private to it and deleted after 30 minutes of inactivity, 8 hours, or when the visitor ends the session. [Guest sessions](docs/deployment.md#guest-sessions)

## An investigation

> Why did Coca-Cola's operating cash flow fall in 2024?

In a live run on December 9, 2026, Gemini requested Coca-Cola's annual operating cash flow, read the result, then searched the Management's Discussion and Analysis of the 2024 10-K. The report states the $4.794 billion decline, computed by MALAMO from the reported $11.599 billion and $6.805 billion, and quotes management's explanation, led by the $6.0 billion IRS tax litigation deposit. The run used 3 Gemini requests, 2 tools and 10.3 seconds. [Full report](evals/proposed/adaptive/live-results/20261209-run/ko-cash-flow-explanation-r1.md)

## How it works

- **Adaptive research.** Gemini chooses one action at a time: annual financial evidence, a search of one eligible 10-K, a final answer or an abstention. It sees each result before choosing the next step. [ADR 0013](docs/decisions/0013-adaptive-research-agent.md)
- **Python owns the facts.** The issuer, filing cutoff and fiscal periods are fixed before the run starts. Figures come from SEC Company Facts, derived values are calculated in Python, and each figure in the answer must match a cited record. A report is complete only when every part of the question is supported.
- **Hybrid filing search.** Filing searches fuse keyword ranking with Gemini embeddings by Reciprocal Rank Fusion. Embeddings are cached on disk; if they are unavailable, the search uses keywords and the report says so. [Hybrid filing search](docs/usage.md#hybrid-filing-search)
- **Bounded and recoverable.** Each run is limited to four generation attempts, five tool calls, 16 SEC reads and 60 seconds. Runs are saved step by step and can be resumed. Without Gemini, a run stops with an explicit interruption.

## Results

- **Live adaptive runs.** Nine runs across five cases on December 9, 2026, $0.255 in total. Every published figure was correct. The unanswerable question was correctly declined. Texas Instruments was partial in both runs; the cause was fixed and a separate rerun completed it. One run was stopped by the request cap. [Results and failures](docs/evaluation-adaptive.md#results-december-9-2026)
- **Retrieval.** On the development benchmark (51 queries over full 10-K filings), hybrid search reached recall@4 0.961 against 0.922 for keyword ranking, with recall@1 0.833 against 0.784. The independent holdout has not been used. [ADR 0010](docs/decisions/0010-rrf-hybrid-retrieval.md)
- **Earlier workflows.** Benchmarks of the fixed-plan workflow, extraction fixes and the retrieval experiments are recorded in [docs/evaluation.md](docs/evaluation.md) and the [decision records](docs/decisions/).

## Built with

Python 3.13, Pydantic, Starlette and Uvicorn, SQLite, the Google Gen AI SDK (Gemini models and embeddings), SEC EDGAR APIs, and a dependency-free HTML, CSS and JavaScript front end. Tests use pytest; CI runs lint, the test suite and offline evaluation checks on Linux and Windows.

## Run it

Set `GEMINI_API_KEY` and `MALAMO_SEC_USER_AGENT` (an identifying name and contact address for SEC requests) in `.env`, then start the workspace at <http://127.0.0.1:8512>.

```sh
uv run --locked --env-file .env --extra web --extra gemini malamo-web
```

The command line offers the same research workflows, an offline SEC snapshot for testing, and run export for evaluation. An MCP server exposes filing search to MCP clients. [Usage](docs/usage.md) · [Deployment](docs/deployment.md) · [Roadmap](ROADMAP.md)

## Limitations

- Annual 10-K filings of domestic, exchange-listed issuers outside finance, insurance and real estate. No market data.
- One company per investigation.
- Guest workspaces are temporary; download reports to keep them.
- Live answer quality has been measured on a small set of cases; the hybrid search has not been compared with keyword ranking inside the agent.
