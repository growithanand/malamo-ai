# MALAMO offline demo

The demo opens a UPS report from a recorded Gemini benchmark run and includes the filings for follow-up questions. It also uses bundled Home Depot and Union Pacific filings to show timeout recovery and an MCP query. Once dependencies are installed, the demo runs without internet access or credentials.

## Run it

Run these commands from the repository root. The first installs the locked dependencies. The second runs the checks, prepares the saved reports, and starts the browser workspace.

```sh
uv sync --locked --extra gemini --extra web --extra mcp
uv run --locked --offline --no-sync python scripts/portfolio_demo.py --serve
```

Start in **Explore** and try “Is profit the same as cash?” to see a source-backed learning note and a separate hypothetical example. Choose a company from the snapshot to prepare an investigation. Running it requires selecting **Run investigation** in Research. The saved result returns to Explore.

Choose **Saved reports** and open the **UPS** investigation to see the recorded answer. The **Research activity** panel shows the two tools Gemini chose. In **Findings**, follow the citation for management’s two explanations. Open **Trace figures** to check how the $116 million change was calculated, or **Run details** to see the model and tool timings. [Local workspace](http://127.0.0.1:8512) · [Markdown export](../examples/ups-operating-cash-flow.md) · [Report JSON](../examples/ups-operating-cash-flow.json)

Choose **Discuss with Assistant** from the UPS report, then select **Summarize the findings** or **Show the figures**. The Assistant uses the stored report and makes no live requests. To search the bundled annual filing for new evidence, return to the report and select **Search filings**. Try “What does UPS say about its domestic package business?” This search preserves the report’s cutoff. The Home Depot reports show a simulated Gemini timeout and a partial answer to a pricing question. **Try Home Depot example** runs a fresh investigation using local rules. Omit `--serve` to run the checks without starting the workspace.

## Rerun the UPS question with Gemini

The saved report used Gemini 4 Hydrogen and an SEC snapshot with filings available by November 1, 2025. To run the same question and snapshot again, load your `GEMINI_API_KEY` from `.env` and use a new output directory. The run makes up to two paid Gemini requests and may produce different wording or tool choices. The output contains each stage’s measurements and the report reopened from SQLite. [Recorded run and review](evaluation.md#rerun-after-the-extraction-fixes)

```sh
uv run --locked --env-file .env --extra gemini python scripts/evaluate_investigations.py --case ups-operating-cash-flow-drivers --cases evals/cases/investigation-unseen.json --fixture-dir evals/fixtures/unseen-filings --output reports/ups-benchmark
```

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

- The recorded UPS report saves to the history store that the browser uses. A follow-up about its domestic package business finds cited passages in the bundled 10-K.
- The Home Depot investigation completes with citations after a simulated Gemini timeout. The trace records one model attempt and the switch to local planning. This fallback applies to the offline snapshot only; a live investigation interrupts instead of switching to local rules (ADR 0012).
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

Built a Gemini-powered SEC filing research assistant with traceable citations and a read-only MCP interface. Diagnosed two filing extraction failures and improved the end-to-end benchmark from 8/12 to 10/12 on the same questions.
