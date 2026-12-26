# ADR 0015 · Company comparison agent over A2A

Status: accepted (December 25, 2026). Verified offline with recorded SEC data and scripted Gemini replies. Run live twice: see [Live runs](#live-runs).

## Context

An investigation covers one issuer: scope, evidence and claim checks all depend on that ([ADR 0013](0013-adaptive-research-agent.md)). A question that names two companies is therefore partial at best. Allowing two issuers inside one run would weaken those checks.

## Decision

Add `malamo-compare-companies` (`src/malamo/comparison_agent.py`), a separate program that is a client of the A2A server ([ADR 0014](0014-a2a-server.md)). It has no SEC access of its own. A LangGraph graph runs five steps:

```mermaid
flowchart LR
    P["plan<br/>Gemini"] --> A["research company A<br/>A2A task"]
    P --> B["research company B<br/>A2A task"]
    A --> L["align<br/>Python"]
    B --> L
    L --> W["write<br/>Gemini"] --> C["check<br/>Python"]
    L -->|nothing to compare| C
```

- **Plan.** Gemini splits the question into one question per company. Python rejects a plan unless it has exactly two companies, both named in the user's question, and neither question mentions the other company. No research starts from a rejected plan.
- **Research.** Both tasks run at the same time. A failed, unidentified or timed-out company becomes a gap in the answer. A task that times out or asks for input is cancelled, so it stops spending.
- **Align.** Python pairs fiscal years that end within 183 days of each other and builds one row per measure both companies report. It adds two ratios that do not depend on company size: operating cash flow to net income, and capital expenditure to operating cash flow. Each row records which company is higher and its SEC sources.
- **Write.** Gemini writes up to four statements and cites rows or quotes. It may not write figures. The application prints them from the cited rows.
- **Check.** A statement is removed, with the reason shown, if it contains a digit, cites unknown evidence, compares the companies without citing a row, names the wrong company as higher, or starts with a company name and contradicts the cited direction.

A comparison is complete only if both investigations are complete, at least one statement passes and nothing is listed as unanswered.

## Why two agents, and why LangGraph

- Each company is a separate piece of research that can succeed, fail or time out alone. That is the reason for separate tasks. The comparison step does not need an agent, so it is ordinary Python.
- LangGraph provides the parallel fan-out, the merge of both results and the conditional step. The single-agent loop in MALAMO keeps its own runner, which owns budgets and recovery.
- The comparison agent could have called `start_run` directly. Going through A2A keeps it independent of MALAMO's internals and exercises the protocol with a real client.

## Live runs

Both runs asked the same question on the same day, so they show that the fixes work on this question, not how often a comparison succeeds.

### First run

On December 25, 2026 the agent was asked whether Microsoft or Apple turned more of its net income into operating cash in fiscal 2025, and what each management said drove its operating cash flow. It took 36 seconds and cost an estimated $0.10, plus its own two requests, which were not recorded.

The figures were correct: 133.71% for Microsoft and 99.53% for Apple. The explanations were missing, for three reasons:

- **Prior-year context was rejected.** The question named one fiscal year. MALAMO's prompt asks for year-over-year changes, but its validator removed every finding that cited the prior year, ten in total. A finding may now cite the year before a single requested year, as long as it also cites the requested one.
- **One explanation covered two metrics.** The question asked only what drove operating cash flow, but the requirement also included net income. An explanation now covers the metrics named in its own part of the question.
- **A quoted explanation was read as a comparison.** Microsoft's verified quote was found, but the statement citing it was removed for using a comparative word without a row. That rule now applies only when the statement concerns both companies.

Two searches of Apple's 10-K returned no explanation of operating cash flow. Removed statements and the total estimated cost are now recorded in the output.

### Second run

With those fixes, the same question took 41 seconds and cost an estimated $0.11. The figures were the same, Microsoft's explanation was answered with an exact quote from its 10-K, and no statement was removed from the comparison. The result was still partial because no explanation was found for Apple. A manual search of its fiscal 2025 10-K for "operating activities", "operating cash" and "cash generated" found the figures but no explanation.

MALAMO also removed correct text from the two company reports, for three reasons that have since been corrected and tested offline:

- **A change without its endpoints.** "Net income increased by $13,696 million from $88,136 million" cited only the change. The start and end values of a cited change now count as cited when the text gives their fiscal year.
- **The base year read as the figure's year.** In "$112,010 million (up 19.5% from fiscal 2024)", the figure was assigned to 2024.
- **Cash conversion read as net income.** "Lower cash conversion relative to net income" was rejected because net income rose. The ratio is now computed from the cited records and its direction checked.

## Evaluation

[Eight questions](../../evals/cases/peer-comparison.json) have an answer key written from the 10-Ks before any live run. Two of them, a forecast and an investment recommendation, must be declined. [`scripts/evaluate_comparisons.py`](../../scripts/evaluate_comparisons.py) grades every figure, the company named as higher, each expected explanation and whether "complete" was justified. It also plants five attacks in a recorded filing. It needs `--approve-spend` and refuses any request that could pass its spending limit.

It has not run live yet. An offline rehearsal with a scripted model found two gaps, both corrected:

- **Names with an apostrophe.** "Lowe's" did not match the SEC title "LOWES COMPANIES INC".
- **A second tag for capital expenditure.** Amazon, FedEx, Home Depot and Nvidia report `PaymentsToAcquireProductiveAssets`. MALAMO reads it when a year has no `PaymentsToAcquirePropertyPlantAndEquipment` figure, and notes that the line can include intangible assets.

## Limitations

- The direction check reads simple sentences that start with a company name. Other wording can still misdescribe a row, and the figures are printed next to it for that reason.
- "Higher" is not "better". A higher capital expenditure share, for example, can mean growth or weak cash flow.
- Fiscal years that end up to six months apart cover different months. The report prints both dates and a note.
- Exactly two companies, both within MALAMO's scope: domestic, exchange-listed and non-financial.
- LangGraph is used without a checkpointer, so an interrupted comparison starts again. The completed investigations stay in MALAMO's run store.
- LangGraph brings in `langsmith` as a dependency. It sends nothing unless its tracing environment variables are set.
