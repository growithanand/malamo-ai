# BM25 in MALAMO: how it works and what the experiment showed

This note explains the retrieval experiment behind [ADR 0007](decisions/0007-bm25-retrieval.md): what BM25 does, how it differs from MALAMO's keyword ranker, what the measurements show and what to try next.

## The retrieval problem

A 10-K yields roughly 500 to 2,000 passages from Items 1, 1A and 7. For each filing search, MALAMO keeps the four passages that best answer the question, and only those reach the cited answer. A missing passage cannot be cited, and an irrelevant passage can produce a wrong answer, so retrieval sets the ceiling on answer quality.

## Two lexical rankers

Both rankers treat text as a bag of normalised words. Text is lower-cased, split into words of at least three letters or digits, stop words are removed and a final "s" is dropped from longer words. Both weight a word by how rare it is in the filing.

| | Keyword ranker (production) | BM25 (experimental) |
| --- | --- | --- |
| Term weight | `ln(1 + N / df)` for each query word present | IDF × saturated term frequency |
| Repeated words | Ignored: presence only | Count, with diminishing returns set by `k1` |
| Passage length | Ignored | Long passages are discounted, controlled by `b` |
| Eligibility | Must share at least half the query words, and at least two | Must share at least one word |
| Tuned rules | Broad-topic routing, priority for management explanations, phrase bonuses and penalties | None |

The BM25 score of passage `d` for query `q`:

```
score(d, q) = Σ over t in q:  idf(t) · tf(t,d) · (k1 + 1) / (tf(t,d) + k1 · (1 − b + b · |d| / avgdl))
idf(t)      = ln(1 + (N − n(t) + 0.5) / (n(t) + 0.5))
```

- **IDF.** A word in few passages is more informative. This form stays positive even for a word in every passage. The original Robertson–Spärck Jones form turns negative there, and some libraries patch that with a floor.
- **Saturation (`k1 = 1.2`).** The fifth mention of "tariff" adds less than the first. With `k1 = 0`, only presence counts.
- **Length normalisation (`b = 0.75`).** A long passage mentions many words by chance, so its term frequencies are discounted relative to the average length. With `b = 0`, length is ignored.

These are the standard defaults and were not tuned. Tuning them on the development benchmark is possible, but it would favour that benchmark again.

## Making the comparison fair

A comparison only means something if a single variable changes. Here:

- **Same candidates.** The price filter and explicitly requested sections run before either ranker.
- **Same words.** Both use the same tokeniser and query normalisation, and a test enforces the parity.
- **Same plans.** The local rule planner produces identical tool sequences and filing searches. The comparison counts *plan divergences* and found none.
- **Same scoring and budget.** Both are scored against the same frozen filings and annotations, with four passages each.
- **Integrity checks.** The comparison script refuses to run unless the keyword run reproduces the saved baseline. Experiment records are write-once and pinned by hash in tests.

Planner failures are kept apart from ranking failures. Two filing queries were never searched, and they count against both rankers equally. The `full_filings_searched_only` scope removes them.

## Results

| Full 10-K filings (51 filing queries) | Keyword | BM25 |
| --- | ---: | ---: |
| Recall@1 | 0.784 | 0.549 |
| Recall@4 | 0.922 | 0.784 |
| Micro recall@4 | 0.932 | 0.763 |
| MRR@4 | 0.845 | 0.657 |
| Annotated precision@4 | 0.265 | 0.211 |

On the development benchmark, BM25 is worse: 7 filing queries improved and 20 regressed. The reasons matter more than the totals:

| Mechanism | Queries | What it shows |
| --- | ---: | --- |
| Keyword ranker gave priority to a sentence where management attributes a metric change | 10 regressed | A domain rule encodes "explanations live in sentences like *increased … primarily due to*". BM25 has no such notion. |
| Keyword ranker's broad-topic rule ("What does Apple sell?") | 4 regressed | The question's only content word, *sell*, is absent from the answer passage. Pure lexical matching cannot recover it. |
| Other ordering differences | 6 regressed, 5 improved | BM25's length and frequency weighting reorders close candidates. |
| Overlap cutoff removed | 2 improved | Both are failures in the earliest holdout, raising recall@4 there from 0.250 to 0.750. |

**Abstention.** The keyword ranker returned nothing for all 15 questions the filings cannot answer. BM25 returned passages for 4 of them, and the reports were marked complete. The overlap cutoff was doing two jobs, filtering for relevance and deciding when to abstain, and removing it exposes the second.

**Latency.** Ranking takes about 1.3 ms per case with either method. Parsing the filing HTML takes about 370 ms and dominates, so the choice of ranker does not matter for speed. Wall-clock totals varied by up to about 50% at p95 between two runs of identical code, so treat case latency as noise.

## What this does and does not show

- It shows that most of the keyword ranker's advantage on this benchmark comes from rules written against the same cases. Pure BM25 recovers exactly the cases those rules broke.
- It does not show which ranker generalises better. Every development dataset influenced the keyword rules. That question needs the independent holdout in `evals/proposed/independent-retrieval/`, annotated and frozen before any run.
- The samples are small: 75 filing queries, and 4 to 20 per dataset. One query moves a per-dataset score by 5 to 25 points.

## Next steps

Each step gets its own experiment, compared on the same frozen inputs:

1. **BM25 plus the domain priors as an ablation.** Add the attributed-explanation priority and broad-topic routing to BM25. This measures what the rules contribute separately from the scoring function.
2. **Abstention threshold.** Calibrate a minimum BM25 score, or a score ratio relative to the best passage, on the development negatives. Report the trade-off between recall and false completions.
3. **Dense retrieval.** Embed passages with a small local model, cache the vectors by passage hash so CI stays offline, and rank by cosine similarity. This targets vocabulary mismatch such as "cash from operations" vs "operating cash flows".
4. **Hybrid retrieval.** Merge the BM25 and dense rankings with reciprocal rank fusion, `score = Σ 1/(60 + rank)`. RRF needs no score calibration between methods. Exact financial terms such as "free cash flow" or "401(k)" stay strong through BM25, while paraphrases are found through embeddings.
5. **Reranking.** Re-score the top 20 to 50 candidates with a cross-encoder. This is the most accurate option and the most expensive, so measure the added latency against the 370 ms parse.

## Questions to prepare for

- **Why not just switch to BM25?** It scored lower on the benchmark we have, and it removes abstention. We keep the production ranker until a held-out set justifies a change.
- **Doesn't the keyword ranker win, then?** On cases it was tuned on, yes. Its holdout scores of 0.250 and 0.625 against near-1.0 on development sets point to overfitting. The independent set will settle it.
- **Why write BM25 yourself?** It is about 60 lines, verified against the formula. It avoids a library's negative-IDF patch and a lockfile change. Production systems would use an inverted index such as Lucene or Tantivy, which uses the same scoring.
- **Why are the IDF statistics per filing?** The ranker chooses passages within one filing. Statistics computed over many companies would make generic 10-K wording look rarer than it is inside any single filing.
- **Why is precision so low?** Most questions mark one or two relevant passages and the budget is four, so 0.25 to 0.5 is the ceiling. Unmarked passages may also be relevant, which makes it a lower bound that is mainly useful for comparing rankers on the same cases.
