# ADR 0006 · Retrieval evaluation

## Decision

Measure the filing search separately from planning and answer writing. Run the production investigation path offline with the local rule planner and no model calls. While a benchmark runs, the ranker and filing review record optional diagnostics in a context variable: the extracted passages, the passages left after the price and section filters, each query attempt with its full ranking and excluded passages, and the final selection. Without an active recorder, the search returns the same passages and stores nothing.

Score each search of an annotated filing as one filing query. Report recall@4, annotated precision@4, MRR@4, and MRR over the full ranking, averaged over filing queries, with micro recall alongside. Attribute every expected passage to the first stage that lost it: not searched, extraction, pre-filtering, the word-overlap cutoff, ranking, or downstream evidence selection. Record line-ending-normalised hashes of the case files, fixture manifests, and retrieval source files, plus an implementation fingerprint over the source hashes. Do not store a commit hash, which a committed report cannot contain for its own commit. Keep the first run as an immutable experiment record and keep a separate current baseline for the CI check.

## Consequences

A change to retrieval must beat the lexical baseline on the same frozen filings and annotations. The CI check fails when any metric or per-passage stage changes, so an intended improvement requires a refreshed baseline in the same change. The existing datasets remain a development benchmark. A comparison of retrieval methods needs a new held-out set whose questions and annotations are written before any run.
