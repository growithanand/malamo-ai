<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="src/malamo/static/assets/brand/malamo-logo-dark.svg">
    <img alt="MALAMO" src="src/malamo/static/assets/brand/malamo-logo-light.svg" width="260">
  </picture>
</p>

<p align="center">
  Answers questions about U.S. public companies from their SEC filings.<br>
  A Gemini agent decides what to look up and writes the answer. Python computes every figure and checks every citation.<br>
  A second agent compares two companies. In a live test on ten new questions, all 240 figures were correct.
</p>

<p align="center">
  <a href="https://malamo.duckdns.org"><strong>Live application: malamo.duckdns.org</strong></a>
  &nbsp;·&nbsp;
  <a href="https://github.com/growithanand/malamo-ai/actions/workflows/ci.yml">CI</a>
  &nbsp;·&nbsp;
  Python 3.13
</p>

<p align="center">
  <img src="docs/images/report.png" alt="A MALAMO report: the answer with numbered citations, a key-figures table and the sources panel" width="900">
</p>

<p align="center"><sub>An example report (<a href="examples/ups-operating-cash-flow.json">examples/ups-operating-cash-flow.json</a>) generated from the bundled SEC snapshot. Gemini wrote the summary lines. The key figures and the change are computed by MALAMO from reported values.</sub></p>

## What it does

MALAMO answers questions about one company, or compares two, using their annual 10-K filings and the financial data they report to the SEC. The workspace has three modes:

- **Research** investigates one company. The result is a report whose figures trace to a filing and whose management quotes come from a cited passage.
- **Compare** answers one question about two companies, with a short answer next to the matching figures. Four comparisons saved from live runs open at once and cost nothing.
- **Explore** is a chat about finance, companies and saved reports. Its answers come from Gemini's general knowledge and are labelled that way. It can also prepare an investigation for you to review.

There are no accounts. Each browser tab gets a private guest workspace that is deleted after 30 minutes of inactivity, after 8 hours, or when the visitor ends it. [Guest sessions](docs/deployment.md#guest-sessions)

<p align="center">
  <img src="docs/images/comparison.png" alt="A comparison of Waste Management and Union Pacific: the answer, both figures and management's explanations quoted from the 10-K filings" width="900">
</p>

<p align="center"><sub>One of the saved comparisons, from the live test on December 27, 2026. MALAMO calculated both percentages.</sub></p>

## An investigation

> Why did Coca-Cola's operating cash flow fall in 2024?

In a live run on December 9, 2026, Gemini requested Coca-Cola's annual operating cash flow, read the result, then searched the Management's Discussion and Analysis of the 2024 10-K. The report states the $4.794 billion decline, which MALAMO calculated from the reported $11.599 billion and $6.805 billion, and quotes management's explanation, led by the $6.0 billion IRS tax litigation deposit. The run used 3 Gemini requests and 2 tools and took 10.3 seconds. [Full report](evals/proposed/adaptive/live-results/20261209-run/ko-cash-flow-explanation-r1.md)

## Architecture of the research agent

Gemini makes the decisions that need language understanding. Python does everything that must be exact or enforceable.

```mermaid
flowchart TD
    Q["Question, company, filing cutoff"] --> S
    S["Python fixes the scope<br/>issuer, eligible 10-Ks, fiscal periods, requirements"] --> D
    D{"Gemini chooses<br/>the next action"}
    D -->|"annual_financials or filing_search"| T["Python runs the tool<br/>SEC Company Facts and calculations,<br/>or hybrid search of one filing"]
    T -->|"evidence committed"| D
    D -->|"finish"| V["Python validates every finding<br/>figures, quotes, scope, coverage"]
    D -->|"abstain"| P
    V --> P["Report: complete, partial or abstained"]
```

| Gemini decides | Python enforces |
| --- | --- |
| Which action comes next, after seeing each result | The issuer, filing cutoff and fiscal periods, fixed before the first model call |
| What to search for in a filing | Which tools and arguments are allowed; anything outside the scope is rejected |
| How to word findings and which evidence supports them | Every figure, calculation and change, computed from SEC data with the formula and inputs stored |
| When the evidence is enough, or when to abstain | A cap of 4 generation attempts, 5 tool calls, 16 SEC reads and 60 seconds per run |
| | Removal of any finding whose figures or quotes do not match its cited evidence |

Each finding is checked against its cited records: figures must match, quotes must appear in a cited passage, and the fiscal year and company must match the evidence. A report is complete only when every part of the question is supported; otherwise it is partial and lists what is unknown. Runs are saved after each step and can be resumed.

These checks establish provenance. They do not establish that an answer is semantically correct: a finding can cite real evidence and still misread it. [ADR 0013](docs/decisions/0013-adaptive-research-agent.md) · [ADR 0012](docs/decisions/0012-gemini-first-direction.md)

<p align="center">
  <img src="docs/images/evidence-trace.png" alt="The report's trace section in the dark theme: a reported figure traced to its SEC fact, and the run details" width="900">
</p>

<p align="center"><sub>Every report links each reported figure to its SEC fact and filing, and records the run's steps, requests and cost.</sub></p>

## Comparing two companies

An investigation covers one company, because its scope, evidence and checks depend on that. A comparison is therefore a separate LangGraph agent that sends MALAMO one research task per company over the [Agent2Agent protocol](https://a2a-protocol.org) (A2A) and combines the two reports.

```mermaid
flowchart LR
    P["Split the question<br/>Gemini"] --> A["Research company A<br/>A2A task"]
    P --> B["Research company B<br/>A2A task"]
    A --> L["Match years, calculate<br/>Python"]
    B --> L
    L --> W["Write the answer<br/>Gemini"] --> C["Check each statement<br/>Python"]
    L -->|nothing to compare| C
```

- **Figures.** Python pairs fiscal years that end within 183 days of each other and calculates the ratios. Gemini may cite a row but not write a figure, and MALAMO prints the figure from the cited row.
- **Checks.** A statement is removed, with the reason shown, if it cites unknown evidence, compares the companies without a row or names the wrong company as higher.
- **Failures.** Both tasks run in parallel. If one fails or times out, the result is partial and says what is missing.

[Design and results](docs/decisions/0015-company-comparison-agent.md)

## Retrieval experiments

Filing search was developed experimentally, one change at a time, each recorded in a decision record. The benchmark has 51 queries over full 10-K filings. Hybrid search (H1) fuses the keyword ranker with Gemini embeddings by Reciprocal Rank Fusion and is what the research agent uses.

| Ranking | Recall@1 | Recall@4 | MRR@4 | Record |
| --- | ---: | ---: | ---: | --- |
| Keyword ranker with topic rules (A) | 0.784 | 0.922 | 0.845 | [ADR 0006](docs/decisions/0006-retrieval-evaluation.md) |
| BM25 with the same rules (F) | 0.745 | 0.941 | 0.843 | [ADR 0008](docs/decisions/0008-bm25-ablation.md) |
| Dense embeddings | 0.833 | 0.922 | 0.879 | [ADR 0009](docs/decisions/0009-dense-embedding-retrieval.md) |
| Hybrid, keyword plus dense (H1) | 0.833 | 0.961 | 0.892 | [ADR 0010](docs/decisions/0010-rrf-hybrid-retrieval.md) |

How far to trust this:

- It is a development benchmark. Every case informed earlier fixes, so the scores are not an unseen test. Relevance labels are incomplete, which makes precision a lower bound.
- A separate holdout set was frozen and has not been used. It needs its own approval. [Plan](evals/proposed/independent-retrieval/README.md)
- Hybrid search has not been compared with keyword ranking inside the agent on live questions.
- When embeddings are unavailable, search falls back to keywords, and the report says so.

## Evaluation

The most useful result is a set of ten questions about eight companies that MALAMO had not been tested on. The answer key was written from the 10-Ks first, and the questions were run live once, on December 27, 2026, for an estimated $0.68.

| New questions | Result |
| --- | ---: |
| Figures that match the 10-Ks | 240 of 240 |
| Wrong conclusions | 0 |
| Expected parts answered | 12 of 15 |
| Answerable questions reported as complete | 4 of 8 |
| Forecast and investment questions declined | 2 of 2 |

The figures come from Python, not from the model. The gaps are in the explanations: the checks removed 5 of 51 findings and 6 of 15 summaries, and all 11 were correct. The causes have been corrected, but the corrections were tested offline only, so these numbers describe the version before them. [Results and failures](docs/decisions/0015-company-comparison-agent.md#new-questions-december-27-2026)

Other checks:

| What | How | Result |
| --- | --- | --- |
| Code | 793 pytest tests, lint and format checks, and offline CLI runs, on Linux and Windows | [CI workflow](.github/workflows/ci.yml) |
| Attacks | 10 attacks, run offline with a model that always obeys the attacker | All blocked after fixes. [Security tests](#security-tests) |
| Retrieval regression | The keyword baseline is recomputed on every CI run and compared with the stored record | [Baseline](evals/results/retrieval-baseline.json) |
| Company comparisons, first set | 8 questions, run live twice on December 26, 2026, to find and correct problems; $2.54 including 10 attack runs | All 472 figures matched. Correcting the checks raised complete answers from 1 to 4 of 6. [Results](docs/decisions/0015-company-comparison-agent.md#live-results-december-26-2026) |
| Single-company agent | 9 live runs over 5 cases on December 9, 2026; $0.255 in total | 5 complete, 3 partial (including 1 correct abstention), 1 stopped by the request cap. Every published figure was correct. [Details and failures](docs/evaluation-adaptive.md#results-december-9-2026) |
| Fixed-plan workflow | Benchmarks, extraction fixes and release comparisons | [Evaluation notes](docs/evaluation.md) |

Deterministic checks on figures, scope, citations and recovery gate releases. Live evaluations need a frozen protocol and an approved budget, and the holdout is used once, with separate approval. All live samples are small. A second search that recovers evidence the first one missed has not yet been demonstrated in a live run. [Roadmap](ROADMAP.md)

## Security tests

MALAMO reads filings, accepts requests from other programs and reads the Agent Card of a server it calls. Each of these can carry text meant to misuse it. The tests assume that the model can be fooled: a scripted model obeys every planted instruction, and Python has to stop the result. Ten attacks run on every push, among them a false figure planted in a filing, a forged Agent Card that would send the access token to another address, and an API key repeated in a provider error.

Seven of the ten found a real weakness, and all seven were fixed. In 10 live attack runs Gemini ignored every planted instruction, and one run gave no answer. That is too few to give a rate. [Attacks, fixes and limits](docs/decisions/0016-agent-security.md)

## Production deployment

MALAMO runs at [malamo.duckdns.org](https://malamo.duckdns.org) on a single Compute Engine VM.

```mermaid
flowchart LR
    V["Visitor"] -->|HTTPS| C
    subgraph VM["Compute Engine VM, Docker Compose"]
        C["Caddy<br/>certificates, HSTS, real client IP"] -->|private network| A["MALAMO container<br/>non-root, read-only filesystem"]
        A --- D[("Docker volume<br/>SQLite and embedding cache")]
    end
    AR[("Artifact Registry<br/>private, commit-tagged images")] -->|image pull| VM
    A -->|HTTPS| G["Gemini API"]
    A -->|HTTPS| E["SEC EDGAR"]
    O["Operator"] -->|"IAP tunnel, OS Login with 2-step verification"| VM
```

- **Images.** Each release is a Docker image tagged with its Git commit and stored in a private Artifact Registry repository. Release builds use `docker build --pull --no-cache`, so the current base image and Debian security updates are applied. Artifact Registry scans each image; findings that have no upstream fix, such as those in Perl, ACL, attr and OpenSSL in the Debian base, remain.
- **Runtime.** Docker Compose runs the app and Caddy. The app container runs as an unprivileged user with a read-only root filesystem, no Linux capabilities, a memory limit and a health check. It is not published on a host port; only Caddy reaches it. Caddy terminates HTTPS, sets `Strict-Transport-Security` and passes the visitor's address in a header the client cannot forge. DuckDNS provides the hostname.
- **Access.** The VM runs as a dedicated service account that can only write logs and metrics and read the image repository. SSH is allowed only through Identity-Aware Proxy, with OS Login and two-step verification.
- **Spending and abuse limits.** Gemini requests are capped per UTC day, counted from a persistent usage ledger so a restart does not reset the count; the production template sets 80. Guest sessions, research runs, comparisons and Explore questions are rate-limited per address and overall; visitors share 6 new comparisons a day. `/api/usage` answers only to an operator token.

The procedure for Compute Engine is in [docs/deploy-gce.md](docs/deploy-gce.md), and the settings, limits and smoke test are in [docs/deployment.md](docs/deployment.md).

## Run it

Everything below needs [uv](https://docs.astral.sh/uv/) and Python 3.13.

**Offline CLI, no API key.** This route uses a bundled SEC snapshot and rule-based planning. It runs the deterministic financial, retrieval and evaluation code that CI exercises. It does not run the Gemini agent, so it does not show how live research behaves.

```sh
uv sync --locked --extra gemini --extra web --extra mcp --extra a2a --extra compare
uv run pytest
uv run malamo research MSFT --offline
uv run malamo investigate Apple "What does Apple sell?" --offline
uv run malamo evaluate --format json
uv run python scripts/evaluate_retrieval.py --check evals/results/retrieval-baseline.json
```

**Live web application.** This route calls Gemini and the SEC, and spends the API key's budget: about $0.05 for an investigation and $0.11 for a comparison. Put `GEMINI_API_KEY` and `MALAMO_SEC_USER_AGENT` (a name and contact address that identify you to the SEC) in `.env`, then open <http://127.0.0.1:8512>.

```sh
uv run --locked --env-file .env --extra web --extra gemini --extra a2a --extra compare malamo-web
```

The dense and hybrid retrieval comparisons need Gemini embeddings. The embedding cache is not versioned, so those results cannot be rerun without an API key. [Usage](docs/usage.md)

## Calling MALAMO from another agent

`malamo-a2a` serves the research agent to other programs over A2A. A calling agent finds the skill in the Agent Card, sends a question, follows the progress messages and receives a report with its citations. If the company is unclear, the task pauses and asks. A partial answer is labelled partial and lists the unanswered parts.

The server runs on the local machine only and requires a token. The live site does not offer it to other agents; its Compare page uses it internally. `malamo-compare-companies` runs the comparison agent against it from the command line. An MCP server, `malamo-mcp`, exposes filing search as a single tool. [A2A setup](docs/usage.md#a2a-server) · [Comparison setup](docs/usage.md#compare-two-companies) · [MCP setup](docs/usage.md#mcp-client-setup) · [Design](docs/decisions/0014-a2a-server.md)

## Limitations

- **Scope.** Annual 10-K filings of domestic, exchange-listed issuers outside finance, insurance and real estate. No market data. One company per investigation; comparisons of two companies combine two investigations.
- **Answer quality.** Live quality was measured on a small set of cases. Citation checks do not prove that a generated claim is correct, and they sometimes remove a correct one.
- **Provider timeouts.** Gemini requests can time out. When that happens the run ends as an interruption or a partial report with the collected evidence kept, and it can be resumed. Some investigations therefore need a second attempt.
- **Production check outstanding.** The deployment smoke test includes confirming that a live filing search uses hybrid retrieval without falling back to keywords. That check has not been recorded yet.
- **Single instance.** The deployment is one VM with SQLite. Rate limits are in memory and reset on restart. There is no autoscaling or load balancing, and secrets are kept in a root-only file on the VM. Releases are built and deployed by hand.
- **Guest workspaces are temporary.** Download any report you want to keep.

## Repository

| Path | Contents |
| --- | --- |
| `src/malamo/agent.py`, `agent_tools.py`, `agent_claims.py` | The research agent: the loop, its two SEC tools and the checks on every finding |
| `src/malamo/comparison_agent.py`, `peer_comparison.py` | The LangGraph comparison agent and the calculations it relies on |
| `src/malamo/a2a_server.py`, `mcp_server.py` | Interfaces for other agents |
| `src/malamo/web.py`, `static/` | The web workspace and its front end |
| `tests/`, `evals/`, `scripts/` | Tests, evaluation cases with their results, and the scripts that produce them |
| `docs/decisions/` | 16 decision records: what was chosen, what was rejected and what went wrong |
| `deploy/` | Docker Compose stack and Caddy configuration |

## Technology

Python 3.13, Pydantic, Starlette and Uvicorn, SQLite, the Google Gen AI SDK (Gemini models and embeddings), SEC EDGAR APIs, and a front end in plain HTML, CSS and JavaScript. The comparison agent uses LangGraph, and the agent interfaces use the A2A and MCP Python SDKs. Tests run with pytest and Ruff in GitHub Actions, and releases run in Docker on Google Compute Engine.
