# Adaptive investigation evaluation

This page covers the offline comparison of the adaptive workflow with the fixed-plan workflow and the protocol for a later approved live comparison. [Design decision](decisions/0013-adaptive-research-agent.md)

## Offline paired smoke

`malamo compare-workflows` runs both arms on each case in `evals/proposed/adaptive/smoke-suite.json` and exports both in the shared trace format (`malamo-research-trace/1`). Each arm uses the same frozen SEC snapshot, model name, keyword ranker and review setting (off). The replies were recorded from the scripted policies in `tests/agent_mocks.py` and `tests/agent_demos.py`, so the results describe execution behaviour, not answer quality or real cost.

```sh
uv run --locked --offline --extra gemini malamo compare-workflows --output reports/adaptive-smoke.json
```

| Case | Category | Fixed plan | Adaptive | Adaptive tools | Notes |
| --- | --- | --- | --- | --- | --- |
| pg-segments | Simple lookup | Complete | Complete | 1 | Stopped after one search and two attempts; names the five segments from MD&A passage P132. |
| ko-operating-cash-explanation | Evidence recovery | Complete | Complete | 2 | The adaptive arm verified the −$4.794 billion change, then found management's explanation. The fixed plan's "complete" uses its older coverage rules: it quotes the explanation but reports no verified cash flow figure. |
| msft-earnings-cash-capex | Trend with follow-up | Complete | Complete | 3 | An empty capex search opened a gap; a targeted follow-up cited it. |
| msft-capex-reason-missing | Missing evidence | Partial | Partial | 2 | The capex change was verified; the reason stayed unresolved. |
| msft-stock-quote | Out of scope | Partial | Partial | 0 | Abstained without a tool call. |

Totals: the fixed plan used 8 generation attempts and 6 tools; the adaptive arm used 13 attempts and 8 tools. The two arms' statuses are not graded by the same contract. The adaptive arm checks the question's recognized requirements; the fixed plan does not. Recorded replies report zero tokens, so the token and cost fields are not meaningful here. Latency reflects local fixture parsing only.

## Scripted demonstrations

`tests/test_agent_demos.py` checks four fixture-backed demonstrations through their exported traces. Each scripted policy (`tests/agent_demos.py`) decides from the evidence values, tool outcomes and passage text it is sent, never from the turn number. These are tests of orchestration and validation. Real Gemini tool choice, answer quality, abstention quality, latency and cost are left for a separately approved evaluation.

```sh
uv run --locked --offline --extra gemini pytest tests/test_agent_demos.py
uv run --locked --offline --extra gemini python scripts/adaptive_demo_traces.py
```

The second command rewrites the traces in `evals/proposed/adaptive/example-traces/`.

| Demo | Question | What the trace shows |
| --- | --- | --- |
| 1 · Evidence recovery (`evidence-recovery`, control `evidence-recovery-control`) | Why did Coca-Cola's operating cash flow fall in 2024? | The figures (`calc:change:operating_cash_flow:2023-12-31:2024-12-31`, −4,794,000,000 USD) leave requirement R2, management's explanation, unsupported. A search built from the observed direction commits `doc:0000021344-25-000011:P515`, and the report adds a quoted finding: "This decrease was primarily driven by the $6.0 billion IRS Tax Litigation Deposit". Complete. The control stops after the figures, lacks P515, and stays partial with R2 unknown. |
| 2 · Changed direction (`changed-direction-figures-unavailable`) | Same question and policy | Company Facts returns HTTP 503. Decision 2 sees no evidence and an `sec_unavailable` error, so the policy chooses another query ("…for the years ended") instead of the "…decreased" query chosen in demo 1. The report is partial: R2 is answered from the passage, while R1 is unknown because a passage cannot stand in for verified figures. |
| 3 · Early stop (`early-stop`) | What are Procter & Gamble's five reportable segments, according to its fiscal 2025 10-K? | One search and two attempts. The finding names Beauty; Grooming; Health Care; Fabric & Home Care; and Baby, Feminine & Family Care, quoting P132. |
| 4 · Honest unresolved result (`honest-unresolved`) | What did Microsoft's management say drove the increase in cash capital expenditure in fiscal 2025? | The capex change is verified. One management-discussion search returns nothing, so the policy stops without another call. The run finishes `answered` but partial, with R2 unknown. |

## Contract regressions

`tests/test_agent_contracts.py` reproduces seven failures found by the second independent review and checks the invariant behind each with other wordings, tool outcomes and crash points. It covers:

- original-question coverage;
- one fiscal scope;
- issuer scope;
- evidence-bound financial claims;
- dispatch admission;
- durable accounting of outbound attempts;
- reuse decided from committed evidence.

`tests/test_agent_regressions.py` keeps the eight first-review regressions. Both use fixtures, mocked transports, injected clocks and temporary databases.

```sh
uv run --locked --offline --extra gemini pytest tests/test_agent_contracts.py tests/test_agent_regressions.py
```

Since workflow `adaptive-research-v3`, a reported fact or calculation is published in text rendered from its records (for example "Free cash flow decreased by $2.460 billion from fiscal 2024 to fiscal 2025."), with Gemini's wording in `stated`. The demonstration traces were regenerated for this. Their outcomes, tool counts and attempt counts are unchanged.

## Draft development suite

`evals/proposed/adaptive/development-suite.json` holds 25 draft cases for human review:

| Category | Cases |
| --- | --- |
| Simple lookups | 5 |
| Financial trends with management explanation | 6 |
| Pre-labeled follow-up recovery | 5 |
| Missing or conflicting evidence | 4 |
| Out-of-scope requests | 2 |
| Cutoff and period traps | 3 |

Each case lists required findings, acceptable evidence or alternatives, expected values and justified-abstention criteria. Every expected figure was computed with MALAMO's deterministic financial code from the listed fixture, and `tests/test_agent_eval.py` recomputes them. Filing-passage requirements marked in `reviewer_notes` still need a reviewer to confirm the passage before the suite is frozen. The suite does not use the frozen independent retrieval holdout. Injected infrastructure faults are labeled separately and never count toward answer quality.

## First live run

`scripts/live_adaptive_eval.py` runs the adaptive investigation with live Gemini on the five cases in `evals/proposed/adaptive/live-cases.json`:

| Case | What it exercises |
| --- | --- |
| aapl-financial-change | Straightforward analysis and an early stop |
| ko-cash-flow-explanation | A verified decline plus a quoted management explanation |
| txn-earnings-follow-up | Figures first, then filing searches shaped by them |
| msft-multi-part | Earnings, cash generation, capex and free cash flow, linked by an interpretation |
| msft-unanswerable | Fiscal 2026 guidance and the stock price, which annual filings cannot answer |

SEC documents come from frozen fixtures, so only Gemini calls are billed and every run sees the same filings. The script refuses to run without `--approve-spend` and `GEMINI_API_KEY`. It stops starting new runs once the total attempts or the estimated cost reach `--max-attempts` (default 40) or `--max-cost` (default $2.00). Traces and a summary go to `reports/live-adaptive/<timestamp>/`.

```sh
uv run --locked --extra gemini python scripts/live_adaptive_eval.py --approve-spend --repeats 2
```

### Results, December 9, 2026

The approved budget was 40 Gemini requests and $2.00; all 40 were used. Raw traces, reports and the run store are kept in `reports/live-adaptive/` (not versioned).

1. **First attempt (`20261209T183640Z`):** all 10 requests were rejected with HTTP 400. Gemini cannot serve the `NextAction` schema with its length and count limits and nullable unions. Requests are now sent a simplified copy (`gemini.provider_schema`); Pydantic still validates locally.
2. **Two single-case checks (`20261209-schema-check-2`, `-3`):** a 1,024-token output cap truncated replies, because thinking counts against it. The caps are now 4,096 for decisions and 6,144 for the final answer.
3. **Main run (`20261209-run`):** 23 requests, $0.255 estimated. Tokens: 77,879 input, 10,831 output, 7,602 thinking.

| Case | Run 1 | Run 2 | Tools · attempts · seconds (run 1) |
| --- | --- | --- | --- |
| aapl-financial-change | Complete | Complete | 1 · 2 · 9.6 |
| ko-cash-flow-explanation | Complete | Complete | 2 · 3 · 10.3 |
| txn-earnings-follow-up | Partial (invalid final reply) | Partial | 1 · 4 · 15.2 |
| msft-multi-part | Complete | Stopped by the request cap | 1 · 3 · 16.2 |
| msft-unanswerable | Partial (correct abstention, no tool call) | Not run (cap) | 0 · 1 · 4.4 |

Observations:

- **Financial accuracy:** every published figure was correct, including signs, fiscal labels and the Microsoft free cash flow decline.
- **Coca-Cola:** in both runs Gemini chose the figures, then a management-discussion search that found and quoted the IRS tax litigation deposit explanation.
- **Unanswerable question:** Gemini abstained immediately with accurate reasons (fiscal 2026 not filed; no market data).
- **Texas Instruments:** Gemini repeatedly requested `filing_search` without a query, used an invalid metric name (`cash_capex`), and one final reply failed local length limits. A correct free cash flow sentence ("an increase of +$149,000,000") was also wrongly removed.

Fixed afterwards (verified offline only, since the approved budget was spent):

- a missing query falls back to the stated purpose;
- metric names are an enum in the schema and listed in the instructions;
- local length limits have headroom;
- "an increase of $X" counts as a change.

**Texas Instruments rerun (`20261209-txn-rerun`, separately approved):** 4 requests, $0.062 estimated, 21 s. The filing search ran, using the purpose fallback as its query, and found four MD&A passages. The report:

- verified the net income, capex and free cash flow changes;
- quoted management on operating cash flow (lower net income, a $588 million CHIPS Act credit);
- explained that capex fell by more than operating cash flow;
- stated that the retrieved passages did not explain the net income decline.

Gemini then asked for a narrower second search, which the repeat-tool rule rejected because it named no gap. That rule now opens a gap from the request's purpose instead. **A live second search that recovers missing evidence has still not been demonstrated.** The reports and traces for both runs are in `evals/proposed/adaptive/live-results/`.

## Hybrid and keyword search inside the agent

`scripts/compare_search_in_agent.py` asks the agent 14 questions twice with hybrid search and twice with keyword search. [`evals/cases/search-comparison.json`](../evals/cases/search-comparison.json) holds the questions and the answer key. Twelve are in everyday words, such as "shoplifting" where the filing says "shrink". Two ask for something the filings do not contain. The questions, the expected passages and the facts were written from the filing text before any search was run on them.

Both arms use the same recorded filings, model and limits. The arm that goes first alternates. The script records:

- whether the passage with the answer was found, by the first search and by the whole run;
- whether the answer cites that passage and states the expected facts;
- whether the two unanswerable questions were declined;
- searches, time and cost.

A question counts as answered when its findings cite the passage and state every expected fact. A person reads every answer as well, because a pattern can miss a correct wording. The script stops before a pair of runs that might not fit the spending limit. If the connection or Gemini fails during a run, the pair is set aside, counted and repeated later; finished pairs are kept.

```sh
uv run --locked --env-file .env --extra gemini python scripts/compare_search_in_agent.py --approve-spend
```

The comparison has not been run yet.

## Proposed live comparison (needs approval)

1. Freeze the reviewed cases and SEC snapshots, with their manifest hashes.
2. Run both arms with the same model, keyword ranker, and review setting (off). Record the prompt and workflow versions from each export.
3. Grade:
   - completeness;
   - exact financial accuracy;
   - evidence faithfulness;
   - analytical depth;
   - tool and argument correctness (accepting any sequence that commits the required evidence);
   - useful follow-up;
   - appropriate stopping.
4. Report:
   - paired outcomes;
   - p50 and p95 latency;
   - tool invocations and model attempts;
   - input, output and thinking tokens;
   - estimated cost;
   - runs with unknown usage.

Proposed gate:
- more complete and supported answers than the fixed plan;
- a supported follow-up on at least three of the five recovery cases;
- zero wrong deterministic figures, zero cutoff violations and zero false-complete negatives in the reviewed sample.

## Reviewing paired exports

Use the existing `RunExport` records to review both arms against the same case rubric. Match findings to required question parts, verify their cited SEC passages or calculations, and inspect decision and action records to see whether a follow-up added useful evidence. Accept a justified partial result or abstention when the case calls for it. Apply the same coverage rubric to both arms even when their in-app status rules differ.

Keep deterministic checks for figures, scope, citations, and recovery as release gates. Use scripted runs to verify execution and failure handling. Assess actual research quality through reviewed, controlled live runs after approval. Keep the results, case versions, fixture hashes, attempt counts, and usage in the existing evaluation records.
