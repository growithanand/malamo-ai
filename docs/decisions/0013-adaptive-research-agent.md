# ADR 0013 · Adaptive Gemini research agent (Milestone 1)

Status: accepted and complete (December 9, 2026), workflow `adaptive-research-v3`, prompt `adaptive-next-action-v3`. Corrected after two independent reviews and verified in a small approved live evaluation with Gemini 4 Hydrogen: [results](../evaluation-adaptive.md#results-december-9-2026).

## Context

Milestone 0 runs a fixed plan of one or two tools chosen up front, then summarizes. It cannot react to what a tool returns: an empty filing search or an unexpected figure never leads to a different next step. ADR 0012 makes Gemini responsible for investigation decisions, with Python owning validation, limits and state.

## Decision

The normal live investigation in the CLI and the Starlette workspace is now an adaptive run (`src/malamo/agent.py`). Each turn sends Gemini a bounded JSON context and receives one structured next action through the existing `google-genai` Interactions client (`request_json`, stateless, `store=False`):

| Reply | Python's response |
| --- | --- |
| `annual_financials` or `filing_search` with typed arguments | Validate the arguments against the run scope, deduplicate, check the budget, run the tool, commit the evidence, then ask again. |
| `recall_evidence` with IDs | Put the full text of those committed records back into the next context. No SEC work. |
| `finish` with findings, parts, unknowns and limitations | Validate every finding and build the report. |
| `abstain` with the unknowns | Finish with a qualified partial and the stated gaps. |

Gemini never names the issuer or the cutoff. Before the first model call, Python resolves the issuer, the eligible annual 10-Ks filed by the cutoff, and the fiscal-year labels those filings cover (`RunScope`). Tool arguments can only pick within that scope: two consecutive fiscal years (one year is paired with the year before it), a listed accession, a covered fiscal year, filing sections and metric names from fixed lists. Anything else is rejected with a structured error category before any SEC read. A reply that names a company, ticker, CIK or issuer is rejected as out of scope rather than silently ignored.

### Request scope: requirements, fiscal targets and issuer

When the run starts, `src/malamo/agent_requirements.py` splits the question into sub-questions and persists one or more requirements for each, with stable IDs (`R1`, `R2`…). Gemini sees the original question, the requirements and the fiscal targets in every turn. It can add parts of its own, but neither its first decomposition nor its final reply can drop or rename a requirement.

- **Requirement types:**
  - a metric over the fiscal targets (legacy metric patterns plus terms such as "cash generation" and "capex");
  - management's explanation or commentary, with the metrics its own sub-question names, or all of them if it names none, and whether a cause was asked for;
  - a definition;
  - any **other sub-question** ("who are its largest customers?", "what is its stock price?"), kept verbatim. Python does not try to understand it: Gemini decides which finding answers it by linking the finding to the requirement ID, and Python checks that the linked finding is grounded;
  - **another issuer** named in the question (added when the scope is resolved; see below);
  - a general requirement only when nothing at all is recognized, handled like a sub-question.
- **Fiscal targets:** years are read after calendar dates are removed, so a cutoff such as "as of November 1, 2025" or "filed by 2025-11-01" is never a target.
  - Punctuation after a year no longer hides it. "from fiscal 2024 to fiscal 2025, and …" keeps 2025.
  - "FY2025", "FY25" and "2024-25" are recognized.
  - A single year in a question about a change becomes the pair ending in that year.
- **One scope:** at scope resolution the targets, the targets no eligible 10-K covers, the issuer's aliases and the SEC issuer directory hash are stored in `RunScope`. Tool admission and final validation both read them from there.
  - A comparison window other than the targets is rejected before any SEC work.
  - A search without a period reads the target year's 10-K. A search of another eligible year is allowed as supporting context and named in the report.
  - Evidence from another period cannot satisfy a requirement for the targets.
  - An unavailable target becomes a gap on every metric requirement.
  - The cutoff (`as_of`) remains a separate limit on filings and periods.
- **Issuer:** the resolved issuer is the authority for SEC access and quantitative attribution.
  - The SEC ticker directory (`company_tickers.json`, a closed list) is read once per run and stored in the run store by its SHA-256.
  - A question that names another listed company gets an issuer requirement with a permanent gap: comparisons need a separate run per company. A question that names only another company asks the user to confirm which company is meant.
  - Supported in-scope findings are kept, so such a run is partial at best.
  - Aliases of the run's issuer (ticker, SEC title, the title without legal suffixes, the query) are never treated as another company.
- **Verified fiscal labels:** labels come from Company Facts (`fy` on the filing's own period) through `research()`. A verified label is used alone, so Walmart's year ending 2026-01-31 is fiscal 2026 and never fiscal 2025.

### Tools

- **annual_financials** reuses `research()` (SEC eligibility, fiscal alignment, Company Facts selection) and the existing `derived_metrics` code. It commits reported facts, application-computed free cash flow and year-over-year changes. Each calculation stores its formula and the IDs of its inputs.
- **filing_search** reuses `review_filing` and the keyword ranker on one verified 10-K. The 10-K is chosen by accession or by fiscal year: the DEI tag, or the Submissions period end when the tag is absent and only one filing matches. A repeat search must cite an open gap ID.

Evidence IDs are stable and namespaced: `fact:{accession}:{metric}:{period_end}`, `calc:...`, `doc:{accession}:{passage}`. Passage `P3` of two 10-Ks therefore yields two records. Each record carries the issuer CIK, accession, period, unit, source URL, source SHA-256 and a location. Records are stored in full, so a resumed run never refetches or reparses a source to reuse an observation.

### Financial claims and completion

`src/malamo/agent_claims.py` is the single finalization path. Findings are typed as reported facts, calculations, management explanations or interpretations. Each reported fact and calculation record becomes a typed `Claim` with:

- evidence ID and issuer CIK;
- metric;
- figure type: a level for one fiscal year, or a change between two;
- verified fiscal label, or comparison endpoints for a change;
- unit and signed value.

A finding is removed if:

- it cites an unknown ID or evidence outside the issuer or cutoff;
- its text names another company from the SEC directory as the subject ("Apple's net income…" on Microsoft evidence);
- it cites the wrong kind of evidence for its type, or a management explanation's quote is not in a cited passage;
- its text names a fiscal year absent from the cited evidence, or it uses figures outside the fiscal targets (when one year is requested, the year before it may be cited alongside it);
- **a figure in its prose does not bind to one cited claim** with all of the following:
  - the metric named nearest the figure (or carried from the previous clause);
  - the fiscal year written right after it or else nearest it (for a level; a year after "from" is the base of a change and does not date the figure) or its comparison endpoints (for a change);
  - the figure type its wording implies ("by $X" or "change" is a change; "was $X" or "to $X" is a level);
  - its explicit sign and the direction word next to it;
  - its magnitude within display rounding and its unit.

  Calculation inputs satisfy the binding only when the text gives their fiscal year. "From A to B" must run from the earlier value to the later one. Citation order and an unrelated matching number in another cited record cannot satisfy the binding. Figures may also come from the text of a cited filing passage, with no more digits than it prints, unless they are written as the start or end value of a cited metric.
- a direction word contradicts the cited trend of the metric it is attached to, from a cited change or two cited levels. "Cash conversion" is checked as operating cash flow divided by net income, computed from the cited records, and is rejected if they do not establish a direction. Negation counts on the next word or the one after. A cause that the text rules out ("not due to weaker earnings", "rather than a decline in earnings") is not read as a direction. This applies to interpretations too. In management explanations, net income, operating cash flow and free cash flow are also checked against the SEC figures of the run.
- an arithmetic finding attributes a cause, or a non-management finding draws an unqualified conclusion about financial position.

**Rendering from records.** The published text of an accepted fact or calculation is rendered by Python from the cited records, for example "Free cash flow decreased by $2.460 billion from fiscal 2024 to fiscal 2025." Gemini's validated wording is kept as `stated`, and `verified` lists each record's exact value and ID. Interpretations and management explanations keep Gemini's text, which has passed the same binding.

**Coverage is derived only from accepted findings and explicit gaps.** A valid citation proves provenance; answering a requirement also needs the right kind of claim, scope and evidence:

- **Metric requirement:** a fact or calculation whose claims have that metric and exactly cover the fiscal targets. Prior-year context does not count.
- **Explanation or definition:** a management explanation from a target-year filing whose quote or passage mentions the metric. With no metric, Gemini must link it. If a cause was asked for, the quote must state one.
- **Other sub-question:** a finding Gemini links to it, which must be grounded: a verified quote from a target-year filing, or a validated fact or calculation. An unlinked part stays unknown.
- **Other issuers:** never answered in a single-issuer run.
- **Partial support:** an interpretation alone makes a requirement partial.
- **Gemini's statuses:** a part marked answered without support stays unknown, with a note. Gemini's own parts are listed after the requirements.

A report is complete only if every requirement and part is answered, nothing was removed, and no unknowns remain. Execution status (finished or interrupted) and coverage status (complete, partial or failed) are recorded separately, as is the reason the run stopped.

### Finalization

When one generation attempt remains, collection stops and the request uses a terminal-only schema (`FinalAction`: finish or abstain). Python enforces the same rule locally. A recall, a tool request or a malformed reply on the reserved attempt still counts as a physical attempt. It is recorded as rejected, never accepted, and ends the run with `invalid_final`. Committed evidence is preserved and no further call is made.

### Durability

`RunStore` (`src/malamo/agent_store.py`) is one SQLite file holding many runs.
- **Tables:** run state, ordered events, evidence, tool actions, generation attempts, the SEC dispatch ledger, and stored SEC issuer directories.
- **Transactions and leases:** every state change is a short `BEGIN IMMEDIATE` transaction, and network I/O stays outside write transactions. A lease lets one process advance a run. A concurrent resume, including one from a separate process, gets `RunBusy`, and a late write from a process that lost its lease fails with `LeaseLost`.
- **Ordering:** evidence is committed before the next model decision. Finalization is a separate phase, and a finished run reopens with zero tool or model calls.
- **Hosting:** the store has no HTTP dependency and can move to a durable volume behind a hosted worker.

**Dispatch and accounting.** Gemini and SEC work go through one admission rule at the point of sending:
- **Reserve first:** each Gemini attempt (attempts table) and each physical SEC request (dispatch ledger, retries included) is reserved and committed first.
- **Then admit:** immediately before transmission, after the reservation, progress callbacks, hooks and any backoff, the request is checked against the original persisted deadline. The timeout is recomputed from the time actually left.
- **Refused attempts:** these are recorded as `suppressed`. They are known not sent and are not charged.
- **Settling:** a physical SEC request is settled `observed` with its HTTP status or transport error when the response arrives.
- **Recovery:** on resume, any reservation without an outcome becomes `unknown` (Gemini) or `uncertain` (SEC). Both stay charged, and none is reissued silently.
- **Separate counts:** logical reads (`sec_read`, one budget slot each), physical requests (`sec_request`) and Gemini attempts stay distinct. Exports read the same durable records.

**Reuse.** Equivalent arguments (normalized tool, years, metrics, filing, sections, query words) identify the same work. A committed result is reused only when its outcome and evidence satisfy the new request:
- **Never reused:** a failed call (for example an SEC outage) or a result missing a requested metric never suppresses a later eligible request.
- **Searches:** a valid empty search result is reused for an equivalent search.
- **Supersets:** a financial superset is reused only if its committed evidence holds every requested metric for the requested years.
- **Retries:** a retry of insufficient equivalent work is stored under a distinct key. It is still bounded by the same budgets.

**Exports.** Exports and in-progress report views read everything inside one read transaction (`RunStore.snapshot`), and the view is chosen from the snapshot's phase.
- **Version:** the export version stays `malamo-research-trace/1`.
- **Additive fields:** `phase`, `snapshot_seq`, `requested_years`, `usage.sec_requests`, `usage.sec_requests_uncertain`, `usage.generation_attempts_suppressed`, finding `requirement_ids`, `verified` and `stated`, and part `requirement_id`, `origin` and `detail`.

### Budgets

| Limit | Default | Semantics |
| --- | --- | --- |
| Generation attempts | 4 | Reserved and committed before each provider call, then admitted at dispatch. Transient retries count. An attempt refused at admission is `suppressed` and not charged. A reservation whose outcome was never recorded is marked unknown and still counts. One attempt is always kept for finalization: collection stops when one remains. |
| Tool invocations | 5 | Started, committed, abandoned and discarded tools count. Rejected and duplicate requests do not run and do not count, but each is a no-progress step. Two consecutive no-progress steps stop collection. |
| Time | 60 s | The deadline (wall-clock start plus the limit) is persisted when the run starts and never refreshed. Time between a crash and a resume counts. It is checked on resume, before scope resolution, and at the dispatch of every model call and every physical SEC request and retry, after any reservation, progress callback or backoff. Provider and SEC timeouts and retry waits are clamped to the time actually left, and a retry that would pass the deadline is not started. A reply or tool result that arrives late is discarded (known usage is kept). After the deadline, the run stops with `deadline` and the evidence already committed. Active execution time is still recorded as latency. |
| SEC document reads | 16 | Logical document reads, each reserved in its own committed transaction before any request. A crash or uncertain outcome leaves the read charged, so repeated crashes cannot restart the allowance. A document already read in the process is served from memory and takes no slot. Physical requests, including `LiveSecSource`'s up to three attempts per read, are reserved individually in the dispatch ledger and reported as `sec_requests`, with unsettled ones as `sec_requests_uncertain`. The issuer directory adds one read when the run was started with a CIK. |
| Context | 24,000 chars | Serialized context is compacted before dispatch: every evidence ID stays listed, and older passage text is truncated. The run stops with `context_limit` if the minimal context is still too large. |
| Output | 1,024 / 2,048 tokens | Separate caps for decisions and finalization. |

Estimated input tokens, reported input, output and thinking tokens, and estimated cost are tracked separately. Unknown usage is flagged.

### Entry points and compatibility

- CLI: `malamo investigate ... --live` runs the adaptive workflow and prints its run ID. `malamo resume --run ID` continues it, and `malamo export-run ID` exports the trace. `--orchestration plan` keeps the Milestone 0 workflow, and `--checkpoint` belongs to that workflow. Offline `investigate` still uses the rules planner.
- Web: live investigations stream activity built only from committed events. `POST /api/runs/{id}/resume` continues an interrupted run, including one stopped before finalization, and `GET /api/runs/{id}` returns the export. Automatic ADK review is skipped for adaptive reports.
- The adaptive result is an `Investigation` with `planner="agent"` and an `agent` field. Saved reports, history, JSON downloads, pre-Milestone-1 reports and Milestone 0 checkpoints keep working.

## Orchestration options

The roadmap asks for all three orchestration options to be compared on the same recorded cases before the runner grows. Only the structured path was built. No repository or SDK limitation came up that required native function calling or ADK:

- Structured JSON replies validated with Pydantic covered tool requests, final answers and abstentions.
- The stateless client let every turn be rebuilt from the store after a crash.
- Retries and budgets were simpler to enforce at the `request_json` boundary than inside a framework.

| Recorded case | Structured next action (built) | Native function calling (not built) | ADK runner (not built) |
| --- | --- | --- | --- |
| Useful follow-up after an empty search | Context lists the gap; the follow-up must cite it. | Same tools, but the stateless replay must resend prior call and result turns, so context grows per turn. | Session events hold history; the gap rule would live in a tool callback. |
| Invalid tool argument | Rejected before dispatch; fed back as a recent outcome. | Rejection returned as a function result; same validation code. | Rejection inside the tool wrapper; `max_llm_calls` limits model calls but not tool or SEC work. |
| Duplicate action | Recorded result reused, no SEC work. | Same, keyed on normalized arguments. | Same, in the tool wrapper. |
| Crash at finalization | Reserved attempt marked unknown; resume rebuilds the request from the store. | Needs persisted call IDs and any provider signatures to continue. | Needs the session event and MALAMO evidence to stay consistent across the crash. |

Recommendation: keep the structured path. Run the same four recorded cases through the other two options only if a live run shows weak tool selection that native declarations might fix. **This roadmap acceptance item remains unverified.**

## Limitations

- **Small live sample.** The live evaluation covered five cases on frozen SEC snapshots (11 runs). Published figures were all correct, and Gemini's tool choices and abstentions were sensible. **A live second search that recovers missing evidence has not been demonstrated.** In the one run that attempted it, the old repeat-tool rule blocked the search. That rule now opens a gap from the request's purpose, but this is verified offline only.
- **Simplified provider schema.** Gemini receives the action schema without length limits, count limits or nullable unions, because it cannot serve them. Pydantic applies them locally, so an over-long reply is rejected rather than truncated.
- **Missing query.** A `filing_search` without a query uses the request's purpose as the query.
- **Relevance of non-financial parts is Gemini's judgment.** Sub-questions are split on question boundaries ("?", ";", ", and", "and how/what/who…") so none can be dropped. Python checks only that the finding Gemini links to a part is grounded, so a grounded but off-topic link would count as an answer. Reviewing that is part of the live evaluation.
- **Issuer names come from the SEC directory.** A capitalized common word that is also a listed company's name (for example "Target") is treated as another company. The run then stays partial, or a finding naming it is removed. A company absent from the directory is not recognized. If the directory cannot be read, the cross-company check is skipped and only reply fields naming an issuer are rejected.
- **Leases after a hard crash.** A process that dies holds its lease for up to 120 seconds, which is longer than the default 60-second deadline. A resume is refused until the lease expires. It then finds the deadline passed and returns the committed evidence with `deadline`, making no call. An exception inside the process releases the lease at once.
- **Deadlines use the wall clock.** A clock change on the host shifts the remaining time.
- **Claim binding is lexical.** A figure binds to the nearest metric and year mention in its clause, and figure type is inferred from the words before it. Unusual phrasing is rejected rather than accepted. A figure with no metric mentioned in or before its clause binds to any cited metric. Numbers under 1,000 without a unit are ignored as counts, and a figure is accepted within half a unit of its displayed precision.
- **Unchanged workflows.** Filing questions, Explore and the plan workflow keep their existing behaviour.
