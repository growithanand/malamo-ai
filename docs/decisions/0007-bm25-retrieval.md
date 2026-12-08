# ADR 0007 · BM25 as an experimental retriever

## Context

The production keyword ranker scores a passage by summing an IDF weight over query terms it contains. A passage must share at least half the query terms, and at least two, to be considered. Hand-written rules then adjust the result: broad questions such as "What does Apple sell?" are restricted to Item 1 and boosted by topic words. Management's attributed explanations of a metric change get priority. Phrase patterns add or subtract fixed points. These rules were added to fix specific benchmark failures. On the datasets they were checked against, the ranker scores 0.889–1.000 recall@4. On the earliest holdout it scores 0.250. [ADR 0006](0006-retrieval-evaluation.md)

## Decision

Add Okapi BM25 (`src/malamo/bm25.py`) as an evaluation-only alternative, selected with `use_retrieval_method("bm25")`. The application never selects it, and the keyword ranker remains the default.

- **Controlled inputs.** Both rankers receive the same candidate passages, after the price filter and any explicitly requested 10-K sections. They use the same tokeniser, stop words and query normalisation: fiscal-period phrases, section names and the issuer's name are removed. A test checks that BM25's tokens equal the keyword ranker's terms, so the comparison isolates the scoring function.
- **No tuned rules.** BM25 omits the overlap cutoff, the broad-topic restriction, the priority for attributed explanations and the phrase bonuses. Each of those encodes knowledge of past failures, and they would be evaluated separately as additions to BM25.
- **Formula.** Lucene's non-negative IDF `ln(1 + (N − n + 0.5)/(n + 0.5))`. Term frequency saturates with `k1 = 1.2`, and document length is normalised with `b = 0.75`. These are standard defaults, not tuned. The corpus statistics come from one filing's candidate passages, as in the keyword ranker. Query terms are de-duplicated.
- **Minimal match.** A passage with no query term scores zero and is excluded, as an inverted index would. There is no other threshold.
- **Determinism.** Scores are summed in sorted term order, and ties keep document order.
- **Own implementation.** The scorer is about 60 lines, checked in tests against the published formula. This avoids `rank-bm25`, whose Okapi variant floors negative IDF with an epsilon heuristic, and avoids changing the lockfile.

## Result on the development benchmark

`evals/results/retrieval-experiments/2026-12-08-bm25-comparison.json`, same plans (0 divergences), same 75 filing queries and same budget of four passages:

| Full 10-K filings, 51 queries | Keyword | BM25 |
| --- | ---: | ---: |
| Recall@1 | 0.784 | 0.549 |
| Recall@4 | 0.922 | 0.784 |
| MRR@4 | 0.845 | 0.657 |
| Annotated precision@4 | 0.265 | 0.211 |
| Negative cases returning passages (of 15) | 0 | 4 |

Across all 75 filing queries, BM25 improved 7 and regressed 20. Fourteen of the 20 regressions occur where the keyword ranker applied a tuned rule: 10 from the priority for attributed explanations and 4 from the broad-topic rule. Both research-holdout misses that the overlap cutoff caused were recovered, raising that set's recall@4 from 0.250 to 0.750. Ranking took about 1.3 ms per case with either method. Parsing the HTML takes about 370 ms and dominates.

## Consequences

- The keyword ranker stays in production. BM25 is not better on this benchmark, and the benchmark favours the ranker that was tuned on it.
- The overlap cutoff also works as abstention. Without it, BM25 returned passages for 4 of the 15 questions the filings cannot answer, and those reports were marked complete. Any ranker without a cutoff needs a separately evaluated relevance threshold before it could reach users.
- BM25 cannot bridge vocabulary gaps. The plan asks about "cash from operations", the filing says "operating cash flows", and the tokeniser has no stemming. This is the case for testing embeddings or hybrid retrieval.
- The deciding comparison is the independent holdout in `evals/proposed/independent-retrieval/`, run once after it is annotated and frozen.
