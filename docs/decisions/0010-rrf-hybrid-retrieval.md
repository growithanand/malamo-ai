# ADR 0010 · Reciprocal Rank Fusion of lexical and dense retrieval

## Context

On the development benchmark, dense retrieval answered three questions that neither lexical method answers (Home Depot Pro customers, Apple hardware categories, Costco warehouse and online sales), while both lexical methods answered two P&G questions that dense retrieval ranked fifth. The evidence was complementary, which is the case for fusion. [ADR 0009](0009-dense-embedding-retrieval.md)

## Decision

Add two evaluation-only hybrids, selected with `use_retrieval_method()`. The keyword ranker stays the production default. (H1 was later adopted for the adaptive investigation; see the update below.)

| | Components |
| --- | --- |
| H1 `hybrid_keyword_dense` | keyword (A) + dense |
| H2 `hybrid_bm25f_dense` | BM25 with rules and boosts (F) + dense |

- **Fusion.** Equal-weight Reciprocal Rank Fusion: a passage scores `sum(1 / (60 + rank))` over the components that rank it within their top 20, and the top four are returned. k = 60 is the value from Cormack, Clarke and Büttcher (2009); the weights, k and depth of 20 are initial experimental choices and were not tuned.
- **Components unchanged.** Each component runs exactly as it does alone, in a private trace, and only its ranking is read. The keyword ranker keeps its overlap cutoff, priority and topic rules, so it often contributes a single candidate (median 1). Dense retrieval keeps every candidate; no lexical filter is applied to it. No similarity threshold, evidence gate or reranker is used.
- **Identity and provenance.** Passages are fused by passage ID within one filing's extraction; duplicate IDs are refused. The original passage objects are returned, so sections, URLs and anchors are unchanged.
- **Ties.** Fused score, then the better rank in any component, then document order.
- **Attribution.** A passage outside both components' top 20 is recorded as `fusion_depth` and attributed to the ranking stage.
- **Cache only.** The experiment reads the vectors cached on December 9 with a zero request budget and a placeholder key; a missing vector stops the run. It made no API request (37,731 cache hits). `scripts/compare_hybrid.py` reruns the comparison from that cache.

## Result on the development benchmark

`evals/results/retrieval-experiments/2026-12-09-hybrid*.json`. Zero plan divergences in every pair; the runs reproduced the saved A, F and dense records first.

| Full 10-K filings, 51 queries | A | F | Dense | H1 | H2 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Recall@1 | 0.784 | 0.745 | 0.833 | 0.833 | 0.794 |
| Recall@4 | 0.922 | 0.941 | 0.922 | 0.961 | 0.961 |
| Micro recall@4 (of 59) | 0.932 | 0.949 | 0.932 | 0.966 | 0.966 |
| MRR@4 | 0.845 | 0.843 | 0.879 | 0.892 | 0.876 |
| Annotated precision@4 | 0.265 | 0.270 | 0.265 | 0.279 | 0.279 |
| Complete answerable cases, full filings (of 40) | 36 | 37 | 36 | 38 | 38 |
| Complete answerable cases, all (of 59) | 52 | 53 | 54 | 56 | 56 |
| Negatives returning passages (of 15) | 0 | 0 | 5 | 5 | 5 |

On the excerpt fixtures recall@4 is 0.875 for A and F and 0.958 for dense, H1 and H2.

- **Complementary recovery.** Both hybrids retrieve all three dense-only successes (Apple and Costco at rank 1, Home Depot at rank 3) and keep both lexical-only successes (P&G segments at rank 1, P&G net earnings at rank 1 in H1 and 2 in H2).
- **Remaining misses.** In both hybrids every required passage in a searched filing is in the top four. The three misses are in filings the plan never searched, a planning loss no ranker can fix.
- **Regressions.** A→H1: 10 improved, 1 regressed; F→H2: 8 improved, 1 regressed (Lowe's Pro, rank 1 to 2 in both). Against dense, each hybrid regresses 4 queries, all rank changes within the top four (Home Depot 1 to 3, NVIDIA 2 to 3, Cisco, Oracle, Visa 1 to 2); no evidence is lost.
- **H1 versus H2.** Equal recall; H1 ranks earlier (recall@1 0.833 vs 0.794). The keyword ranker's priority rule puts attributed explanations first, which RRF then rewards.
- **Candidates.** Median per search: 1 lexical and 20 dense candidates, 1 shared (mean 4.1 shared at depth 20, 1.4 within the top four). Of the four passages returned, on average 1.8 come from the lexical top four and 2.8 from the dense top four.
- **Latency.** Fusion itself takes 0.02 ms median (0.25 ms max). Ranking per case, with every vector cached, takes 22–23 ms median for the hybrids, dominated by reading cached vectors; dense alone is 21 ms and the lexical rankers 1.4–1.6 ms. A new question would add at least one live query embedding.

## Ranking versus answerability

The ranking gains and the negative-case behaviour are separate findings. Fusion improves where evidence ranks for answerable questions. It does nothing for abstention: dense retrieval always contributes candidates, so the hybrids return passages for the same 5 of 15 unanswerable questions as dense alone, and each of those reports carries the evidence status "complete". That status is not a reviewed answer, and the answers were not checked; it shows the risk of unsupported answers, not confirmed fabrications. The keyword ranker's overlap cutoff, which acts as abstention, no longer gates the output once dense candidates are fused.

## Limitations

- Development benchmark only. Every dataset informed the keyword ranker's rules, which A, F, H1 and H2 use.
- 75 filing queries: one full-filing query moves recall@4 by about two points. H1 and H2 differ from A by two full-filing queries.
- RRF parameters are untested alternatives; a different k or depth could change the ordering, and tuning them here would overfit.
- The frozen independent holdout was not evaluated.

## Consequences

- **H1 is the preferred experimental candidate.** On development data it matches H2's recall@4 (0.961) with earlier ranking (recall@1 0.833, MRR@4 0.892), retrieves every dense-only and lexical-only success, and builds on the production keyword ranker rather than a second lexical configuration. This is a development result: it has not been shown to be better on held-out data, and it is not production-ready.
- The keyword ranker stays in production. Fusion is the strongest configuration on development recall, but it cannot reach users without a separately evaluated abstention mechanism, which this experiment deliberately excluded.
- The next steps to evaluate are an abstention or evidence-sufficiency gate and, separately, the single approved run on the frozen holdout.

## Update: H1 in the adaptive investigation (December 9, 2026)

H1 now ranks passages for the adaptive investigation's `filing_search`, the live application path. [ADR 0013](0013-adaptive-research-agent.md)

- **Why the earlier blocker is addressed here.** In this path, retrieval no longer decides whether an answer is complete. Gemini judges whether the passages it reads answer the question. A disclosure or explanation counts as answered only when Gemini links a grounded finding to it, and Gemini says what the passages do not cover. Fixed-plan investigations and filing questions still treat any selected passage as complete, so they keep the keyword ranker.
- **Unchanged components.** H1 reuses the keyword ranker, `GeminiEmbedder`, `EmbeddingCache` and `rank_passages_hybrid` as evaluated: equal weights, k = 60, depth 20. No parameters were tuned.
- **Operations.** Vectors are cached by provider, model, dimensions, format and text (`MALAMO_EMBEDDING_CACHE_DIR` in the cloud). Batches go out with four workers. A search waits a bounded time for a cold filing, and an embedding failure or timeout falls back to keyword ranking. Gemini, the report notes and the trace all disclose the fallback.
- **Still unmeasured.** No live or held-out evaluation has compared H1 with keyword ranking inside the agent. The frozen holdout has not been used.
