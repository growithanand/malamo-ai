# MALAMO AI

Ask a question about a U.S. company. Gemini chooses what to look up in its SEC filings, then drafts a summary when the search returns supporting passages. MALAMO keeps the questions it searched, the excerpts it found, and the figures it calculated so you can follow the answer back to the filing.

## How Union Pacific defines free cash flow

> How does Union Pacific define free cash flow in its latest annual filing?

In the first evaluation, the local planner saw “free cash flow” and pulled financial figures. Gemini recognized the request for the company’s definition and chose a filing search. [Evaluation notes](docs/evaluation.md#gemini-planning-on-the-same-filings)

A live rerun used filings available through November 1, 2025. Gemini chose the search, MALAMO found the management discussion, and Gemini summarized the passage. Union Pacific defines free cash flow as cash from operations after subtracting cash used in investing activities and dividends paid. The answer links directly to the passage. [Union Pacific’s fiscal 2024 10-K](https://www.sec.gov/Archives/edgar/data/100885/000010088525000042/unp-20241231.htm#idba64231467a472f8d7c1b3c8b6a4729_52)

In the workspace, **Research activity** shows Gemini’s choices and the searches in order. **Findings** shows the cited summary alongside the original excerpts. If the question calls for financial calculations, **Trace figures** links to the reported facts that Python used. The investigation is saved locally, with its plan, evidence, and answer available to reopen or export.

![MALAMO showing a Microsoft cash-flow investigation, the tools it ran, and a cited SEC excerpt](docs/images/workspace.jpg)

## When the filing comes up short

Gemini’s search once returned a paragraph about Home Depot’s installation services in response to a question about free water-heater installation. The paragraph gave no price. That case now tests that a price question stays **Partial** unless the filing supports the price for the service asked about. If Gemini times out or returns an invalid plan, MALAMO continues with its local planner. If a summary fails its citation checks, you can still read the retrieved evidence. [Price regression](docs/evaluation.md#price-evidence-regression) · [75-second fallback walkthrough](docs/demo.mp4)

## From question to saved report

In a ten-question run with Gemini and frozen SEC filings, **6 of 10** saved reports met every review criterion. Both questions the filings could not answer were marked partial. All ten reports reopened successfully. The run used **15 Gemini requests**, cost an estimated **$0.052**, and took a median **3.82 seconds** per question. [Questions, results, and how to rerun](docs/evaluation.md#end-to-end-investigation-review)

One report was marked complete after it described how Home Depot used commercial paper and long-term debt to finance the SRS acquisition. The filing also says Home Depot used cash on hand. The search missed that passage, so the final answer missed one of the funding sources. [Home Depot’s financing disclosure](https://www.sec.gov/Archives/edgar/data/354950/000035495025000085/hd-20250202.htm#i67080f5ae94d4415b551275add3209ce_52)

After fixing retrieval and coverage checks, the same ten questions passed **9 of 10**. The Home Depot financing answer cited all three sources. The remaining NVIDIA comparison retrieved both filings and reached its summary token limit. It passed a separate retest with a larger allowance for two-filing summaries. [Regression results](docs/evaluation.md#rerun-after-the-coverage-fixes)

## Run an investigation

With your Gemini API key and SEC contact set in `.env`, launch the workspace and enter a company and question. **Live SEC** and **Use Gemini** are selected when both are configured. An investigation uses one request to plan the search and up to one more to summarize the excerpts. [Setup and CLI commands](docs/usage.md) · [Open the local workspace](http://127.0.0.1:8512)

```sh
uv run --locked --env-file .env --extra web --extra gemini malamo-web
```

The offline demo uses bundled filings and saved reports. The MCP client can run the same filing search directly. [Run the offline demo](docs/demo.md) · [MCP setup](docs/usage.md#mcp-client-setup) · [Roadmap](ROADMAP.md)
