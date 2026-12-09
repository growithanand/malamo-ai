# MALAMO AI

MALAMO is a research assistant for U.S. public companies. Gemini plans the search and writes a cited answer from retrieved SEC filings. Python calculates the financial figures, and the workspace saves the plan, evidence, and answer together so you can reopen the report and check how it was produced.

## Why did UPS’s operating cash flow fall?

> How much did UPS's operating cash flow change in 2024, and what two factors did management list as reducing it?

Gemini split the question into two tool calls. The financial tool calculated a **$116 million decline**, from $10.238 billion in 2023 to $10.122 billion in 2024. The filing search found management’s two explanations, lower net income and increased 401(k) plan contributions. Gemini used that passage in its summary. [Open the saved report](examples/ups-operating-cash-flow.md) · [UPS’s 2024 10-K](https://www.sec.gov/Archives/edgar/data/1090727/000109072725000019/ups-20241231.htm#ic898c058b5624d8ab283092902191392_79)

The first benchmark run got the dollar change right but missed the explanation. The parser discarded a short bullet that said UPS increased its 401(k) contributions. It also missed Amazon’s Business sections because their headings were inside layout tables. Preserving those headings and keeping bullets with the sentences that introduce them recovered the evidence in both cases. [Extraction failures and fixes](docs/evaluation.md#first-run-on-four-new-issuers)

## What the evaluation found

| Gemini 4 Hydrogen on 12 filing questions | Passed | Correctly left unanswered | Median time | Estimated total cost |
| --- | ---: | ---: | ---: | ---: |
| First run across four previously untested issuers | 8/12 | 3/3 | 4.14 s | $0.063 |
| Rerun after extraction fixes, using the same questions and filings | 10/12 | 3/3 | 5.08 s | $0.074 |

Each saved report was checked against an answer key written before the first run. A pass required a complete, supported answer or a correct partial report when evidence was missing. The rerun verified the fixes on known cases. Two summaries still failed citation checks, so those reports showed the retrieved evidence and stayed partial. [Review criteria and measurements](docs/evaluation.md#first-run-on-four-new-issuers) · [Per-question rerun results](evals/results/investigation-unseen-parser-regression.json)

On a later benchmark across six new issuers, the Gemini workflow delivered **19/23** complete, supported answers or appropriate evidence gaps. The local workflow delivered **11/23** and retrieved the expected evidence in all 23 scored cases. Both workflows used the same frozen filings. [Paired investor benchmark](docs/evaluation.md#investor-question-release-benchmark)

A stricter benchmark on four additional issuers scored **5/12** for Gemini on the first run. Fixes to planning, evidence selection, and report status brought the same cases to **11/12** in a full rerun, with the expected evidence in **12/12** and zero planning fallbacks. The remaining Adobe comparison passed a separate live retest. [First-run rubric and regression results](docs/evaluation.md#first-run-gemini-benchmark)

## Open the demo without an API key

From the repository root, install the locked dependencies and launch the offline workspace.

```sh
uv sync --locked --extra gemini --extra web --extra mcp
uv run --locked --offline --no-sync python scripts/portfolio_demo.py --serve
```

Choose **Saved reports** and open the UPS investigation from the recorded Gemini run. **Discuss with Assistant** opens a conversation grounded in that saved report. **Run details** shows the model calls and timings. **Trace figures** links the cash-flow change to the reported amounts and the source 10-K. [Open the local workspace](http://127.0.0.1:8512) · [Demo and live rerun instructions](docs/demo.md)

![MALAMO showing a Microsoft cash-flow investigation, the tools it ran, and a cited SEC excerpt](docs/images/workspace.jpg)

The demo also includes a simulated Gemini timeout on the offline snapshot that switches to local planning (live investigations now stop with an explicit interruption instead; see [ADR 0012](docs/decisions/0012-gemini-first-direction.md)), a question the filing leaves unanswered, and a read-only MCP check that compares its response with the local filing search. [75-second fallback walkthrough](docs/demo.mp4) · [MCP setup](docs/usage.md#mcp-client-setup)

## Run a live investigation

With your Gemini API key and SEC contact set in `.env`, launch the workspace and ask a question in **Explore**. Gemini can clarify the question, look up the company, or prepare a research proposal. **Live SEC** and **Use Gemini** carry through to Research. A live investigation is adaptive: Gemini chooses each SEC research step after reading the previous result, and Python validates the scope, the figures and every citation. An interrupted run can be resumed. [Adaptive research design](docs/decisions/0013-adaptive-research-agent.md)

```sh
uv run --locked --env-file .env --extra web --extra gemini --extra adk malamo-web
```

[CLI commands and setup](docs/usage.md) · [Roadmap](ROADMAP.md)
