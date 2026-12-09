# ADR 0009 · Hosted dense embeddings as an experimental retriever

## Context

ADR 0008 showed that BM25 with the keyword ranker's rules is within noise of the keyword ranker, and that the remaining misses are vocabulary gaps: the question says "cash from operations", the filing says "operating cash flows". Dense embeddings are the standard test for that gap. MALAMO is deployed as a cloud service, so the retriever cannot depend on Ollama, a locally installed model, a GPU or a developer's computer. [ADR 0008](0008-bm25-ablation.md)

## Decision

Add dense retrieval (`src/malamo/embeddings.py`, `rank_passages_dense`) as an evaluation-only method, selected with `use_retrieval_method("dense")` plus `use_embedder(...)`. The application never selects it, and the keyword ranker stays the default.

- **Hosted provider.** `GeminiEmbedder` calls the Gemini embedding API through the existing `google-genai` SDK (3.6.1) and the existing server-side `GEMINI_API_KEY`. The key is sent in the `x-goog-api-key` header, never logged and never in error messages or `repr`. The `Embedder` protocol (provider, model, dimensions, `embed`) keeps the ranker independent of the provider.
- **Model and dimensions.** `gemini-embedding-2` at 768 dimensions (the model supports 128–3072; 768 is one of the recommended sizes). Both are configurable. Vectors are validated (count, length, finite values, non-zero norm) and normalised to unit length before exact cosine similarity, so reduced-dimension outputs do not need to arrive normalised.
- **Model-specific input formats.** `gemini-embedding-2` takes the retrieval task in the text: queries are `task: search result | query: {question}` and documents `title: {title} | text: {passage}`, with `title: none` when there is no title. The title is the passage's 10-K section label. `gemini-embedding-001` instead takes plain text with `task_type` `RETRIEVAL_QUERY` or `RETRIEVAL_DOCUMENT`. Each format has a version that is part of the cache key.
- **One vector per passage.** Passed a plain list of strings, the SDK merges them into one multi-part `Content`, which `gemini-embedding-2` embeds as a single aggregated vector. The provider always sends one `Content` per input, so `batchEmbedContents` receives one request item per passage, and it rejects any response whose embedding count differs from the input count. A test checks the request body the SDK actually sends.
- **Unchanged candidates.** Dense retrieval receives the same candidate passages as plain BM25: everything after the price filter, restricted only by explicitly requested sections. Passage IDs, URLs, anchors and sections are untouched; only the order changes. There is no relevance threshold.
- **Persistent cache.** Each vector is a file keyed by SHA-256 over provider, model, dimensions, input-format version, kind and the exact formatted text, written atomically so concurrent workers can share it. The location comes from `MALAMO_EMBEDDING_CACHE_DIR` (default `.cache/embeddings`, gitignored). Damaged entries are refetched.
- **Bounded requests.** At most 100 inputs per request (default 50), a 30-second timeout, up to three attempts with 1 s and 4 s back-off on HTTP 429, 500, 503, 504 or a timeout, no SDK-level retries, and an `EmbeddingBudget` that refuses a request before it is sent once a request or estimated-token cap would be exceeded.
- **Usage and cost.** `EmbeddingUsage` records requests, attempts, inputs, cache hits, estimated tokens (four characters per token unless the API reports a count) and estimated cost.

## Verification of the API

Checked on December 9, 2026 against Google's documentation via web search; the documentation pages themselves could not be fetched in this session.

- The query and document formats, the 128–3072 dimension range with 768 recommended, and the warning that `gemini-embedding-2` aggregates multiple inputs into one embedding come from the Gemini API embeddings guide and model page.
- Vertex AI lists `gemini-embedding-2` as generally available from April 22, 2026; an earlier `gemini-embedding-2-preview` ID also exists. The model ID is configurable.
- **Pricing:** USD 0.20 per million text input tokens on the standard paid tier, confirmed against Google's pricing page on December 9, 2026. Rate limits for the project's tier were not checked; the run paced requests at one per second.

## Benchmark preparation

`scripts/compare_dense.py` compares dense retrieval with keyword (A) and BM25 with rules, filter and boosts (F) on the development benchmark, with the same plans, passages and budget. It first checks that A and F reproduce their saved records. Without `--execute` it makes no request: a planning embedder runs the real formatting, de-duplication, caching and batching code with synthetic vectors and reports what a live run would send. `--execute` needs `--max-requests`, `--max-tokens` and `GEMINI_API_KEY`. The frozen independent holdout is never loaded.

## Consequences

- On development data, dense retrieval adds complementary evidence (three questions neither lexical method answers) and better early ranking (higher recall@1 and MRR@4). It has not shown overall superiority: recall@4 on full filings ties the keyword ranker and trails BM25 with rules, it loses two questions both lexical methods answer, and it has no abstention. It is not production-ready, and the keyword ranker stays the default.

- One live development run has been made (below). Any further live run needs its own approved budget.
- Dense retrieval has no abstention. Like plain BM25, it would need a separately evaluated threshold before answering unanswerable questions could be avoided.
- A cloud deployment needs a writable cache volume (or accepts re-embedding after restarts), the API key in its secret store, and request budgets sized to the provider's quota.
- Hybrid retrieval, reciprocal rank fusion, reranking and vector databases are out of scope for this step.

## Result on the development benchmark (December 9, 2026)

One approved live run, `evals/results/retrieval-experiments/2026-12-09-dense*.json`. Budget 150 requests and 1.2 million estimated tokens; used 128 requests (3 for the smoke test), no retries, 876,617 estimated and 671,563 reported input tokens, about USD 0.13 at the confirmed USD 0.20 per million. The cache holds 7,411 vectors (63 MB). The smoke test confirmed 768-dimensional, distinct vectors, identical vectors for reordered and single-item requests, and an exact cache round trip. A warm rerun from the cache, with a zero request budget, reproduced the cold results.

| Full 10-K filings, 51 queries | A keyword | F BM25 + rules | Dense |
| --- | ---: | ---: | ---: |
| Recall@1 | 0.784 | 0.745 | 0.833 |
| Recall@4 | 0.922 | 0.941 | 0.922 |
| MRR@4 | 0.845 | 0.843 | 0.879 |
| Annotated precision@4 | 0.265 | 0.270 | 0.265 |
| Negatives returning passages (of 15) | 0 | 0 | 5 |

On the excerpt fixtures, recall@4 is 0.875 for A and F and 0.958 for dense. Plans were identical (0 divergences). Against A, 9 queries improved and 3 regressed; against F, 10 and 3.

- **Recovered where both lexical methods fail:** Home Depot Pro customers, Apple hardware categories and Costco warehouse and online sales, all wording-mismatch questions in the holdout-style sets. NVIDIA's earlier export disclosure is found by dense and F but not A.
- **Lost against both:** two P&G questions in `investor-release`, where the annotated passage falls to rank 5 (the segment cross-reference and the net-earnings explanation). Lowe's Pro comparison drops from rank 1 to 3 but is still retrieved.
- **No abstention:** dense returned passages for 5 of the 15 unanswerable questions, and each of those reports was marked complete; neither lexical configuration returned any. "Marked complete" is the report's evidence status, not a reviewed answer. The final answers in those reports were not checked, so this shows the risk of an unsupported answer, not confirmed fabrications.
- **Latency:** with a cold cache, ranking took 1,033 ms median (8.7 s p95) per case including embedding requests; with a warm cache 42 ms median. The warm figure has every vector cached, the question's query embedding included, so a new question in production would add at least one live request. The lexical rankers take about 1.5 ms. Wall time was 227 s cold and 59 s warm for the suite.
- The development benchmark has no labelled terminology category; the wording-mismatch questions above are the closest evidence. The frozen independent holdout, which has such a category, was not evaluated.
