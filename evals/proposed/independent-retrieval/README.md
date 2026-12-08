# Independent retrieval holdout

**Status: frozen on December 9, 2026 after independent annotation and structural review. Never run against any retriever.** Exxon Mobil was excluded because its ticker now resolves to a successor registrant with no 10-K by the cutoff, leaving 23 active cases on four issuers (20 answerable, 3 insufficient-evidence; 52 required and 20 optional evidence groups). Dataset and fixture checksums are in [freeze.json](freeze.json); corrections, review decisions and the scope of the review are in [annotation-review.md](annotation-review.md).

The development benchmark informed every earlier fix to the keyword ranker, and the comparison with BM25 shows the effect: on the datasets those fixes were checked against, the keyword ranker scores at or near 1.0 recall@4, while on the earliest holdout it scores 0.25. A fair comparison of retrieval methods needs questions and annotations that no ranker has been tuned against. [ADR 0006](../../../docs/decisions/0006-retrieval-evaluation.md) · [ADR 0007](../../../docs/decisions/0007-bm25-retrieval.md)

## Proposed design

| | |
| --- | --- |
| Companies | Johnson & Johnson, Exxon Mobil, NIKE, Delta Air Lines, Lockheed Martin. None appear in any existing fixture. They cover healthcare, energy, consumer goods, airlines and defense, and NIKE adds a May fiscal year end. All five fall within MALAMO's issuer scope: incorporated in the U.S., listed on an exchange and outside financial-sector SIC codes. |
| Filings | The two latest original 10-Ks per company filed by November 1, 2025, chosen by the application's own filing selection. |
| Questions | 28 in total: 5 business operations, 5 financial risk, 3 management explanation, 3 revenue or cost driver, 5 terminology or paraphrase, 3 multi-evidence and 4 insufficient-evidence questions. They were written on December 8, 2026, before anyone read these filings or ran a ranker on them. |
| Annotations | Evidence groups: each required group counts once and is satisfied by any option that independently supports it; optional groups count toward precision only. Every active case is `reviewed`. |

The paraphrase questions deliberately avoid the filing's wording, for example "pile of contracted work it has not yet delivered" for backlog. They test the vocabulary mismatch that caused most of BM25's development regressions.

## Protocol

1. **Capture.** This needs approval, because it downloads about 15 documents from the SEC under the configured `MALAMO_SEC_USER_AGENT`, including Company Facts files of several megabytes.
   ```sh
   uv run --locked --env-file .env python scripts/capture_sec_fixtures.py --as-of 2025-11-01 --filings 2 --output evals/fixtures/independent-retrieval-filings JNJ XOM NKE DAL LMT
   ```
2. **Annotate from unranked passages.** Dump every extracted passage in document order and annotate from those files, not from any retriever's output.
   ```sh
   uv run --locked --offline python scripts/dump_filing_passages.py evals/fixtures/independent-retrieval-filings --output reports/annotation
   ```
   For each answerable question, record `accession`, `section`, `anchor` and a short verbatim `contains` phrase for every passage that supports part of the answer. Read the relevant section rather than searching for the question's words: keyword search would bias the annotations toward lexical rankers. For an insufficient-evidence question, read the relevant sections and confirm that no passage answers it. If the filings do support a question, reclassify it as answerable and note why. Drop or rewrite a question only before freezing, and record the reason.
3. **Review.** A second person checks every annotation against the filing. Mark each case `reviewed`. A case that cannot be verified stays `requires_review` and is reported separately from the scored cases.
4. **Freeze.** Commit the annotated case file and fixtures in a commit that contains no retrieval code changes. The commit's timestamp then shows that the annotations came before any run.
5. **Run once.** In a separately approved experiment, register the dataset as a holdout, not as part of `DEVELOPMENT_SUITE`, and compare the rankers with the existing harness. Publish the result whatever it shows, and do not tune on it. A later change must be tested on a new holdout.

## Known limitations

- The questions were written by someone who had read MALAMO's ranker code. They avoid the filings' wording where possible, but a subset written by someone unfamiliar with the code would make a useful comparison.
- Twenty-three active cases (20 answerable) give wide confidence intervals: one case moves recall by about five points.
- Annotations made from extracted passages cannot capture evidence that the parser fails to extract. Note such cases as extraction gaps rather than dropping them.
- Annotation was not blind, and the review checked the annotator's groupings rather than annotating independently; no inter-annotator agreement was measured.
- `lmt-segments-products` has a coverage ceiling of 0.8 recall@4, because its five required groups need five passages.
