# ADR 0008 · Ablating the keyword ranker's rules on BM25

## Context

ADR 0007 found that plain BM25 trails the keyword ranker on the development benchmark (recall@4 0.784 vs 0.922 on full filings), and that most of BM25's regressions occur where the keyword ranker applies a tuned rule. That comparison changed the scoring function and removed every rule at once, so it could not say which component accounts for the gap. [ADR 0007](0007-bm25-retrieval.md)

## Decision

Add the keyword ranker's own rules back to BM25 one component at a time, as evaluation-only configurations selected with `use_retrieval_method()`. The production default stays `keyword`, and nothing in the application selects a BM25 configuration.

| | Configuration | Retriever |
| --- | --- | --- |
| A | Existing lexical baseline | `keyword` |
| B | Plain BM25 | `bm25` |
| C | BM25 + domain rules | `bm25_rules` |
| D | BM25 + overlap filter | `bm25_overlap` |
| E | BM25 + domain rules + overlap filter | `bm25_rules_overlap` |
| F | E + additive boosts, unchanged (supplementary) | `bm25_rules_overlap_boosts` |

**Controlled.** BM25 stays at `k1 = 1.2`, `b = 0.75`. Queries, plans, extracted passages, tokeniser, filing scope and the four-passage budget are unchanged. The rules come from the same code as the keyword ranker: `_plan_query`, `_added_terms` and `_adjust` were extracted from it without reordering any arithmetic, and the keyword run still reproduces the saved baseline exactly. With every option off, the BM25 ranker reproduces the recorded plain-BM25 experiment.

**Rule classes.** The keyword ranker's rules fall into three classes. Only the first two transfer to BM25 without calibration.

| Class | Rules | In |
| --- | --- | --- |
| Candidate selection and ordering (scale-free) | Broad-topic restriction to Item 1 or 1A; priority for `preferred` attributed explanations, which rank first and survive a non-positive score | C, E, F |
| Query and term rules (scale-free) | Financing questions add `fund`/`financ` to the query and to passages that mention financing; cash-source wording adds `source`; topic questions drop broad words such as "business" | C, E, F |
| Overlap filter (scale-free) | A passage must share at least half the query terms, and at least two (two at most when sections are restricted). With the domain rules it keeps the keyword ranker's waivers for priority passages and topic questions; alone it has none | D, E, F |
| Additive score adjustments (scale-dependent) | +2 per funding source, +5 for a percentage on a percentage question, +4 for introduced features on a capability comparison, +1 plus topic-word count on topic questions, +4 business overview, −4 risk-factor summary, −3 "additional information" | F only |

**Scale difference.** The keyword ranker's score is a sum of `log1p(N/df)` over the distinct matched terms, about 0.7 to 6 per term with no term-frequency or length effect. The boosts were set against that scale. A BM25 term contributes `idf × tf(k1 + 1) / (tf + k1(1 − b + b·len/avglen))`, between 0 and 2.2 times its IDF depending on repetition and passage length. A fixed +5 is therefore worth a different number of matched terms under each scorer, and differently for long and short passages. F transfers the constants unchanged to measure that transfer, not to claim a calibrated combination. The topic rule is coupled across classes: it drops broad words from the query (scale-free) and relies on a boost (scale-dependent) to score passages. For "What does Apple do?" the BM25 query is then empty, so nothing scores above zero in C or E.

**Added terms as tokens.** BM25 needs term frequencies, so each term the keyword ranker credits to a passage (`fund`, `financ`, `source`) is appended once when the passage lacks it. That lengthens a passage by at most two tokens.

## Result on the development benchmark

`evals/results/retrieval-experiments/2026-12-09-bm25-ablation.json`. Same 75 filing queries; 0 plan divergences and identical query paths in every pair, so no retries or planning changes intervene.

| Full 10-K filings, 51 queries | A | B | C | D | E | F |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Recall@1 | 0.784 | 0.549 | 0.686 | 0.549 | 0.706 | 0.745 |
| Recall@4 | 0.922 | 0.784 | 0.922 | 0.745 | 0.922 | 0.941 |
| Micro recall@4 (of 59) | 0.932 | 0.763 | 0.932 | 0.729 | 0.932 | 0.949 |
| MRR@4 | 0.845 | 0.657 | 0.801 | 0.637 | 0.810 | 0.843 |
| Annotated precision@4 | 0.265 | 0.211 | 0.265 | 0.201 | 0.265 | 0.270 |
| Complete cases (of 40) | 36 | 29 | 36 | 28 | 36 | 37 |
| Negatives returning passages (of 15) | 0 | 4 | 4 | 0 | 0 | 0 |

On the excerpt fixtures (24 queries), recall@4 is 0.875, 0.792, 0.792, 0.625, 0.708 and 0.875 for A to F. Median ranking time is 1.4–1.5 ms per case in every configuration, from one sequential run.

| Pair (all 75 queries) | Isolates | Improved | Regressed |
| --- | --- | ---: | ---: |
| A→B | Scoring function and every rule together | 7 | 20 |
| B→C | Domain rules | 10 | 0 |
| B→D | Overlap filter alone | 1 | 6 |
| C→E | Overlap filter, given domain rules | 1 | 2 |
| D→E | Domain rules, given the filter | 13 | 0 |
| E→F | Additive boosts | 6 | 0 |
| A→F | Base scoring function only | 5 | 5 |

- **Domain rules close the recall gap.** All ten B→C improvements are questions about what drove a metric (operating cash flow, operating income, revenue, margin), whose annotated passage moves to rank 1 or 2. This matches the ten regressions ADR 0007 traced to priority for attributed explanations. Recall@4 on full filings rises from 0.784 to 0.922, equal to the keyword ranker. No query regresses.
- **The overlap filter is abstention, not ranking.** Alone it costs six queries, including broad-topic and cash-source questions that its waivers and query rules normally protect. With the domain rules it costs two (Apple hardware categories and Costco warehouse and online sales, both research-holdout cases with many query terms) and gains one. In both cases it removes passages from all four negatives that BM25 otherwise answered and reported complete.
- **The boosts help even untuned.** E→F recovers four broad business questions whose BM25 query is empty after broad words are dropped, and moves Adobe Firefly to rank 1 through the capability bonus.
- **The base scorer is roughly neutral.** With every rule present (A→F), five queries improve and five regress, all rank swaps within the top four except one NVIDIA export passage that BM25 finds. Recall@4 is 0.941 vs 0.922, recall@1 0.745 vs 0.784, MRR@4 0.843 vs 0.845.

## What each comparison isolates, and what remains confounded

- B→C and D→E isolate the domain rules; B→D and C→E isolate the filter. The two estimates for each component differ (10 vs 13 improvements; 6 vs 2 regressions), so the components interact: the filter's waivers belong to the domain rules.
- E→F isolates the boosts, but only at the keyword ranker's constants. A different scale factor could help or hurt more; that would be tuning and was not tried.
- A→F isolates the base scoring function only approximately. Term credits enter BM25 as tokens rather than set members, and the boosts are uncalibrated.
- The topic rule cannot be split cleanly: dropping broad words without the topic boost leaves BM25 nothing to score, so C and E understate the topic rule and F credits its whole effect to the boosts.
- The development benchmark informed every one of these rules, so it favours any configuration that includes them. These results say where the keyword ranker's advantage comes from on this benchmark; they do not show that the rules generalise.
- 75 queries and 15 negatives give wide intervals: one full-filing query moves recall@4 by about two points.
- Latency comes from one sequential run on one machine.

## Consequences

- The keyword ranker stays in production. On this benchmark BM25 with the same rules (F) scores within noise of it, so a scorer change alone is not justified.
- The gap reported in ADR 0007 comes from the rules, not the scoring function. The rules most worth testing on unseen data are priority for attributed explanations and the overlap filter as abstention.
- A ranker without the overlap filter still needs a separately evaluated abstention threshold.
- The frozen independent holdout (`evals/proposed/independent-retrieval/`) was not loaded or evaluated. Choosing configurations for its single run is a separate, approved step.
