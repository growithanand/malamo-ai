# ADR 0015 · Company comparison agent over A2A

Status: accepted (December 25, 2026). Verified offline with recorded SEC data and scripted Gemini replies. Run live once, with a partial result: see [First live run](#first-live-run).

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

## First live run

On December 25, 2026 the agent was asked whether Microsoft or Apple turned more of its net income into operating cash in fiscal 2025, and what each management said drove its operating cash flow. It took 36 seconds and cost an estimated $0.10, plus its own two requests, which were not recorded.

The figures were correct: 133.71% for Microsoft and 99.53% for Apple. The explanations were missing, for three reasons:

- **Prior-year context was rejected.** The question named one fiscal year. MALAMO's prompt asks for year-over-year changes, but its validator removed every finding that cited the prior year, ten in total. A finding may now cite the year before a single requested year, as long as it also cites the requested one.
- **One explanation covered two metrics.** The question asked only what drove operating cash flow, but the requirement also included net income. An explanation now covers the metrics named in its own part of the question.
- **A quoted explanation was read as a comparison.** Microsoft's verified quote was found, but the statement citing it was removed for using a comparative word without a row. That rule now applies only when the statement concerns both companies.

Two searches of Apple's 10-K returned no explanation of operating cash flow. Whether the filing contains one has not been checked. Removed statements and the total estimated cost are now recorded in the output. The fixes have been tested offline, not in a second live run.

## Limitations

- The direction check reads simple sentences that start with a company name. Other wording can still misdescribe a row, and the figures are printed next to it for that reason.
- "Higher" is not "better". A higher capital expenditure share, for example, can mean growth or weak cash flow.
- Fiscal years that end up to six months apart cover different months. The report prints both dates and a note.
- Exactly two companies, both within MALAMO's scope: domestic, exchange-listed and non-financial.
- LangGraph is used without a checkpointer, so an interrupted comparison starts again. The completed investigations stay in MALAMO's run store.
- LangGraph brings in `langsmith` as a dependency. It sends nothing unless its tracing environment variables are set.
