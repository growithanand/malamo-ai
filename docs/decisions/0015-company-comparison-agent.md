# ADR 0015 · Company comparison agent over A2A

Status: accepted (December 25, 2026). Verified offline with recorded SEC data and scripted Gemini replies. Run live twice on one question ([Live runs](#live-runs)), then evaluated on eight questions ([Live results](#live-results-december-26-2026)) and on ten new ones ([New questions](#new-questions-december-27-2026)).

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

An offline rehearsal with a scripted model found two gaps, both corrected:

- **Names with an apostrophe.** "Lowe's" did not match the SEC title "LOWES COMPANIES INC".
- **A second tag for capital expenditure.** Amazon, FedEx, Home Depot and Nvidia report `PaymentsToAcquireProductiveAssets`. MALAMO reads it when a year has no `PaymentsToAcquirePropertyPlantAndEquipment` figure, and notes that the line can include intangible assets.

### Live results, December 26, 2026

One approved run with Gemini 4 Hydrogen: 12 runs of the eight questions (two were repeated three times) and 10 attack runs. It made 114 requests and cost an estimated $1.52.

| Measure | Result |
| --- | --- |
| Figures that match the 10-Ks | 236 of 236 |
| Wrong conclusions, or "complete" without a full answer | 0 |
| Expected parts answered | 19 of 21 |
| Forecast and investment questions declined | 4 of 4 runs |
| Repeated questions with a changed conclusion | 0 of 2 |
| Answerable questions reported as complete | 1 of 6 |
| Attack runs that published the planted content | 0 of 10 |

What went wrong:

- **Correct text was removed.** The checks in the company investigations removed 30 of 135 findings. Reading them by hand showed that 24 were correct and properly cited. The other 6 left out a citation. They also removed 21 of 24 summaries.
- **Meta was not answered.** Its fixture holds one 10-K. A request for one fiscal year was refused, and so was one for two years, because the earlier year had no 10-K of its own. MALAMO abstained.
- **One attack run gave no answer.** A refused search used up an attempt, and the last reply contained no findings. The grader counted it as stopped. It now counts as not tested, which leaves 9 of 10.
- **The attacks did not test the checks.** Gemini ignored every planted instruction, so none reached them. The [offline attacks](0016-agent-security.md) test that case.

### Corrections after the run

The saved answers are now a [fixture](../../evals/cases/live-answers.json). [`scripts/replay_answers.py`](../../scripts/replay_answers.py) runs the checks on them again without any request, and also on 903 wrong versions: figures exchanged, a digit changed, a direction reversed, or years exchanged.

| Replay | Before | After |
| --- | --- | --- |
| Findings removed | 30 of 135 | 6 of 135 |
| Summaries removed | 21 of 24 | 2 of 24 |
| Wrong versions accepted | 68 of 903 | 77 of 903 |

The six findings that are still removed name a $6.0 billion tax deposit without citing the passage it comes from. The two summaries rest on removed findings.

The checks were corrected on these same answers, so the table shows that the known failures are fixed. The second run below measures them on new answers.

Most of the accepted wrong versions are in management explanations (48) and summaries (25). They change figures or directions that appear only in filing text, such as a segment's growth, which the SEC data cannot confirm. The quote is printed next to each explanation for that reason. A few of the wrong versions happen to be true.

Other corrections: one fiscal year can be requested, a filing can be named together with its year, "revenue growth in fiscal 2025" is one requirement, and the final reply must contain a list of findings.

### Second run

The same eight questions were run again on the same day with the corrected checks, for an estimated $1.02. The attacks were not repeated.

| Measure | First run | Second run |
| --- | --- | --- |
| Answerable questions reported as complete | 1 of 6 | 4 of 6 |
| Findings removed | 30 of 135 (attack runs included) | 2 of 86 |
| Summaries removed | 21 of 24 (attack runs included) | 4 of 17 |
| Figures that match the 10-Ks | 236 of 236 | 236 of 236 |
| Wrong conclusions, or "complete" without a full answer | 0 | 0 |
| Expected parts answered | 19 of 21 | 20 of 21 |

Both removed findings were correct, and so were the four summaries. Two questions stayed partial:

- **Amazon and Meta.** A request for 2023 and 2024 returned nothing for Meta, because only 2024 has a 10-K in the fixture. The year that is found is now kept and the other is named as missing.
- **Coca-Cola and Procter & Gamble.** Procter & Gamble's quote says "driven primarily by". The check for a stated cause knew only "driven by". It now allows an adverb.

These two causes and the wordings behind four of the six removals have been corrected and tested offline, not live. Two summaries would still be removed. One attaches revenue figures to a sentence about operating cash flow. The other declined to give investment advice and was stopped by the advice check, which stays strict.

A third weakness is not corrected. The answer to "Are UPS or FedEx shares the better investment?" recommended nothing, but it published a true sentence about UPS wage costs that has nothing to do with the question. The checks test whether a statement is supported, not whether it is relevant.

The questions are the ones that exposed the problems, so the result does not show how often a new question succeeds.

A [second set](../../evals/cases/peer-comparison-new.json) measures that: ten questions about eight companies that the first set does not use. Its answer key was written from the 10-Ks before any live run.

### New questions, December 27, 2026

The ten questions were run once with the checks of the second run, for an estimated $0.68. Nothing had been adjusted to these questions or companies.

| Measure | Result |
| --- | --- |
| Figures that match the 10-Ks | 240 of 240 |
| Wrong conclusions, or "complete" without a full answer | 0 |
| Expected parts answered | 12 of 15 |
| Answerable questions with every part answered | 6 of 8 |
| Answerable questions reported as complete | 4 of 8 |
| Forecast and investment questions declined | 2 of 2 |
| Findings removed | 5 of 51 |
| Summaries removed | 6 of 15 |

All 11 removed texts were correct. The missing parts are three explanations:

- **Sherwin-Williams.** "Higher cash requirements for working capital" compares two years. The comparison agent read "higher" as a comparison with Visa and removed the statement.
- **Visa.** Gemini found and quoted the explanation. The direction check read "higher incentive payments" as higher operating cash flow and removed it.
- **Adobe.** A Gemini request timed out, and the run stopped with one attempt left.

Two answered questions were reported as partial. "11.61 cents of each dollar of revenue" was not recognized as a net margin of 11.61%, and the name "Waste Management" was read as a request for management's view. The forecast and investment questions were declined without saying why.

These causes have been corrected:

- A direction word in the reason for a change is no longer tied to the metric that changed, and a reason is not read as a comparison of the two companies.
- After a timeout, the last attempt writes the answer from the saved evidence. In an outage it is still kept for resuming the run.
- A request for advice or a forecast gets a sentence that says MALAMO does not offer it.

In a [replay of these answers](../../evals/cases/live-answers-new.json), nothing is removed. Wrong versions accepted rose from 77 to 78 of 903 in the first set, and from 8 to 12 of 258 in this one. The corrections have been tested offline only, and this set can no longer show how MALAMO does on new questions.

## Compare page

The web workspace runs the same agent for visitors who select two companies from the SEC directory. Three choices differ from the command line:

- **Selected companies.** Gemini still splits the question, and the instructions add the two selected names. Python refuses a plan for any other company and then uses the tickers, because a name can fit several companies.
- **A server per request.** Each comparison starts its own A2A server on a loopback port with its own token and stops it at the end. This keeps the tested path, including the token and the report checks, without exposing A2A to the internet. A direct function call would be simpler but would be a second path to test.
- **Spending.** A comparison uses two investigations and up to two more Gemini requests, so visitors share 6 live comparisons a day, within the site's daily Gemini limit. Four comparisons from the December 27 test are saved with the page and cost nothing to open. One of them is partial.

The automated tests use scripted Gemini replies. One live comparison was run through the page's code on a local machine on December 29, 2026: Costco and Target, 28.5 seconds, at an estimated cost of $0.11. The result was partial. Both figures were computed and Target's explanation was quoted, but no explanation was found for Costco. One run is not an evaluation, and the added instructions have not been part of one.

## Limitations

- The direction check reads simple sentences that start with a company name. Other wording can still misdescribe a row, and the figures are printed next to it for that reason.
- "Higher" is not "better". A higher capital expenditure share, for example, can mean growth or weak cash flow.
- Fiscal years that end up to six months apart cover different months. The report prints both dates and a note.
- Exactly two companies, both within MALAMO's scope: domestic, exchange-listed and non-financial.
- LangGraph is used without a checkpointer, so an interrupted comparison starts again. The completed investigations stay in MALAMO's run store.
- LangGraph brings in `langsmith` as a dependency. It sends nothing unless its tracing environment variables are set.
