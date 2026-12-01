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

Checkpoint tests interrupt the Microsoft investigation during filing commentary, reopen the file, and verify that the financial result and plan are reused. They also cover completed reports, a changed source response after resumption, and concurrent attempts to write the same checkpoint.
