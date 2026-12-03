# MALAMO offline demo

The demo uses complete SEC filings for Home Depot and Union Pacific. The Gemini SDK request runs against a local test transport that raises a timeout. Once dependencies are installed, the demo runs without internet access or credentials.

## Run it

Run these commands from the repository root. The first installs the locked dependencies. The second runs the checks, saves the two reports, and starts the browser workspace.

```sh
uv sync --locked --extra gemini --extra web --extra mcp
uv run --locked --offline --no-sync python scripts/portfolio_demo.py --serve
```

Open the workspace and choose **Saved reports** to see the simulated timeout and the partial answer. If you have run the demo more than once, open the latest report for each question. **Try Home Depot example** runs a fresh investigation using local rules. Omit `--serve` to run the checks without starting the workspace. [Local workspace](http://127.0.0.1:8512)

## 75-second walkthrough

[Watch the captioned walkthrough](demo.mp4)

| Time | Show | Explain |
| --- | --- | --- |
| 0–12 s | Open the Home Depot cash-flow investigation. | “I asked why operating cash flow fell. MALAMO uses the filed annual figures to calculate a decline of $1.362 billion.” |
| 12–27 s | In **Trace figures**, choose **Operating cash flow** and switch between the two latest fiscal years. | “The reported figures are $21.172 billion and $19.810 billion. Each figure links to its filed fact.” |
| 27–42 s | Open **Run details**. | “This demo simulates a timeout in the Gemini request. Local rules select the tools and the run finishes. The report shows the timeout and leaves cost unavailable because the provider returned no usage.” |
| 42–56 s | Open the saved question about free electric water heater installation. | “The filing mentions installation. It gives no price, so MALAMO marks this question partial.” |
| 56–66 s | Show the MCP check in the terminal. | “An MCP client gets the same four excerpts as the local filing workflow for a Union Pacific question.” |
| 66–75 s | Show the evaluation results. | “On the 12-question set, local planning passed eight and the saved Gemini plans passed ten.” |

## What the script checks

- The Home Depot investigation completes with citations after a simulated Gemini timeout. The trace records one model attempt and the switch to local planning.
- The installation question returns a partial answer with zero supporting excerpts.
- An MCP client starts the server and asks how Union Pacific defines free cash flow. Its structured response matches the result from the local filing workflow, including all four cited passages.

The 12-question scores come from replay on the same frozen filings. An earlier live Gemini planning run cost an estimated $0.0287 for 12 requests. [Evaluation results and missed cases](evaluation.md#full-filing-holdout)

## Design and trade-offs

| Decision | Reason |
| --- | --- |
| Use Python for financial calculations. | Each number can be checked against its SEC tag, fiscal period, and filing accession. |
| Give Gemini a fixed set of tools and requests. | The planner can refine the searches. If its request fails or its plan is invalid, local rules can still run the investigation. |
| Reuse the filing workflow in MCP. | A second client can retrieve the same evidence without maintaining another search implementation. |
| Keep the original filings for evaluation. | Replaying on the same questions and documents isolates code changes. A fresh live test is still needed to measure changes in model behavior. |

## Résumé wording

Built an SEC filing research tool with cited financial calculations, Gemini timeout recovery, and a read-only MCP interface. Evaluated local and Gemini planning on 12 questions using complete filings.
