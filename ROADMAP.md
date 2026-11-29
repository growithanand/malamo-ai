# MALAMO roadmap

| Release | Research experience | Acceptance |
| --- | --- | --- |
| v0.1 · SEC financial brief | Generate a three-year annual brief from a ticker. | Review Apple and Microsoft against their 10-Ks. Exercise offline replay, source failures, and the live SEC path. |
| v0.2 · Filing research assistant | Ask focused questions about a company and receive cited answers. | Retrieve targeted filing passages. Use optional Gemini 4 Hydrogen synthesis with validated evidence references and a deterministic fallback. |
| v0.3 · Bounded research agent | Compare filings, choose a small set of research tools, and eventually resume interrupted runs. | Establish fixed comparison and plan-and-execute baselines. Measure tool selection and evidence coverage on identical questions and sources. Deliver a visible research trace and demonstrate recovery within a budget. |
| v0.4 · Investment analysis | Research business risks and explore cash-flow scenarios and valuation assumptions. | Verify scenario math. Review market-data licensing, cost, and freshness before using prices. |
| v0.5 · Research workspace | Browse saved reports, trace figures, and ask follow-up questions. | Reopen a research run with its evidence and execution trace. |
| v1.0 · Portfolio release | Run a reproducible demo and export a report. | Publish measured evaluations and failure cases, document Docker setup, and write the technical case study. |

The bounded agent earns its place by improving evidence coverage or recovery on the same research tasks. The deterministic financial brief remains the benchmark for numeric correctness.
