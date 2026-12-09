# ADR 0011 · Experimental evidence-sufficiency check

Status: experiment completed and accepted (December 9, 2026). The mechanism remains experimental and disabled by default (`evidence_policy="retrieval"`); no user-facing path enables it.

## Context

H1 (keyword + dense RRF) recovers more evidence than either retriever alone, but on the development benchmark it marks 5 of 15 unanswerable questions complete. [ADR 0010](0010-rrf-hybrid-retrieval.md)

### Where completion is decided today

- **Retrieval decides it.** `questions.py` marks a filing step complete whenever any passage is selected in every requested section. `investigation.py` combines steps into the report status. Nothing in this path asks whether the passages answer the question. The keyword ranker's overlap cutoff was acting as abstention; dense candidates always exist, so that implicit gate disappears in H1.
- **The offline benchmark stops there.** `evaluate_case` runs `investigate` without synthesis, so `report_status` is retrieval completeness.
- **The live workflow uses the same logic, then synthesis can only downgrade it.** `add_gemini_synthesis` keeps "complete" only if the outcome is `written`. An abstention (no claims), unanswered parts, invalid citations or a provider error make the report partial.
- **Without a key or with `--gemini` off, live reports keep retrieval completeness.**

### Why existing synthesis and review do not close the gap

- **Synthesis already asks for abstention** ("return an empty claims list if the excerpts do not answer"), but it reports no per-part judgement. A model that writes one verbatim-quoted, on-topic claim with an empty `unanswered` list produces `written`, and the report stays complete. Citation validation proves the quote exists, not that it answers the question. Whether Gemini abstains on the five negatives is unmeasured: the benchmark never calls it.
- **Yes/no questions are a specific risk.** Four of the five negatives ("Does Microsoft manufacture submarines?", "Does Caterpillar say…") invite an answer inferred from silence.
- **The ADK reviewer does assess sufficiency** (`missing_from_evidence`, `evidence_gap`) but cannot prevent these failures. It runs only on request after the fact, only when a Gemini draft exists, and records its outcome in a separate `ReportReview` without changing the report's status. It also adds two requests per review.

### The five negatives (H1, offline)

| Case | Question | Passages shown |
| --- | --- | ---: |
| microsoft-unanswered | Does Microsoft manufacture submarines? | 3 |
| apple-unsupported-satellite-feature | Which Apple personal computers support satellite messaging? | 3 |
| caterpillar-unsupported-fuel-cells | Does Caterpillar say its mining equipment runs on hydrogen fuel cells? | 3 |
| nvidia-unsupported-geforce-warranty | Which NVIDIA GeForce GPUs come with a ten-year parts warranty? | 4 |
| union-pacific-unsupported-locomotive-equipment | Which Union Pacific freight locomotives come equipped with a heated windshield? | 4 |

Each is an ask-only plan with one filing searched; all passages come through dense candidates.

## Decision

Extend the existing synthesis request rather than add a call. With `investigate(..., evidence_policy="assessed")`:

- **Same request, extended schema.** The summary request (prompt `filing-answer-v7-sufficiency-1`) also returns `requested_parts`: each part of the question as `supported` (with the evidence IDs of the claims that establish it) or `not_in_evidence`. The instructions say that on-topic text that does not state the detail does not support it, that a paraphrase does, and that silence does not answer a yes/no question.
- **The label is derived in code, not trusted from the model.** `classify_sufficiency` returns:
  - `sufficient`: every part is supported, and each supported part cites a verified claim.
  - `partial`: some parts are supported.
  - `insufficient`: no part is supported and there are no claims.
  - `unassessed`: the coverage is inconsistent (a supported part without a verified claim, claims with no supported part, evidence on an unsupported part), the reply failed, or no model ran.
- **Completion.** A report with filing passages is complete only when the label is `sufficient`; otherwise it becomes partial with a note. A nonempty retrieval result therefore never implies sufficiency, and offline runs are `unassessed`.
- **Nothing is removed.** Passages, rankings, citations and supported partial claims stay in the report. H1 rankings and provenance are untouched, and the check works on the selected passages after retrieval. There is no lexical-agreement requirement and no similarity threshold.
- **Opt-in.** The default policy `retrieval` leaves the prompt, schema, outcome and status exactly as before; new fields default to `None`. No CLI or web path enables it.
- **Separate questions.** Retrieval relevance is measured by the benchmark annotations. Evidence sufficiency is the new label. Answer correctness is neither: a "sufficient" answer can still be wrong, and it requires reading the claims.

### Scope limits

- Reports without filing passages (financial-data steps only) are unchanged. Union Pacific "free cash flow definition" was routed to the financial tool, so it stays complete under every arm.
- The label depends on one model judgement per report. It is not a calibrated probability.

## Verification so far (mocked, not semantic)

`tests/test_sufficiency.py` scripts the model's replies, so it shows the workflow's handling, not whether Gemini judges real evidence correctly. It covers:

- Label derivation, including the rejection of inconsistent coverage.
- An unsupported question with on-topic evidence.
- On-topic claims that support no part.
- Partial evidence that keeps the supported claim.
- A paraphrase with no shared words that completes.
- A malformed reply.
- The unchanged default request.
- Identical evidence, steps and citations under both policies on an offline fixture.
- That the live protocol refuses to start without approval.

The offline dry run below confirmed identical H1 evidence for all 16 protocol cases, with no model or embedding request.

## Live evaluation protocol (approved and run)

`scripts/evaluate_sufficiency.py --live --approved --max-requests 60 --out <record>` runs three arms on identical H1 retrieval with rules planning (the planner call is skipped):

- **R:** current offline completion, free and already recorded by the dry run.
- **C:** production synthesis (`filing-answer-v7`) with current completion.
- **S:** the proposed synthesis with `assessed` completion.

**Cases (16).** The 5 negatives; 8 positive controls with complete H1 evidence; 3 planning-miss cases.

- **Positive controls:**
  - 3 dense-only recoveries (paraphrase checks): Apple hardware, Costco, Home Depot Pro.
  - 2 lexical-only: P&G segments, P&G net earnings.
  - 3 multi-part or two-filing: Oracle multicloud, NVIDIA China export, Cisco Splunk.
- **Planning-miss cases:** Microsoft wording, Visa groups; Union Pacific is out of scope.

**Requests and cost.** 15 assessable cases × 2 arms × 2 repeats = 60 synthesis requests on `gemini-4-hydrogen`, with no retries on 503. The estimated input is about 67,000 tokens, roughly $0.10 at $1.50 per million input tokens. Output is capped at 98,304 tokens, a bound of $0.74 at $7.50 per million. The total is therefore under about $0.85, and typical output will be far below the cap. Token counts are a four-characters-per-token estimate.

**Acceptance criteria:**

1. S marks none of the 5 negatives complete and labels at least 4 insufficient.
2. S marks neither assessable planning-miss case complete.
3. S labels all 3 dense-only controls sufficient in both repeats.
4. S labels at least 7 of 8 positive controls sufficient, and completes at least as many positives as C minus one.
5. Evidence IDs and citations are identical across arms; every S claim passes citation validation.
6. Labels agree between repeats on at least 13 of 15 cases; disagreements are reported.
7. Claims for the negatives in C and S are read and judged by a person. The label does not establish correctness.

C's results also answer an open question: whether production synthesis already abstains on these negatives.

## Live result

Record: `evals/results/sufficiency-experiments/2026-12-09-sufficiency-live.json` (per-run status, outcome, claims with citations, requested parts, notes, token usage and latency). 60 of 60 approved requests, one attempt each; no embedding request.

| | R (offline) | C (production synthesis) | S (proposed) |
| --- | ---: | ---: | ---: |
| Negatives marked complete (of 5) | 5 | 0 | 0 |
| Negatives with any claim | n/a | 0 | 0 |
| Positive controls complete (of 8) | 8 | 7 | 7 |
| Planning-miss cases complete (of 2) | 2 | 0 | 0 |
| Runs with identical evidence and citations | n/a | 30/30 | 30/30 |
| Cases with identical results across repeats | n/a | 15/15 | 15/15 |
| Input / output tokens | 0 | 37,666 / 16,542 | 48,406 / 21,048 |
| Estimated cost | $0 | $0.18 | $0.23 |
| Median / max synthesis latency | n/a | 2.6 s / 7.1 s | 3.1 s / 9.4 s |

All seven acceptance criteria were met. S labelled every negative insufficient, all three dense-only paraphrase controls sufficient, Visa partial (fiscal 2025 groups supported, fiscal 2024 not in evidence) and Microsoft insufficient. Seven of eight positive controls were labelled sufficient.

### What the claims show

- **Production synthesis already abstains on the five negatives.** C returned no claims for any of them in either repeat, so the live workflow already reports them as partial. The "complete" negatives in ADR 0010 come from the completion path without synthesis: the offline benchmark, and live runs without a key or with Gemini off. S adds nothing over C on these five; its gain is that the no-model path can no longer report complete.
- **The P&G segments miss is an annotation finding, not a regression.** Both arms abstained. The only annotated passage reads "Information about our reportable segments can be found in the MD&A and Note 2". It is retrieval-relevant but names no segment, so abstaining is correct. This is the clearest example of retrieval relevance differing from evidence sufficiency; that case's benchmark expectation was wrong as a sufficiency control.
- **Omitted parts are named.** For Visa, both arms kept the supported fiscal 2025 claim and named the missing fiscal 2024 grouping. S repeated that gap in two notes because the reworded part did not match the unanswered text.
- **Partial versus insufficient.** For the Microsoft wording comparison, C kept one supported claim about the latest filing, while S abstained and labelled the comparison insufficient. Insufficient is defensible because one filing cannot show whether the wording changed, but S showed less supported detail.
- **Inspected claims were supported.** Every written claim passed citation validation, and on reading, each matched its quote. S occasionally added a further supported detail (the P&G tax-rate offset in one repeat) or dropped a minor one (NVIDIA partners' licences).
- **Cost of the extension.** About 29% more input tokens, 27% more output tokens and roughly 0.5 s more median latency per summary request.

### Interpretation

The live mechanism works as designed on these cases, but the measured benefit over production synthesis is narrow. It gives an explicit, inspectable per-part sufficiency label, and it closes the no-synthesis completion path. It did not reduce unsupported answers, because C produced none. Mocked tests plus 16 development cases do not establish semantic reliability.

## Conclusion

- Existing live Gemini synthesis correctly abstained on all five negative cases in both repeats; the "complete" negatives arise only where completion is decided without synthesis.
- The proposed mechanism did not demonstrate improved answer correctness: neither arm made an unsupported claim, and both completed the same seven positive controls.
- Its structured question-part assessment (each part supported, with evidence IDs, or not in evidence) may be useful for future adaptive investigations, for example to decide which missing part to search for next.
- The mechanism remains experimental and disabled by default.
- The P&G segment case demonstrates the distinction between relevant retrieval and sufficient evidence: the annotated passage is a cross-reference that names no segment, and both arms correctly abstained.

## Limitations

- Development cases only, including the five negatives that motivated the design; this is not a held-out result.
- 16 cases cannot establish reliability rates; the protocol tests for gross failures and regressions.
- The prompt has not been tuned on live replies; doing so on these cases would overfit them.
