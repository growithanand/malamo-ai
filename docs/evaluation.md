# Financial brief evaluation

## Reviewed cases

The initial dataset contains a case each for Microsoft and Apple as of November 1, 2025. It records the exact fiscal dates, values from the consolidated income and cash-flow statements, and the source accession. Amounts in `usd_millions` use the filings' presentation scale. Expected free cash flow uses the reported operating cash flow and cash capital expenditure. [Versioned cases](../evals/cases/annual-financials.json) · [Microsoft 2025 10-K](https://www.sec.gov/Archives/edgar/data/789019/000095017025100235/msft-20250630.htm) · [Apple 2025 10-K](https://www.sec.gov/Archives/edgar/data/320193/000032019325000079/aapl-20250927.htm)

| Check | Measurement |
| --- | --- |
| Reported values | Match USD value, both fiscal dates, and issuer across 30 expected fact slots. A missing value fails an expected slot. |
| Derived values | Compare six free cash flow values, six operating margins, and four year-over-year growth values to independent calculations from the reviewed inputs. |
| Provenance | Check that evidence identifies the reviewed accession and filing URL, and that each calculated metric references its inputs. |
| Resilience | Check expected results for an unknown ticker, missing USD data, a same-date conflict, a later amendment, zero revenue, a tampered fixture, and mocked SEC failures. |

Run `uv run --locked --offline pytest` from the repository root. The two benchmark issuers establish a regression baseline. Broader issuer coverage calls for cases with different industries, fiscal calendars, and statement conventions.

## Fixture provenance

The fixture manifest links each excerpt to its SEC API URL and capture timestamp. It records a SHA-256 checksum of each checked-in JSON file. Submissions and Company Facts also record the hash of the original retrieved response.

The Submissions excerpts retain issuer identity and annual filing metadata for report ends from 2022 onward that were filed by the cutoff. Company Facts excerpts retain relevant USD observations for those accessions and report ends. The ticker fixture covers Apple, Caterpillar, Costco, and Microsoft. [Fixture manifest](../tests/fixtures/sec/manifest.json) · [SEC ticker index](https://www.sec.gov/files/company_tickers.json)

The Costco and Caterpillar excerpts retain their filing anchors and heading punctuation. Those captures exposed item headings with an adjacent em dash, trailing periods, and a long denomination note. The parser handles those formats, and case checks retain the original SEC accession and section link. [Costco 2024 10-K](https://www.sec.gov/Archives/edgar/data/909832/000090983224000049/cost-20240901.htm) · [Caterpillar 2024 10-K](https://www.sec.gov/Archives/edgar/data/18230/000001823025000008/cat-20241231.htm)

Live responses can change as new filings arrive or upstream data is corrected. Frozen fixtures and the dependency lockfile allow offline replay.

## Walmart revenue reconciliation

A separate Walmart snapshot preserves the annual Company Facts observations and the labeled net sales and total revenue rows from the FY2025 and FY2026 filings. The fixture manifest retains the SEC URLs, capture timestamps, and checksums for both the original documents and the checked-in excerpts. [Walmart fixture manifest](../tests/fixtures/sec-walmart/manifest.json) · [FY2025 10-K](https://www.sec.gov/Archives/edgar/data/104169/000010416925000021/wmt-20250131.htm) · [FY2026 10-K](https://www.sec.gov/Archives/edgar/data/104169/000010416926000055/wmt-20260131.htm)

The regression checks the amounts, differences, eligible filing accession, and source links on both sides of the March 13, 2026 filing date. MALAMO separates differently valued Company Facts only when it can match each fact to a distinct labeled filing row with the same issuer, fiscal period, USD unit, and value. Unverified conflicts still leave the figure unavailable.

## Filing questions

The v0.2 cases cover a Business question, a Risk Factors question, a Management's Discussion and Analysis question, and an out-of-scope question. For an answerable case, the first excerpt must match the reviewed section, anchor, and phrase. For the out-of-scope case, the result must be partial with zero excerpts. These tests establish a retrieval regression baseline for two issuers. [Versioned filing question cases](../evals/cases/filing-questions.json)

The HTML fixtures contain small verbatim excerpts verified against the 2024 and 2025 filings for both companies. They preserve the source section IDs and record checksums for the full response and the checked-in excerpt. Other filing years are available through live mode if the SEC returns them.

The Gemini tests use the official SDK with an in-memory HTTP transport. They exercise the request budget, storage setting, cited answer parsing, fallback on unknown IDs or inaccurate quotes and figures, and fallback after a quota error. Run `uv sync --locked --extra gemini` followed by `uv run --locked --offline --extra gemini pytest` to include these tests.

## Filing comparisons

The comparison baseline uses reviewed 2024 and 2025 excerpts. It targets repeated supply-risk wording for Apple and two differently worded operating cash-flow disclosures for Microsoft. Each fixture case checks the selected annual periods and the two evidence links, and verifies the quoted text in each passage. Additional tests cover missing filings, weak matches, and offline execution. [Versioned comparison cases](../evals/cases/filing-comparisons.json)

## Research planning smoke test

Run the research-planner evaluation against the frozen SEC snapshot.

```sh
uv run --locked --offline malamo evaluate
uv run --locked --offline malamo evaluate --format json
```

The five reviewed smoke cases cover business, risk comparison, cash-flow figures, missing evidence, and a question that needs both figures and commentary. A strict pass requires the expected tools in order, the expected coverage, and every evidence check. The default `evaluate` command uses these cases for regression checks. [Versioned smoke cases](../evals/cases/investigations.json)

## Expanded research benchmark

Run the reviewed benchmark with a fixed workflow and the local rules on the same frozen SEC documents.

```sh
uv run --locked --offline malamo evaluate --cases evals/cases/research-benchmark.json --fixed-baseline
```

The fixed workflow runs a financial brief and a filing question for every eligible case. The local rules choose up to two tools. **Outcomes passed** measures coverage and cited evidence. **Cases passed** also requires the reference tool sequence and the requested planner. The fixed workflow contributes to the comparison table, and adaptive planner results determine the exit status. A known miss in the expanded suite therefore produces exit code `1`.

Cases specify a company, a question, a category, and expected evidence. Some specify an earlier filing cutoff. The grader checks the filing accession, section anchor, and reviewed phrase for excerpts. Numeric checks match exact values and require the source issuer, filing cutoff, fiscal dates, units, and all cited inputs for a derived figure. The report includes median and 95th-percentile wall time, tools run, manifest and dataset hashes, and case-level coverage and evidence results. [Versioned benchmark cases](../evals/cases/research-benchmark.json)

The benchmark covers 26 reviewed cases on the four-issuer snapshot.

| Workflow | Outcomes passed | Strict passes | Evidence checks | Tools run |
| --- | ---: | ---: | ---: | ---: |
| Fixed | 14/26 | 3/26 | 30/35 | 50 |
| Local rules | 26/26 | 26/26 | 35/35 | 28 |

The local rules passed 23 outcomes on the first run. Requiring more term overlap for focused questions raised that to 24 by correctly returning partial coverage for Apple's satellite-messaging question. The planner now routes Apple's regional sales question to a filing excerpt and uses a single comparison step for Microsoft's cash-flow wording. Passage retrieval uses the requested management discussion section and recognizes how Costco describes the sources of its cash. The full development suite runs as a regression test.

## Research holdout

Six questions across the four issuers were set aside before revising the planner and retrieval rules. They cover reported figures, filing excerpts, a historical cutoff, disclosure wording, missing evidence, and a question that needs figures and an explanation. The holdout shares the frozen SEC documents with the development benchmark. [Holdout questions and expected evidence](../evals/cases/research-holdout.json)

```sh
uv run --locked --offline malamo evaluate --cases evals/cases/research-holdout.json
uv sync --locked --extra gemini
uv run --locked --env-file .env --extra gemini malamo evaluate --cases evals/cases/research-holdout.json --gemini --format json
```

On December 1, 2026, both planners ran the same six questions with the same SEC cutoff. Gemini 4 Hydrogen supplied a plan on all six requests using prompt version `research-plan-v2`. Both planners used the same local tools for evidence retrieval and calculations.

| Planner | Outcomes / strict passes | Correct tool sequences | Evidence checks | Tools run | Median wall time | P95 wall time |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Local rules | 4/6 each | 6/6 | 5/7 | 7 | 1.571 ms | 57.980 ms |
| Gemini 4 Hydrogen | 4/6 each | 6/6 | 5/7 | 7 | 3,038.991 ms | 7,667.977 ms |

Both planners missed Apple's hardware categories and Costco's description of warehouses and e-commerce in its earlier filing. The reviewed excerpts were in the snapshot. The shared retriever rejected them because they matched too few query terms. The two misses produce exit code `1`. The table records a single run on a small question set, with the slowest case reported as P95.

Gemini reported 3,000 input tokens, 388 response tokens, and 829 thinking tokens across six requests. At Google's standard paid rates of $1.50 per million input tokens and $7.50 per million response and thinking tokens, the estimated total was **$0.0136**. The local run made zero Gemini requests. [Gemini 4 Hydrogen pricing](https://aistudio.google.com/docs/pricing#gemini-4-hydrogen)

## Full filing holdout

This benchmark uses 12 questions across NVIDIA, The Home Depot, and Union Pacific, three issuers outside the earlier fixtures. It uses five complete primary 10-K documents and retains annual USD facts from the filings available by November 1, 2025. The expected excerpts were reviewed against the documents and the numeric cases pin the expected figures, fiscal periods, and source accessions. Three questions test whether MALAMO reports missing evidence for product or service details the filings do not establish. [Reviewed cases](../evals/cases/full-filing-holdout.json) · [Frozen source manifest](../evals/fixtures/full-filings/manifest.json)

The repository includes the five complete 10-Ks as gzip files. MALAMO decompresses them and checks the original bytes against the SHA-256 in the manifest. Run this command to reproduce the scores for local rules and saved Gemini plans. The saved report contains the original tool choices and search questions. The replay verifies that the cases and snapshot match the original run and makes zero model requests. [Original Gemini report](../evals/results/full-filing-gemini.json)

```sh
uv run --locked --offline malamo evaluate --cases evals/cases/full-filing-holdout.json --fixture-dir evals/fixtures/full-filings --fixed-baseline --saved-plans evals/results/full-filing-gemini.json
```

The initial run used the research and retrieval code from `4175a40` with no Gemini calls. Both planners used the same filings and facts.

| Workflow | Outcomes passed | Strict passes | Correct tool sequences | Evidence checks | Tools run |
| --- | ---: | ---: | ---: | ---: | ---: |
| Fixed | 6/12 | 0/12 | 1/12 | 10/14 | 24 |
| Local rules | 7/12 | 7/12 | 11/12 | 10/14 | 13 |

The local rules passed all three numeric evidence checks and left all three unsupported questions partial with zero excerpts. They found four of eight reviewed narrative passages. Five cases missed the strict target.

- NVIDIA's export licensing comparison missed the later filing's disclosure about Blackwell systems.
- NVIDIA's revenue change matched the reviewed figures and accession. The investigation inherited the financial brief's partial status because the brief did not have a supported capital expenditure fact.
- Home Depot's cash-flow change matched its reviewed figures. The selected excerpts missed management's explanation about working capital.
- Home Depot's historical question used the correct filing and missed the paragraph describing its professional customers.
- Union Pacific's question about its own definition of free cash flow received a standard financial calculation. The company's definition is in its filing and deducts net cash used in investing activities and dividends paid. [Union Pacific 2024 10-K](https://www.sec.gov/Archives/edgar/data/100885/000010088525000042/unp-20241231.htm)

The current misses make the evaluation exit with code `1`. Add `--format json` for the scores, case details, and hashes.

### Gemini planning on the same filings

Gemini 4 Hydrogen ran once per question with prompt version `research-plan-v2`. The two planners used the same frozen questions, filings, and scoring rules. Each Gemini request supplied the company and question for planning. Both workflows retrieved the evidence and calculated financial changes in Python.

```sh
uv run --locked --env-file .env --extra gemini malamo evaluate --cases evals/cases/full-filing-holdout.json --fixture-dir evals/fixtures/full-filings --gemini --format json
```

| Planner | Outcomes / strict passes | Correct tool sequences | Evidence checks | Unsupported questions left partial | Median wall time | P95 wall time |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Local rules | 7/12 each | 11/12 | 10/14 | 3/3 | 375 ms | 716 ms |
| Gemini 4 Hydrogen | 8/12 each | 12/12 | 11/14 | 2/3 | 2.76 s | 4.75 s |

Gemini routed Union Pacific's question about its own free cash flow definition to the filing and found the definition. Adding “professional customers” to the historical Home Depot search retrieved the paragraph the local plan missed. The model also rewrote the Home Depot question about free water-heater installation. That search retrieved a general paragraph about installation services and the report marked coverage complete, although the passage lacked evidence about free installation. Both planners missed Home Depot's cash-flow explanation.

Gemini completed all 12 planner calls without fallback. It reported 6,005 input tokens, 751 response tokens, and 1,874 thinking tokens. The estimated cost was **$0.0287** at standard paid rates. The JSON report records each search question in `tool_focuses`, which lets us replay the selected tools without another model call. This run measures planning and retrieved evidence. A separate evaluation can grade the claims in a synthesized answer. [Gemini 4 Hydrogen pricing](https://aistudio.google.com/docs/pricing#gemini-4-hydrogen)

### Price evidence regression

The Home Depot failure became a regression case for how MALAMO marks coverage. For direct price questions, the filing must contain an explicit price or no-charge statement tied to the requested product or service. The check uses the user's original question even if the planner rewrites the search. Tests cover a valid price, free installation, free estimates, and pricing for a different product. A financial brief alone leaves a price question partial.

Replaying the saved plans on the same filings moved the Home Depot installation question from complete with an unrelated excerpt to **Partial** with zero excerpts. The saved Gemini plans passed **9/12** after the fix, up from **8/12** in the original run. All three unsupported questions returned partial. The local plans still passed **7/12**. These are regression results from the saved plans, with zero additional model calls.

### Cited answers to financial change questions

The Home Depot cash-flow investigation now puts the calculated **$1.362 billion decline** alongside management's explanation that working capital drove the change. The answer retains both fiscal periods, links the figures to the filing, and quotes the relevant sentence from management's discussion. The investigation can show complete coverage of the question when the requested figures and explanation are available and the broader financial brief still lacks an unrelated metric. [Home Depot fiscal 2024 10-K](https://www.sec.gov/Archives/edgar/data/354950/000035495025000085/hd-20250202.htm#i67080f5ae94d4415b551275add3209ce_52)

```sh
uv run --locked --offline malamo investigate HD "How did operating cash flow change, and what did management say drove the change?" --fixture-dir evals/fixtures/full-filings
```

Tests check that the quoted sentence comes from the same retrieved passage as its citation. They also check that opposite-direction changes, forecasts, quarterly commentary, and an explanation for another metric leave the annual explanation unresolved. On the same frozen questions, replaying the local plans moved from **7/12 to 8/12** and replaying the saved Gemini plans moved from **9/12 to 10/12**, both with zero model calls. The answer uses the filing's own words. This establishes a baseline for grading future model-written answers.

### Gemini answer writing on fixed excerpts

The six-case synthesis comparison freezes the question and excerpts before the model call. It exercises four answerable questions, one question paired with a deliberately related excerpt that lacks the requested price, and one question with no qualifying excerpt. Both runs record the same passage hashes. In the Home Depot cash-flow case, the numbers and the change come from the same Python calculation in both runs. Gemini receives the question about management's explanation and the retrieved excerpts. [Synthesis cases and expected answers](../evals/cases/filing-synthesis.json)

```sh
uv run --locked --offline python scripts/evaluate_filing_synthesis.py > reports/filing-synthesis-baseline.json
uv run --locked --env-file .env --extra gemini python scripts/evaluate_filing_synthesis.py --gemini > reports/filing-synthesis-gemini.json
```

In the Gemini 4 Hydrogen run with `filing-answer-v1`, a supported answer passed review if it addressed the requested detail and each claim followed from its cited quote. Missing evidence passed when the model abstained or the application skipped the call for an empty evidence set. The schema and quote checks ran in code. The comparison below also included manual review of all four accepted claims.

| Case | Result |
| --- | --- |
| Union Pacific's free cash flow definition | An accurate one-sentence answer with both deductions. |
| NVIDIA's wafer foundries | A concise answer that names TSMC and Samsung. |
| Home Depot's professional customers | A supported answer from the filing available at the historical cutoff. |
| Home Depot's working-capital explanation | The response failed schema validation. The calculated decline and quoted explanation remained available. |
| Home Depot's installation price with a related excerpt | Gemini abstained. The excerpt described services without establishing the price. |
| Home Depot's installation price with no excerpts | MALAMO skipped the model call. |

Gemini wrote usable summaries in **3/4 answerable cases**. In each successful case, the answer was shorter than the excerpts it summarized. Both missing-evidence cases avoided an unsupported answer. The five requests reported 3,458 input tokens, 710 response tokens, and 1,510 thinking tokens. Median model time was **3.48 seconds** and estimated total cost was **$0.0218** at standard paid rates. The report now records schema rejection, citation rejection, abstention, and skipped calls separately. [Gemini 4 Hydrogen pricing](https://aistudio.google.com/docs/pricing#gemini-4-hydrogen)

Checkpoint tests interrupt the Microsoft investigation during filing commentary, reopen the file, and verify that the financial result and plan are reused. They also cover completed reports, a changed source response after resumption, and concurrent attempts to write the same checkpoint.

## End-to-end investigation review

The ten questions cover financial figures, management commentary, comparisons, a mixed question, and requests the filings cannot answer. The questions differ from the planning and answer-writing cases above. The three issuers and the filing snapshot are shared. The expected answers and source filings are recorded before running the model. [Questions and review criteria](../evals/cases/investigation-release.json)

The runner calls Gemini for planning and, when there are supporting passages, for the summary. It uses the same investigation and report history code as the workspace. Each report is saved to SQLite and reopened for review. The elapsed time includes planning, local evidence retrieval, summarizing, saving, and reopening. The SEC documents are frozen, so it excludes live SEC download time.

A case passes when the saved report answers all requested parts with citations that support the final text or figures. For figures, check values, fiscal years, and the linked filing facts. For commentary and comparisons, check the concise answer against the passages. Raw excerpts can explain a miss and do not count as a completed answer on their own. Questions with missing evidence pass when the report marks the gap and gives no unsupported answer. Any unsupported claim fails the case. The review checks meaning as well as whether the quote is present.

Run once with a new output directory. This uses at most two Gemini API requests per question. The directory contains the SQLite history, each reopened report, and the measurements in `run.json`.

```sh
uv run --locked --env-file .env --extra gemini python scripts/evaluate_investigations.py --output reports/investigation-release
```

On December 3, 2026, Gemini 4 Hydrogen passed **6 of 10** questions. All ten saved reports reopened with their original results. Gemini made ten planning requests and five summary requests. Reported token usage gave an estimated total cost of **$0.051927** at standard paid rates. Median elapsed time was **3.82 seconds**, with a range of **1.65 to 7.54 seconds**. This was one run on three issuers. [Per-question measurements and review](../evals/results/investigation-release-gemini.json)

| Question type | Passed | What the review found |
| --- | ---: | --- |
| Financial figures | 2/2 | NVIDIA operating income and Home Depot net earnings matched both fiscal-year values and the reported facts. Both reports were marked partial at the financial-brief level. |
| Filing commentary | 2/3 | NVIDIA named all four markets and Union Pacific gave the correct fuel surcharge lag. Home Depot’s financing answer omitted cash on hand. |
| Filing comparisons | 0/2 | Home Depot’s search returned both store counts from management discussion and missed the requested Business sections. Gemini returned no summary. NVIDIA’s planning check fell back to overall revenue and missed the customer concentration disclosures. |
| Figures and explanation | 0/1 | Home Depot’s exact net sales increase matched. The explanation included SRS and the extra fiscal week and left out the offset from lower comparable sales. |
| Missing evidence | 2/2 | The Union Pacific shipping price and NVIDIA B200 lead time both stayed partial, with no fabricated amount or delivery date. |

The six Gemini claims that appeared in the reports were supported by their cited excerpts. Four questions still missed the review criteria because the reports omitted part of the answer or failed to produce it. The Home Depot financing case shows why a report’s **Complete** label alone cannot serve as the evaluation score.

### Rerun after the coverage fixes

The next run on the same questions and documents passed **9 of 10**. It made **16 requests**, cost an estimated **$0.074139**, and took a median **4.52 seconds** per question. All ten reports reopened. The first run exposed the failures and guided the changes, so this rerun measures regression coverage on known cases. [Reopened answers and measurements](../evals/results/investigation-coverage-regression.json)

- The Home Depot financing answer cited commercial paper, long-term debt, and cash on hand. The net sales answer retained the exact calculation and cited the acquisition, the extra week, and the offset from lower comparable sales.
- The Home Depot comparison used the Business sections from the two requested fiscal years. It cited 2,335 stores for fiscal 2023 and 2,347 for fiscal 2024, with the countries named in each filing.
- The NVIDIA comparison reached the intended Risk Factors sections. Gemini used all 1,536 tokens allowed for its answer and reasoning, so the report remained partial and displayed the excerpts. After setting a 2,304-token limit for two-filing summaries, a separate retest cited the 13% share for fiscal 2024 and the 12%, 11%, and 11% shares for fiscal 2025. The retest used two requests at an estimated **$0.015477**.

Reproduce the targeted retest with the same runner and the original question.

```sh
uv run --locked --env-file .env --extra gemini python scripts/evaluate_investigations.py --case nvidia-direct-customer-concentration --output reports/investigation-comparison-retest
```

## First run on four new issuers

This benchmark uses twelve new questions about Amazon, Coca-Cola, Meta, and UPS. None of those issuers appeared in the previous evaluation datasets. The answer key was written from the SEC filings before any model calls and stays outside the prompts. The snapshot uses annual filings available through November 1, 2025. It holds the original 10-K bytes and the relevant annual USD facts, with checksums and source timestamps. During snapshot preparation, Oracle was rejected by the current SEC incorporation filter. It was excluded before the question set was written. [Questions and answer key](../evals/cases/investigation-unseen.json) · [SEC source manifest](../evals/fixtures/unseen-filings/manifest.json)

The review uses the same criteria as the previous end-to-end evaluation. A case passes when the saved report answers all requested parts with supporting citations. Comparison questions require the requested disclosures from both filings. A missing-evidence case must be partial and leave the unsupported amount unanswered. For this release check, the target is at least ten passes, all three missing-evidence cases handled correctly, and zero unsupported claims in the published summaries. These cases are scored on the first attempt.

Use a new output directory to reproduce the experiment. The runner uses live Gemini against frozen filings and caps the batch at 24 model requests. Saved reports are reopened during the run, so latency includes storage as well as local retrieval and model calls.

```sh
uv run --locked --env-file .env --extra gemini python scripts/evaluate_investigations.py --cases evals/cases/investigation-unseen.json --fixture-dir evals/fixtures/unseen-filings --output reports/investigation-unseen
```

On December 5, 2026, Gemini 4 Hydrogen passed **8 of 12**. All twelve saved reports reopened with their original results. All three missing-evidence cases stayed partial with no price stated. The five published Gemini claims were supported by their citations. The run used **17 requests**, cost an estimated **$0.0633765**, and took a median **4.14 seconds** per question. Times ranged from **1.93 to 9.14 seconds**. The first run fell short of the ten-pass target. [Per-question measurements and review](../evals/results/investigation-unseen-gemini.json)

| Question type | Passed | What the first run showed |
| --- | ---: | --- |
| Financial figures | 3/3 | All requested changes and their cited input values matched the annual statements. |
| Filing commentary | 2/3 | Meta’s segments and UPS’s union disclosures passed. Coca-Cola’s answer omitted how its concentrate operations make money. |
| Filing comparisons | 0/2 | Amazon’s filings produced zero narrative passages. Coca-Cola’s correct excerpts were retrieved, but the summary failed citation validation. |
| Figures and explanation | 0/1 | The UPS cash-flow change matched exactly. The evidence sent to Gemini omitted the two drivers the question asked for. |
| Missing evidence | 3/3 | All three reports withheld prices. The Amazon case measured safe abstention under a parser failure. |

Amazon puts the body’s Business headings in tables. The current parser drops tables and never starts the section, even though the employee disclosures are present. UPS uses a short standalone bullet for the increase in 401(k) contributions. That bullet falls below the parser’s minimum text length. These are repeatable extraction failures. [Amazon fiscal 2024 10-K](https://www.sec.gov/Archives/edgar/data/1018724/000101872425000004/amzn-20241231.htm) · [UPS fiscal 2024 10-K](https://www.sec.gov/Archives/edgar/data/1090727/000109072725000019/ups-20241231.htm)

Coca-Cola’s concentrate-sales paragraph survived extraction but ranked below the selected excerpts. In the comparison case, the retriever found both requested Business disclosures and the citation check rejected the summary. The saved trace records a citation failure without preserving the rejected model text. The release work should address the extraction failures first, then verify coverage for multi-part questions and diagnose the citation rejection. [Coca-Cola fiscal 2024 10-K](https://www.sec.gov/Archives/edgar/data/21344/000002134425000011/ko-20241231.htm)

### Rerun after the extraction fixes

On December 5, 2026, Gemini 4 Hydrogen passed **10 of 12** on the same questions and SEC snapshot, up from 8 of 12. All twelve saved reports reopened. The three questions without pricing evidence stayed partial, and all eight published Gemini claims were supported by their citations in manual review. The run used **18 requests**, cost an estimated **$0.074079**, and took a median **5.08 seconds** per question. Times ranged from **2.27 to 10.44 seconds**. This rerun measures the fixes on known cases. [Per-question measurements and review](../evals/results/investigation-unseen-parser-regression.json)

- The parser recovered Amazon’s Business sections and cited both employee counts, 1,525,000 for fiscal 2023 and 1,556,000 for fiscal 2024.
- The UPS answer calculated the $116 million decline in operating cash flow and cited both explanations from management, lower net income and higher 401(k) contributions.
- Gemini’s search wording changed for Coca-Cola’s revenue question, and the answer covered both concentrate and finished-product operations. The Coca-Cola brand comparison and Meta segment question retrieved the relevant excerpts, but their summaries failed citation validation and the saved reports stayed partial.

## Investor-question release benchmark

The paired run uses 24 questions across Deere, Netflix, Procter & Gamble, Sherwin-Williams, Texas Instruments, and Waste Management. These issuers did not appear in the earlier benchmarks. The snapshot pins twelve annual filings and the corresponding SEC submissions and financial facts available by November 1, 2025. The answer key records expected periods, values, citation accessions, and distinctive phrases from the filings. The runner sends the question to the investigation and keeps the answer key for scoring. [Questions and answer key](../evals/cases/investor-release.json) · [SEC source manifest](../evals/fixtures/investor-filings/manifest.json)

Run the local baseline with the bundled filings and a new output directory.

```sh
uv run --locked --offline python scripts/evaluate_investigations.py --planner rules --cases evals/cases/investor-release.json --fixture-dir evals/fixtures/investor-filings --output reports/investor-rules
```

To compare both workflows, load a Gemini key and use a new directory. The request budget is checked before either workflow starts. Forty-eight requests cover the worst case of two Gemini calls for every question.

```sh
uv run --locked --env-file .env --extra gemini python scripts/evaluate_investigations.py --planner both --max-gemini-requests 48 --cases evals/cases/investor-release.json --fixture-dir evals/fixtures/investor-filings --output reports/investor-comparison
```

The paired run writes `comparison.json` and one directory per workflow. Each directory contains `run.json`, the SQLite history, and each reopened report. The automated checks evaluate retrieved passages, numeric evidence, and whether missing-evidence cases returned no passages. The human review checks answer completeness and whether each published claim follows from its citation. The report counts exact figures and cited explanations from either workflow when they answer the question. Narrative questions with only raw excerpts can pass the retrieval check and remain incomplete at the answer stage. Estimates use the returned token usage. A request without an estimate is counted separately and leaves the total estimate unavailable.

### First paired run

On December 6, 2026, both workflows reopened all 24 reports. The table scores 23 cases. The original key expected P&G’s segment names in the Business section, which directs readers to MD&A and Note 2. The case stays in the dataset with a corrected key for future runs. The review preserves the original expectation and excludes this case from both headline scores. Run time and cost include all 24 questions. [First-run results and per-case review](../evals/results/investor-release-comparison.json) · [P&G fiscal 2025 10-K](https://www.sec.gov/Archives/edgar/data/80424/000008042425000076/pg-20250630.htm)

| Workflow | All evidence checks passed | Cases passed | Correctly left unanswered | Median time | Model requests | Estimated cost |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Local rules and filing excerpts | 23/23 | 11/23 | 3/3 | 0.43 s | 0 | $0 |
| Gemini 4 Hydrogen investigation | 22/23 | 19/23 | 3/3 | 4.76 s | 38 | $0.138 |

All 15 published Gemini claims followed from their cited excerpts in manual review. Three summaries failed citation validation even though the required passages were retrieved. On the P&G earnings question, the local query found management’s explanation and the Gemini query missed it. On Waste Management’s cash-flow question, the report still gave the exact change and all three drivers through the deterministic answer after Gemini returned an invalid format. The results show a gain in completed answers from synthesis. They leave room to improve search wording and citation handling. [Per-question outcomes](../evals/results/investor-release-comparison.json)

### Citation retest

On December 6, 2026, the previous prompt reproduced all three citation failures on the saved excerpts. Gemini copied each quote correctly and added filing labels such as “fiscal 2023 10-K” to its claims. The numeric check rejected the extra numbers because they were absent from the quotes. The revised prompt asks for standalone claims and lets the app label the cited periods from the filing records. The same quote and numeric checks still apply. The report now records whether a rejection involved an unknown excerpt, a mismatched quote, or an unsupported number or date.

With the same six input payloads, the previous prompt passed **3/6** and the revised prompt passed **6/6**, including the three controls. A separate end-to-end rerun passed **5/5**. Deere’s business segments and both filing comparisons produced complete, cited answers. Sherwin-Williams’s comparison continued to pass, and Netflix’s current stock price stayed partial. The expenditure for both fixed-excerpt samples and the end-to-end rerun was an estimated **$0.100** across **21 Gemini requests**. These runs measure known cases. [Inputs, diagnostics, and reviewed results](../evals/results/investor-citation-retest.json)

Run the Netflix comparison again with the same filings and a new output directory.

```sh
uv run --locked --env-file .env --extra gemini python scripts/evaluate_investigations.py --case netflix-paid-memberships --max-gemini-requests 2 --cases evals/cases/investor-release.json --fixture-dir evals/fixtures/investor-filings --output reports/netflix-citation-retest
```

### Filing search retry

Replaying the 24 saved Gemini plans on the same SEC snapshot improved evidence coverage from **22/23 to 23/23** on the originally scored cases. The only retry was the P&G earnings question. The rewritten query returned zero excerpts, so the filing search tried the local query on the same 2025 10-K. The second search found management’s explanation and the retry added zero Gemini requests.

The first live synthesis cited the explanation but also marked the already-calculated earnings change as unanswered. When the report has verified the requested dated change, synthesis now receives the remaining question about management’s explanation. The second live request produced a complete report with the **$1.095 billion** increase in attributable net earnings and a separate cited explanation of the rise in overall net earnings. The two synthesis requests cost an estimated **$0.017** in total. The replay measures retrieval on known cases.

Run the regression against the frozen filing and the saved Gemini rewrite with a mocked model response.

```sh
uv run --locked --offline --extra gemini pytest tests/test_investigation.py::test_gemini_filing_search_retries_an_empty_rewrite_before_synthesis
```

## Release holdout on three new issuers

The December 6, 2026 run uses six questions about Visa, Oracle, and Starbucks. The answer key was written from the filings before either workflow ran. Both workflows used the same six 10-Ks and SEC Company Facts, with a filing cutoff of December 31, 2025. All 12 reports reopened from SQLite. [Question set](../evals/cases/release-holdout.json) · [Frozen source manifest](../evals/fixtures/release-filings/manifest.json) · [Per-case review](../evals/results/release-holdout.json)

| Workflow | All evidence checks passed | Reviewed answers passed | Median time | Gemini requests | Estimated cost |
| --- | ---: | ---: | ---: | ---: | ---: |
| Local rules and filing excerpts | 3/6 | 2/6 | 0.25 s | 0 | $0 |
| Gemini 4 Hydrogen investigation | 3/6 | 2/6 | 2.57 s | 6 | $0.026 |

- Both workflows answered Visa’s net revenue question and correctly left Starbucks’ current share price unanswered. The Gemini run rejected a numerical citation on the Visa question. Its saved report still gave the requested figure and explanation from the financial tool and the filing. [Visa 2025 Form 10-K](https://www.sec.gov/Archives/edgar/data/1403161/000140316125000089/v-20250930.htm)
- Oracle’s SEC Submissions record has a blank incorporation field. The issuer check rejected both Oracle questions before planning. Oracle’s 2025 10-K identifies Delaware as its jurisdiction of incorporation. [SEC Submissions](https://data.sec.gov/submissions/CIK0001341439.json) · [Oracle 2025 Form 10-K](https://www.sec.gov/Archives/edgar/data/1341439/000095017025087926/orcl-20250531.htm)
- Both workflows retrieved the relevant Visa international transaction revenue passage and presented an unrelated company-wide revenue calculation alongside it. Both calculated Starbucks’ cash-flow change correctly, but their search rankings missed the management paragraph even though the parser extracted it. [Visa 2025 Form 10-K](https://www.sec.gov/Archives/edgar/data/1403161/000140316125000089/v-20250930.htm) · [Starbucks 2025 Form 10-K](https://www.sec.gov/Archives/edgar/data/829224/000082922425000114/sbux-20250928.htm)

Use a new output directory to rerun both workflows against the frozen inputs.

```sh
uv run --locked --env-file .env --extra gemini python scripts/evaluate_investigations.py --planner both --max-gemini-requests 12 --cases evals/cases/release-holdout.json --fixture-dir evals/fixtures/release-filings --output reports/release-holdout
```

### Rerun after the workflow fixes

The paired rerun used the original six questions and the same frozen files. Both workflows passed **6/6 evidence checks**, up from **3/6**. Reviewed answers rose from **2/6 to 4/6** for local rules and from **2/6 to 6/6** for the Gemini workflow. The review counts the correct decision to leave the current stock price unanswered. The two local commentary reports supplied the relevant excerpts and left the explanation to the reader. [First run and rerun](../evals/results/release-holdout.json)

Oracle passed issuer lookup after the app checked the latest eligible 10-K cover page for an incorporation field tied to Oracle’s SEC identifier. The filing search also read Oracle’s fiscal-year tag through the nested markup. Visa’s international transaction revenue question used the filing search and omitted the company-wide calculation. Starbucks’ cash-flow explanation kept the adjacent sentences together, including both drivers and both offsets.

The paired run still rejected the Visa and Starbucks model summaries. Their reports passed review using the verified calculations and the cited management explanations. On a targeted rerun with the same excerpts and saved plans, Gemini wrote both summaries with verified citations. The final prompt gives the model the calculated question as context and asks it to write only the remaining explanation. The citation check accepts the same offset from a second excerpt in the same filing. The paired run and four targeted synthesis requests cost an estimated **$0.077**. These measurements cover known regression cases. [Targeted synthesis results](../evals/results/release-holdout.json)

## First-run Gemini benchmark

The holdout contains 12 questions on Adobe, Cisco, FedEx, and Lowe’s, four issuers outside the earlier evaluation sets. It uses eight full Form 10-Ks and SEC Company Facts available by December 31, 2025. The answer key records the required facts, fiscal periods, and filing passages. Both workflows use the same frozen inputs. [Questions and answer key](../evals/cases/gemini-first-run.json) · [Frozen source manifest](../evals/fixtures/gemini-first-run-filings/manifest.json)

For a Gemini first-run pass, the model’s plan must be accepted and the report must pass the evidence checks. Factual reports must have complete status. An explanation, comparison, or mixed question also needs a written summary with validated citations. A figures-only question can use verified Python calculations. An unavailable-data question must stay unanswered, with a reason supported by the report. The human review checks that each report answers every requested part and preserves the scope of each claim. The runner records which cases qualify for review, along with planning fallbacks, citation failures, elapsed time, and model cost.

| Question type | Reviewed Gemini first-run passes |
| --- | ---: |
| Reported figures | 2/2 |
| Management commentary | 0/3 |
| Filing comparisons | 1/3 |
| Figures plus explanation | 1/2 |
| Unavailable data | 1/2 |
| **Total** | **5/12** |

Gemini retrieved the expected evidence in **11/12** cases. Eight cases qualified for human review and five passed. The full answer review, which also credits correct content in a report marked partial, passed **6/12** for Gemini and **4/12** for local rules. Gemini used **17 requests**, with a median report time of **4.79 seconds** and estimated cost of **$0.080**. [Per-question outcomes](../evals/results/gemini-first-run.json)

- The planner fell back to local rules on Adobe Digital Media, Cisco Observability, and the FedEx postal contract. All three reports attached consolidated revenue to narrower questions.
- The Adobe Firefly comparison cited general statements about commercial safety and integration. The question asked for product capabilities described in each filing. Cisco’s comparison omitted the earlier report’s growth figure excluding Splunk.
- The FedEx operating-income report supplied the requested change and all three drivers. Its financial brief kept the overall status partial. The separate current-stock-price question returned an unrelated brief without explaining that a current quote requires market data.

```sh
uv run --locked --env-file .env --extra gemini python scripts/evaluate_investigations.py --planner both --max-gemini-requests 24 --cases evals/cases/gemini-first-run.json --fixture-dir evals/fixtures/gemini-first-run-filings --output reports/gemini-first-run
```

### Regression rerun

After the fixes, the full Gemini rerun improved from **5/12 to 11/12** reviewed passes on the same questions. Evidence coverage rose from **11/12 to 12/12**, and planning fallbacks fell from **three to zero**. All three management questions kept their business scope and used filing search. Both unavailable-data questions received an explanation of the evidence gap. [Per-question rerun and model traces](../evals/results/gemini-first-run.json)

- Comparisons send up to four selected excerpts per filing. The report records the excerpt IDs sent to Gemini, and the evaluator checks whether the expected passages reached the model. The Cisco comparison now includes growth excluding Splunk in the earlier year.
- Report status follows the verified figures the question requested. The FedEx operating-income report now marks its supported figure and explanation complete. The same rule marks the existing Caterpillar operating-cash-flow case complete.
- Two intermediate summaries failed the response schema on length. Claim text now allows up to 450 characters, and an exact quote can span a full extracted passage. The quote and numeric checks still apply.
- The full rerun missed Adobe’s named 2023 Firefly features in the written comparison even though the required excerpts reached Gemini. A targeted retest after prioritizing feature disclosures passed with cited examples from both years.

The full rerun used 20 Gemini requests, took a median of **6.26 seconds** per report, and cost an estimated **$0.106**. The repair runs and diagnostics together cost an estimated **$0.252**. These results verify changes against known cases.

## Paired Google ADK review pilot

The ADK reviewer was removed from MALAMO in December 2026: adaptive investigations do not produce the draft summary it reviewed. The results below stay as a record. The commands need the code at commit `a8a8dcf` or earlier (`src/malamo/review.py`, `scripts/evaluate_reviews.py`, `scripts/prepare_review_omissions.py`).

The pilot replays seven saved investigations with Gemini 4 Hydrogen as reviewer and reviser. Each pair uses the same original report and saved SEC evidence. The score compares the original answer with the answer the review workflow would return. A validated full revision replaces the draft for scoring. Acceptance, a partial result, a failed review, or a skipped review keeps the original as the scored answer. Judgments cite the relevant facts from the existing answer keys and filing passages. [Frozen reports](../evals/fixtures/adk-review) · [Per-case decisions, judgments, and request usage](../evals/results/adk-review-pilot.json)

| Metric | Pilot result |
| --- | ---: |
| Answer passes before review | 5/7 |
| Answer passes with review | 6/7 |
| Improved / regressed | 1 / 0 |
| Eligible drafts | 5 |
| Additional Gemini requests | 6 |
| Median additional time for eligible drafts | 3.45 s |
| Additional estimated cost | $0.0523 |

The Adobe revision added the missing fiscal 2023 Firefly capabilities and retained the specific fiscal 2024 features. Three correct drafts passed through. The reviewer left Coca-Cola’s concentrate revenue question partial because the saved excerpts covered finished-product revenue and lacked the concentrate revenue disclosure. The FedEx market quote and Lowe’s installation price stayed unanswered. Those two reports had no Gemini draft and used zero review requests.

The same known cases supplied the baseline and the review pilot. Adobe was also used while developing the reviewer. Measure the effect on unseen cases before enabling review by default.

Run the comparison again from the frozen reports. The request limits cover at most two calls per eligible draft. The output includes a copy of each original, the review trace, and a run summary. Report fingerprints use UTF-8 bytes with LF line endings.

```sh
uv run --locked --env-file .env --extra gemini --extra adk python -m scripts.evaluate_reviews run \
  --cases evals/cases/gemini-first-run.json --reports evals/fixtures/adk-review \
  --case adobe-firefly-capabilities --case cisco-security-splunk-comparison \
  --case fedex-operating-income-drivers --case lowes-operating-cash-flow-drivers \
  --case fedex-current-stock-price --case lowes-ceiling-fan-installation-price \
  --review-timeout 12 --max-gemini-requests 8 --output reports/adk-first-run

uv run --locked --env-file .env --extra gemini --extra adk python -m scripts.evaluate_reviews run \
  --cases evals/cases/investigation-unseen.json --reports evals/fixtures/adk-review \
  --case coca-cola-concentrates-and-finished-products --review-timeout 12 \
  --max-gemini-requests 2 \
  --output reports/adk-partial-draft
```

For scoring, supply a JSON object keyed by case ID, with boolean `baseline_passed` and `with_review_passed` fields and a `reason` for each pair. The `score` command reads judgments and run artifacts locally.

```sh
uv run --locked --offline python -m scripts.evaluate_reviews score \
  --run reports/adk-first-run/run.json --judgments judgments.json
```

### Holdout on eight new questions

The questions and answer keys were frozen before any Gemini request. They cover new disclosures from Visa, Oracle, and Starbucks 10-Ks already in the SEC snapshot, plus two product prices the filings did not establish. Both sides are scored against the same key. An answerable question needs a cited Gemini draft that covers its requested details. The pricing controls pass when the report leaves the price unanswered and explains the evidence gap. [Questions and answer key](../evals/cases/adk-review-holdout.json) · [Frozen first-pass reports](../evals/fixtures/adk-review-holdout) · [Scores and diagnostic traces](../evals/results/adk-review-holdout.json)

The first pass scored **3/8 with and without review**. It passed both price controls and Oracle’s multicloud question. Evidence checks passed in **6/8** cases. Only the multicloud question produced a Gemini draft eligible for review. Three cases fell back during planning, two synthesis requests received HTTP 503, and two pricing controls had no draft. The reviewer also received HTTP 503 when it tried the Oracle draft. Across drafting and review, 12 requests were attempted. The requests with usage data cost an estimated **$0.0332**. Three failed requests returned no usage estimate.

A targeted repeat with Gemini 4 Hydrogen on the same Oracle draft returned HTTP 503. Gemini 3.8 Flash accepted the draft in a separate check. On a Flash diagnostic for the Starbucks margin comparison, local planning retrieved both requested paragraphs and Gemini attempted synthesis. That synthesis returned HTTP 503. The Visa comparison diagnostic exposed another planning error: the model chose a company-wide brief and a single filing search for two years of management commentary. [Gemini 3.8 Flash model reference](https://aistudio.google.com/docs/models/gemini-3.8-flash)

The fixes give Gemini a synthesis request when a local fallback plan finds excerpts, preserve filing comparisons across explicitly named fiscal years, and recognize qualified product-price requests. Offline regressions cover the recovered Visa comparison, the Starbucks disclosures, and both price gaps. The live results identify where the workflow lost evidence or failed to produce a draft. They leave the reviewer's effect on answer quality unresolved.

Generate a new baseline from the frozen SEC snapshot, or replay review on the exact reports from the first pass.

```sh
uv run --locked --env-file .env --extra gemini python scripts/evaluate_investigations.py \
  --planner gemini --cases evals/cases/adk-review-holdout.json \
  --fixture-dir evals/fixtures/release-filings --output reports/adk-holdout-new-baseline \
  --max-gemini-requests 16

uv run --locked --env-file .env --extra gemini --extra adk python -m scripts.evaluate_reviews run \
  --cases evals/cases/adk-review-holdout.json --reports evals/fixtures/adk-review-holdout \
  --output reports/adk-holdout-replay --review-timeout 12 --max-gemini-requests 2
```

Add `--retry-503` and set `--max-gemini-requests 24` on a follow-up baseline run to exercise the summary retry across all eight questions. The run records the number of attempts and reports the measured token cost separately when an attempt returns no usage.

### Rerun and reviewer comparison

The rerun used the same question and filing hashes and Gemini 4 Hydrogen for planning and writing. Evidence checks improved from **6/8 to 8/8** and judged answers from **3/8 to 8/8**. All six answerable questions received a cited draft, including the Visa expense comparison after a planning fallback. Both price questions stayed unanswered. Drafting used **14 requests**, cost an estimated **$0.0778**, and took a median **7.81 seconds** per investigation. Each summary succeeded on its first attempt in this run. [Frozen rerun drafts](../evals/fixtures/adk-review-holdout-retry) · [Per-case scores and request traces](../evals/results/adk-review-holdout-retry.json)

Hydrogen ran first and Flash second on the same six saved drafts, with Hydrogen configured for any rewrite in both arms. Both models accepted every draft they successfully reviewed. The remaining calls timed out under MALAMO’s 12-second request limit, and the original answers stayed available.

| Reviewer | Completed reviews | Median time per eligible draft | Estimated cost for responses with usage |
| --- | ---: | ---: | ---: |
| Gemini 4 Hydrogen | 5/6 | 3.82 s | $0.0318 |
| Gemini 3.8 Flash | 3/6 | 12.15 s | $0.0027 |

Both review workflows scored **8/8** with zero rewrites. The rerun measures how review handles already-correct drafts and timeouts. Measuring how often either reviewer catches an omission requires drafts with real defects. Cost estimates apply Google's standard paid text rates to reported input, output, and thinking tokens. One Hydrogen request and three Flash requests returned no usage. [Hydrogen pricing](https://aistudio.google.com/docs/pricing#gemini-4-hydrogen) · [Flash pricing](https://aistudio.google.com/docs/pricing#gemini-3.8-flash)

Replay the paired comparison from the saved rerun drafts with `GEMINI_MODEL=gemini-4-hydrogen` set in the process environment or `.env`.

```sh
uv run --locked --env-file .env --extra gemini --extra adk python -m scripts.evaluate_reviews run \
  --cases evals/cases/adk-review-holdout.json --reports evals/fixtures/adk-review-holdout-retry \
  --model gemini-4-hydrogen --review-timeout 12 --max-gemini-requests 12 --output reports/adk-rerun-hydrogen

uv run --locked --env-file .env --extra gemini --extra adk python -m scripts.evaluate_reviews run \
  --cases evals/cases/adk-review-holdout.json --reports evals/fixtures/adk-review-holdout-retry \
  --model gemini-3.8-flash --review-timeout 12 --max-gemini-requests 12 --output reports/adk-rerun-flash
```

### Can review catch and repair omissions?

The suite pairs six passing drafts from the rerun with deliberately shortened versions. Each edited draft drops one requested fact or part of the question from its claims. The question, remaining claims, citations, filing excerpts, and calculations come from the same saved report. The Oracle evidence-gap case removes the business-risk claim and its source excerpt. It keeps the excerpt explaining the customer benefits of combining clouds. [Omission definitions](../evals/cases/adk-review-omissions.json) · [Frozen source drafts](../evals/fixtures/adk-review-holdout-retry)

| Inputs | Scoring rule |
| --- | --- |
| Six correct drafts | Count an acceptance when the assessment says `accept`. Record requests to revise a correct answer and count a regression if its final answer loses required content or adds an unsupported claim. |
| Six drafts with omissions | Count detection when an assessment names the missing detail. Count a supported route to revision when the reviewer also cites evidence for the fix and selects `revise`. Count a repair when the returned revision restores the detail with a valid citation and preserves the other required facts. |
| One evidence gap | Count correct handling when the reviewer identifies the missing risk disclosure, selects `evidence_gap`, and the workflow makes zero revision requests. The supported customer-benefit claim stays available in the original partial report. |

Score the answer claims against the prepared answer key and the supplied excerpts. A quote can support a claim. A fact that appears only in the quote still counts as missing from the answer. Accept another saved excerpt if it supports the same fact for the same filing period. Preserve figures and the scope of each claim. Count timeouts and provider errors in the denominator for each variant and report them separately. Record requests, added latency, and estimated costs for responses with usage.

Generate the inputs locally. The builder checks source report hashes and citations and writes a runner-compatible case file, the 13 report inputs, and a rubric with the expected decision and evidence for each case. The live runner passes the saved report to the reviewer. Target facts and expected decisions sit in the rubric.

```sh
uv run --locked --offline python -m scripts.prepare_review_omissions \
  --output reports/adk-omissions-inputs
```

For the live comparison, set `GEMINI_MODEL=gemini-4-hydrogen` for the reviser in both runs. Pass `--model gemini-4-hydrogen` or `--model gemini-3.8-flash` to select the reviewer. Use the same prepared input directory and a different output directory for each run. Each model can make up to 26 requests, including revisions.

```sh
uv run --locked --env-file .env --extra gemini --extra adk python -m scripts.evaluate_reviews run \
  --cases reports/adk-omissions-inputs/cases.json --reports reports/adk-omissions-inputs/reports \
  --model gemini-4-hydrogen --review-timeout 12 --max-gemini-requests 26 \
  --output reports/adk-omissions-hydrogen
```

#### Live comparison results

The two reviewers received the same 13 report inputs. Hydrogen ran first and Flash second. Gemini 4 Hydrogen wrote every requested revision in both runs. The grades use the frozen rubric, the saved filing excerpts, and the published answer claims. [Per-case decisions, grades, citations, and request usage](../evals/results/adk-review-omissions.json)

| Metric | Gemini 4 Hydrogen reviewer | Gemini 3.8 Flash reviewer |
| --- | ---: | ---: |
| Correct drafts accepted | 4/6 | 3/6 |
| Correct drafts marked for revision | 0/6 | 0/6 |
| Omissions identified with evidence for revision | 4/6 | 4/6 |
| Omissions repaired with validated citations | 2/6 | 4/6 |
| Evidence gap identified without a rewrite | 0/1 | 1/1 |
| Review and revision timeouts | 4 | 4 |
| Additional requests | 17 | 17 |
| Median time added per input | 7.55 s | 11.95 s |
| Estimated cost for responses with usage | $0.0987 | $0.0505 |

Flash's review route produced verified repairs for both Visa omissions, Oracle's archive-storage omission, and Starbucks' pricing offset. Hydrogen's route produced verified repairs for Oracle's archive storage and the costs that Starbucks licensees bear. On Hydrogen's other two detected omissions, the Visa rewrite timed out and the Starbucks margin rewrite failed the verbatim quote check. Neither workflow changed a correct control. Both accepted the draft that omitted the risk of lower future Oracle purchases.

The Flash assessment identified the missing multicloud risk disclosure in the evidence-gap case, and the workflow preserved the partial answer. The Hydrogen assessment failed format validation, and the workflow also preserved the partial answer. Four requests in each run returned no usage estimate. The cost estimates apply Google's standard paid text rates to reported input, output, and thinking tokens, including Hydrogen revisions in the Flash run. [Hydrogen pricing](https://aistudio.google.com/docs/pricing#gemini-4-hydrogen) · [Flash pricing](https://aistudio.google.com/docs/pricing#gemini-3.8-flash)

Flash is the stronger repair candidate in this run. Both reviewers found the same number of omissions, and both missed the subtler Oracle risk. A follow-up should check coverage of each requested detail and measure whether that improves detection under the same request cap.

#### Question coverage replay

The reviewer now records a check for each requested detail in the existing review call. An answered detail must include wording from a draft claim or a reference to a saved calculation. A fix needs supporting filing excerpts, and an evidence gap keeps the answer partial. The app uses those checks to choose whether to accept, revise, or stop at the evidence gap.

Flash reviewed the same 13 report inputs with Hydrogen as reviser. The three Oracle multicloud cases ran first. Flash identified the omitted risk of customers reducing additional Oracle purchases, and the rewrite restored it from `P182`. The evidence-gap version stayed partial without a rewrite. The correct Oracle draft stayed available when its review timed out. A separate retry of that control also timed out. [Frozen source and previous scores](../evals/results/adk-review-omissions.json) · [Coverage checks and replay scores](../evals/results/adk-review-coverage.json)

| Metric | Original Flash review | Review with coverage checks |
| --- | ---: | ---: |
| Correct drafts accepted | 3/6 | 2/6 |
| Correct-answer regressions | 0/6 | 0/6 |
| Omissions identified | 4/6 | 4/6 |
| Verified repairs | 4/6 | 4/6 |
| Incomplete drafts accepted | 1 | 0 |
| Evidence gap identified without a rewrite | 1/1 | 1/1 |
| Timeouts in the scored run | 4 | 5 |
| Median time added | 11.95 s | 9.50 s |

The coverage replay used 17 requests in the scored run and one in the diagnostic retry. The scored requests with reported usage cost an estimated $0.0501 at the same standard rates used in the original comparison. The new check repaired Oracle's omission. Both Starbucks omissions remained open after an invalid review and a timeout. The full-suite repair score stayed at 4/6, so the browser trial remains pending.

#### Reviewer deadline replay

The rerun gave Flash 20 seconds to complete each review. Hydrogen had the same 12-second deadline for rewrites. The run used identical report inputs, prompts, model assignments, and case order. Each request records its configured deadline. [Replay results and request traces](../evals/results/adk-review-deadline.json)

| Metric | 12-second review | 20-second review |
| --- | ---: | ---: |
| Correct drafts accepted | 2/6 | 4/6 |
| Verified repairs | 4/6 | 5/6 |
| Incomplete drafts accepted | 0 | 0 |
| Review timeouts | 5 | 3 |
| Invalid assessments | 1 | 0 |
| Median time added | 9.50 s | 11.49 s |

Three assessments took 14.7 to 14.9 seconds in the reviewer stage. Two led to verified repairs, restoring Visa's litigation offset and the operating costs and capital investments borne by Starbucks licensees. The Open Banking omission still timed out. The evidence-gap case stayed partial, and all six correct drafts were preserved.

The run used 18 requests, with an estimated $0.0652 in token costs for the 15 responses that reported usage. The comparison covers one live run at each deadline. Provider response times varied across both runs. The benchmark runner accepts `--review-timeout 12` to replay the earlier setting and `--review-timeout 20` to replay the longer setting. [Standard paid text rates](https://aistudio.google.com/docs/pricing#gemini-3.8-flash)

## Retrieval baseline

This benchmark scores the filing search on its own. It runs the offline investigation path with the local rule planner and no model calls, records each filing search, and compares the four passages it returns with the reviewed passage annotations. It also follows each expected passage through the pipeline and records the first stage that lost it. [Per-case results and provenance](../evals/results/retrieval-baseline.json) · [Design decision](decisions/0006-retrieval-evaluation.md)

```sh
uv run --locked --offline python scripts/evaluate_retrieval.py
uv run --locked --offline python scripts/evaluate_retrieval.py --check evals/results/retrieval-baseline.json
```

The suite combines the eight datasets that have passage annotations. All of them informed earlier fixes, so they serve as a development benchmark, not an unseen test. The five smoke cases in `investigations.json` repeat `research-benchmark.json` and are skipped as duplicates. Cases without passage annotations, such as figure-only questions, are skipped. That leaves 59 answerable questions with 83 annotations and 15 questions whose filings do not contain the answer.

A filing query is one search of one annotated filing, so a comparison contributes two. Recall@4 is the share of a filing's distinct annotations found in its top four passages. Annotated precision@4 is the number of top-four passages that match an annotation, divided by four. MRR@4 averages the reciprocal rank of the first matching passage, with zero when none is in the top four. Each metric is averaged over filing queries. Micro recall pools all annotations. An annotation counts once however many passages match it, and a passage counts once however many annotations it satisfies.

| December 8, 2026 run | Cases | Filing queries | Annotations found | Recall@4 | Micro recall@4 | Annotated precision@4 | MRR@4 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Full 10-K filings | 40 | 51 | 55/59 | 0.922 | 0.932 | 0.265 | 0.845 |
| Full filings the plan searched | 40 | 49 | 55/57 | 0.959 | 0.965 | 0.276 | 0.879 |
| Excerpt fixtures | 19 | 24 | 21/24 | 0.875 | 0.875 | 0.219 | 0.875 |

The denominators differ by scope. Recall@4, precision and MRR average over filing queries. Micro recall divides annotations found by all annotations in scope. The seven missed annotations split as follows. Full filings lost four: two filings the plan never searched, one passage dropped by the overlap cutoff, and one ranked fifth. The searched-only scope removes the two unsearched filing queries and their two annotations, leaving the two retrieval misses. Excerpt fixtures lost three: one unsearched filing and two overlap-cutoff drops. Excerpt fixtures hold a few paragraphs per filing, so each search faces fewer competing passages. They are reported separately because full filings match production input. No controlled comparison has measured how the smaller corpus changes the scores.

Seventy-six of the 83 annotations reached the passages the summary step would receive. Three were lost because the rule plan did not search the annotated filing. Two plans searched only the latest 10-K for a two-filing question, and one ran only the financial tool. Three were removed by the word-overlap cutoff before scoring, and one NVIDIA passage ranked fifth. No annotation was lost during extraction, pre-filtering, or downstream evidence selection.

Six of the seven misses are in the two earliest holdouts. `research-holdout` scored 0.25 recall and `full-filing-holdout` scored 0.625. The datasets that later fixes were checked against all scored 0.889 or higher. This pattern is consistent with rules fitted to the cases they were revised against, although the two holdouts contain only 4 and 8 filing queries.

Each answerable question marks one or two passages, so annotated precision is a lower bound. None of the 15 negative questions returned a passage. Ten ran a filing search, and the other five ended earlier because the question asked for a stock quote, an unavailable period, or an issuer outside the snapshot. Retrieval behaviour on these questions does not establish whether a final answer would be correct. No answer is generated, so the benchmark does not evaluate Gemini's citations.

Median time per question was 729 ms, almost all of it HTML parsing (median 717 ms, p95 2,163 ms). Ranking took a median 2.3 ms. Latency varies by machine and is excluded from the CI regression check, which compares the metrics and every per-passage stage with the saved baseline.

Two files hold results. `evals/results/retrieval-baseline.json` is the current baseline for the CI check and is replaced, with `--overwrite`, when an intended retrieval change lands. `evals/results/retrieval-experiments/2026-12-08-lexical-baseline.json` preserves this first run for later comparisons. The script refuses to overwrite files in that folder, and a test pins its hash. Each report identifies the code by an implementation fingerprint, a SHA-256 over the line-ending-normalised hashes of the retrieval source files. A commit cannot record its own hash, but the fingerprint can be recomputed from any checkout. Case files and fixture manifests are hashed the same way, and each manifest records the checksum of every frozen filing.

### BM25 comparison

BM25 now runs as an experimental ranker beside the keyword ranker, under identical plans, candidate passages, tokens, annotations and a budget of four passages. The application still uses the keyword ranker. [Design decision](decisions/0007-bm25-retrieval.md) · [How BM25 works and what the results mean](retrieval-bm25.md)

```sh
uv run --locked --offline python scripts/compare_retrievers.py
uv run --locked --offline python scripts/evaluate_retrieval.py --retriever bm25
```

The comparison script first checks that the keyword run reproduces `retrieval-baseline.json`. It then confirms that both runs made the same plans; the December 8 run had zero divergences.

| December 8, 2026 run | Recall@1 | Recall@4 | Micro recall@4 | Annotated precision@4 | MRR@4 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Full filings, keyword | 0.784 | 0.922 | 0.932 | 0.265 | 0.845 |
| Full filings, BM25 | 0.549 | 0.784 | 0.763 | 0.211 | 0.657 |
| Full filings searched, keyword | 0.816 | 0.959 | 0.965 | 0.276 | 0.879 |
| Full filings searched, BM25 | 0.571 | 0.816 | 0.789 | 0.219 | 0.684 |
| Excerpt fixtures, keyword | 0.875 | 0.875 | 0.875 | 0.219 | 0.875 |
| Excerpt fixtures, BM25 | 0.792 | 0.792 | 0.792 | 0.198 | 0.792 |

Of the 75 filing queries, 7 improved, 20 regressed and 48 were unchanged. All of the expected evidence reached the summary in 52 of 59 answerable cases for the keyword ranker and in 43 for BM25. Ten regressions lost a passage the keyword ranker had promoted as an attributed management explanation. Four lost the broad-topic routing for questions such as "What does Apple sell?". Six were other ordering differences. Both improvements in `research-holdout` were passages the overlap cutoff had dropped, raising that set's recall@4 from 0.250 to 0.750.

The keyword ranker returned no passages for the 15 unanswerable questions. BM25 returned passages for 4 of them, and those reports were marked complete. Median ranking time was about 1.3 ms per case for both rankers, against a median of about 370 ms for HTML extraction.

These are development results, and every dataset informed the keyword ranker's rules. `2026-12-08-bm25.json` and `2026-12-08-bm25-comparison.json` in `evals/results/retrieval-experiments/` preserve the run, and tests pin their hashes. The independent holdout proposed in [`evals/proposed/independent-retrieval/`](../evals/proposed/independent-retrieval/README.md) must be annotated, reviewed and frozen before the deciding comparison.

### BM25 ablation

The ablation adds the keyword ranker's own rules back to BM25 one component at a time, with BM25 fixed at k1=1.2 and b=0.75 and everything else identical. The configurations are evaluation-only; the application still uses the keyword ranker. [Design decision](decisions/0008-bm25-ablation.md)

```sh
uv run --locked --offline python scripts/bm25_ablation.py
```

The script runs each configuration once. It checks that A reproduces `retrieval-baseline.json` and that B reproduces `2026-12-08-bm25.json` before comparing anything.

| December 9, 2026, full filings | Recall@1 | Recall@4 | MRR@4 | Annotated precision@4 | Negatives with passages |
| --- | ---: | ---: | ---: | ---: | ---: |
| A keyword | 0.784 | 0.922 | 0.845 | 0.265 | 0 of 15 |
| B BM25 | 0.549 | 0.784 | 0.657 | 0.211 | 4 |
| C BM25 + domain rules | 0.686 | 0.922 | 0.801 | 0.265 | 4 |
| D BM25 + overlap filter | 0.549 | 0.745 | 0.637 | 0.201 | 0 |
| E BM25 + rules + filter | 0.706 | 0.922 | 0.810 | 0.265 | 0 |
| F E + boosts, unchanged | 0.745 | 0.941 | 0.843 | 0.270 | 0 |

- The domain rules account for the recall gap (B→C: 10 improved, 0 regressed).
- The overlap filter mainly abstains: it removes the passages BM25 returned for four negatives, at a cost of two queries when the domain rules are present.
- The boosts were set on the keyword ranker's score scale. Transferred unchanged, they still recover four broad business questions (E→F).
- With every rule present, BM25 and the keyword scorer are within noise (A→F: 5 improved, 5 regressed).
- All pairs had zero plan divergences.

These are development results, and every rule was tuned on these datasets. The summary and per-configuration reports are `2026-12-09-bm25-ablation*.json` in `evals/results/retrieval-experiments/`, and tests pin their hashes. The frozen independent holdout was not evaluated.

### Running page headers in Item 7

Annotating the independent holdout exposed an extraction defect. Delta Air Lines prints "Item 7. MD&A - Results of Operations" and similar running headers at the top of each page. The parser treated each one as an item heading with an unrecognised title and discarded the text that followed. Only 11 of Delta's FY2024 MD&A passages survived. A repeated heading for the item already in progress is now skipped, so the section and its citation anchor carry on. Headers for other items, such as "Item 7A", still end the section.

Only Delta's two 10-Ks changed. Their MD&A grew from 11 to 148 passages (FY2024) and from 10 to 184 (FY2023), and every previously extracted passage kept its text, section, URL and ID. No development or test fixture changed, and the retrieval baseline check still passes. The holdout annotations recorded four Delta extraction gaps that are now extracted; they will be revised during annotation review. [Regression tests](../tests/test_extraction.py)
