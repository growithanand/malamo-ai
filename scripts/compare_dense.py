"""Plan, and only when approved run, the dense-retrieval development comparison.

Dense retrieval (Gemini embeddings, exact cosine similarity) is compared with
the keyword ranker (A) and BM25 with the keyword ranker's rules and boosts (F)
on the development benchmark, with identical plans, candidate passages and the
four-passage budget. The frozen independent holdout is never loaded.

Without --execute the script makes no network request. It runs the benchmark
with a planning embedder that goes through the real formatting, de-duplication,
caching and batching code but returns synthetic vectors, and reports how many
unique passages and queries a live run would embed, the estimated tokens,
requests and cost.

Examples:
  uv run --locked --offline python scripts/compare_dense.py
  uv run --locked --env-file .env python scripts/compare_dense.py --execute \\
      --max-requests 120 --max-tokens 2500000 --record 2026-12-10-dense
"""

import argparse
import hashlib
import json
import math
import os
import struct
import sys
import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from time import perf_counter

from malamo.embeddings import (
    CACHE_ENV,
    DEFAULT_BATCH_SIZE,
    DEFAULT_DIMENSIONS,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PRICE_PER_MILLION_TOKENS,
    EmbeddingBudget,
    EmbeddingCache,
    EmbeddingError,
    EmbeddingInput,
    EmbeddingKind,
    EmbeddingUsage,
    GeminiEmbedder,
    Vector,
    cosine,
    estimate_tokens,
    normalise,
    use_embedder,
)
from malamo.evaluation import EvaluationError
from malamo.filings import SECTION_LABELS, extract_passages
from malamo.questions import locate_annual_filings
from malamo.retrieval_compare import compare_retrievers, render_comparison
from malamo.retrieval_eval import (
    DEVELOPMENT_SUITE,
    RetrievalReport,
    compare_reports,
    evaluate_retrieval,
    load_suite,
)
from malamo.sec import FixtureSecSource

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "evals" / "results" / "retrieval-baseline.json"
EXPERIMENTS = ROOT / "evals" / "results" / "retrieval-experiments"
RECORDED_F = EXPERIMENTS / "2026-12-09-bm25-ablation-F.json"
DEFAULT_CACHE = ROOT / ".cache" / "embeddings"
DISCLOSURES = (
    "Development benchmark only. Every dataset informed the keyword ranker's "
    "rules, which configuration F also uses, so the comparison favours A and F.",
    "Dense retrieval uses hosted Gemini embeddings with exact cosine similarity, "
    "the same candidate passages as plain BM25 and no relevance threshold.",
    "All runs share plans, filings, extracted passages and the four-passage budget.",
    "Annotated precision is a lower bound: unmarked passages can be relevant.",
    "Ranking latency for dense retrieval includes embedding requests unless every "
    "vector came from the cache.",
)


class PlanningEmbedder(GeminiEmbedder):
    """Counts what a live run would send; returns synthetic unit vectors.

    Its provider name is part of every cache key, so a synthetic vector can
    never be read as a Gemini vector even if it shared a cache directory. The
    plan also only ever writes to a temporary directory.
    """

    provider = "planning-synthetic"

    def __init__(self, **options):
        super().__init__("planning-only", **options)
        self.planned: list[tuple[EmbeddingKind, str]] = []

    def _request(self, batch):
        kinds = {kind for kind, _ in batch}
        if len({self.format.task_type[kind] for kind in kinds}) != 1:
            return super()._request(batch)
        tokens = sum(estimate_tokens(text) for _, text in batch)
        if self.budget is not None:
            self.budget.take(tokens)
        self.planned.extend(batch)
        with self.usage._lock:
            self.usage.requests += 1
            self.usage.attempts += 1
            self.usage.inputs += len(batch)
            self.usage.estimated_tokens += tokens
        return [self._vector(text) for _, text in batch]

    def _vector(self, text: str) -> Vector:
        seed = hashlib.sha256(text.encode("utf-8")).digest()
        raw = (seed * math.ceil(self.dimensions * 2 / len(seed)))[: self.dimensions * 2]
        values = [v - 32767.5 for v in struct.unpack(f"<{self.dimensions}H", raw)]
        return normalise(values, self.dimensions)


def plan(batch_size: int, dimensions: int, model: str) -> dict[str, object]:
    with tempfile.TemporaryDirectory() as folder:
        embedder = PlanningEmbedder(
            model=model,
            dimensions=dimensions,
            batch_size=batch_size,
            cache=EmbeddingCache(Path(folder)),
        )
        with use_embedder(embedder):
            report = evaluate_retrieval(
                ROOT, DEVELOPMENT_SUITE, label="dense-plan", retriever="dense"
            )
    queries = [text for kind, text in embedder.planned if kind == "query"]
    documents = [text for kind, text in embedder.planned if kind == "document"]
    tokens = embedder.usage.estimated_tokens
    longest = max((estimate_tokens(text) for _, text in embedder.planned), default=0)
    return {
        "model": model,
        "dimensions": dimensions,
        "batch_size": batch_size,
        "filing_queries": report.metrics["all"].filing_queries,
        "unique_queries": len(queries),
        "unique_passages": len(documents),
        "characters": sum(len(text) for _, text in embedder.planned),
        "estimated_tokens": tokens,
        "longest_input_tokens": longest,
        "api_requests": embedder.usage.requests,
        "price_per_million_tokens": str(DEFAULT_PRICE_PER_MILLION_TOKENS),
        "estimated_cost_usd": str(
            (DEFAULT_PRICE_PER_MILLION_TOKENS * tokens / 1_000_000).quantize(
                Decimal("0.0001")
            )
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", default=DEFAULT_EMBEDDING_MODEL)
    parser.add_argument("--dimensions", type=int, default=DEFAULT_DIMENSIONS)
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Make live embedding requests. Requires both budgets and GEMINI_API_KEY.",
    )
    parser.add_argument("--max-requests", type=int, help="Hard cap on API requests.")
    parser.add_argument("--max-tokens", type=int, help="Hard cap on estimated tokens.")
    parser.add_argument(
        "--min-interval",
        type=float,
        default=1.0,
        help="Seconds between outbound attempts (default 1.0, at most 60 per minute).",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        help=f"Embedding cache. Defaults to ${CACHE_ENV}, then .cache/embeddings.",
    )
    parser.add_argument(
        "--record",
        metavar="NAME",
        help="Save NAME.json (dense report) and NAME-comparison.json. Never replaces records.",
    )
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    if not args.execute:
        if args.record:
            parser.error(
                "--record needs --execute; a plan is never recorded as a result."
            )
        try:
            estimate = plan(args.batch_size, args.dimensions, args.model)
        except (EvaluationError, EmbeddingError, OSError, ValueError) as exc:
            print(exc, file=sys.stderr)
            return 2
        print(json.dumps(estimate, indent=2))
        print(
            "No embedding request was made. Rerun with --execute and budgets to run.",
            file=sys.stderr,
        )
        return 0

    if args.max_requests is None or args.max_tokens is None:
        parser.error("--execute needs --max-requests and --max-tokens.")
    targets = []
    if args.record:
        if Path(args.record).name != args.record or args.record.endswith(".json"):
            parser.error("--record takes a bare name such as 2026-12-10-dense.")
        targets = [
            EXPERIMENTS / f"{args.record}.json",
            EXPERIMENTS / f"{args.record}-comparison.json",
        ]
        if existing := [path for path in targets if path.exists()]:
            parser.error(f"Experiment records are immutable: {existing[0]} exists.")
    cache = (
        EmbeddingCache(args.cache_dir)
        if args.cache_dir
        else EmbeddingCache.from_environment(DEFAULT_CACHE)
    )
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    budget = EmbeddingBudget(args.max_requests, args.max_tokens)
    usage = EmbeddingUsage()
    options = {
        "model": args.model,
        "dimensions": args.dimensions,
        "batch_size": args.batch_size,
        "budget": budget,
        "usage": usage,
        "min_interval_seconds": args.min_interval,
    }
    progress: dict[str, object] = {}
    try:
        # Offline checks first: a failure here spends nothing.
        keyword = evaluate_retrieval(
            ROOT, DEVELOPMENT_SUITE, label="A", retriever="keyword"
        )
        rules = evaluate_retrieval(
            ROOT, DEVELOPMENT_SUITE, label="F", retriever="bm25_rules_overlap_boosts"
        )
        for report, saved in ((keyword, BASELINE), (rules, RECORDED_F)):
            if differences := compare_reports(
                report, RetrievalReport.model_validate_json(saved.read_bytes())
            ):
                print(
                    f"{report.label} no longer reproduces {saved.name}:",
                    file=sys.stderr,
                )
                for line in differences:
                    print(f"- {line}", file=sys.stderr)
                return 2
        embedder = GeminiEmbedder(key, cache=cache, **options)
        progress["smoke"] = smoke_test(embedder, key, options)
        print(json.dumps({"smoke": progress["smoke"]}, indent=2), file=sys.stderr)
        started = perf_counter()
        with use_embedder(embedder):
            dense = evaluate_retrieval(
                ROOT, DEVELOPMENT_SUITE, label="dense", retriever="dense"
            )
        progress["cold_wall_seconds"] = round(perf_counter() - started, 2)
        # The warm run may not send anything: its budget is zero.
        warm_embedder = GeminiEmbedder(
            key,
            model=args.model,
            dimensions=args.dimensions,
            cache=cache,
            budget=EmbeddingBudget(0, 0),
        )
        started = perf_counter()
        with use_embedder(warm_embedder):
            warm = evaluate_retrieval(
                ROOT, DEVELOPMENT_SUITE, label="dense-warm", retriever="dense"
            )
        progress["warm_wall_seconds"] = round(perf_counter() - started, 2)
        progress["warm_cache_hits"] = warm_embedder.usage.cache_hits
        progress["warm_matches_cold"] = compare_reports(warm, dense) == []
        comparisons = {
            "A": compare_retrievers(keyword, dense, disclosures=DISCLOSURES),
            "F": compare_retrievers(rules, dense, disclosures=DISCLOSURES),
        }
    except (EvaluationError, EmbeddingError, OSError, ValueError) as exc:
        print(
            f"Stopped: {exc} The cache keeps every vector already received.",
            file=sys.stderr,
        )
        return 2
    finally:
        print(
            json.dumps({"embedding_usage": usage.snapshot(), **progress}, default=str),
            file=sys.stderr,
        )

    entries = list(cache.directory.rglob("*.json"))
    record = {
        "executed_on": date.today().isoformat(),
        "embedding": {
            "provider": embedder.provider,
            "model": embedder.model,
            "dimensions": embedder.dimensions,
            "format": embedder.format.version,
            "query_format": embedder.format.text("query", "{question}", None),
            "document_format": embedder.format.text(
                "document", "{passage}", "{section label}"
            ),
            "similarity": "exact cosine of unit vectors",
            "batch_size": args.batch_size,
            "min_interval_seconds": args.min_interval,
            "max_attempts": embedder.max_attempts,
            "timeout_seconds": embedder.timeout_seconds,
        },
        "budget": {
            "max_requests": args.max_requests,
            "max_tokens": args.max_tokens,
            "used_requests": budget.requests,
            "used_tokens": budget.tokens,
        },
        "usage": usage.snapshot(),
        "cache": {
            "entries": len(entries),
            "bytes": sum(p.stat().st_size for p in entries),
        },
        **progress,
        "latency": {
            "cold": dense.latency.model_dump(),
            "warm": warm.latency.model_dump(),
        },
        "against_A": comparisons["A"].model_dump(mode="json"),
        "against_F": comparisons["F"].model_dump(mode="json"),
    }
    if targets:
        EXPERIMENTS.mkdir(parents=True, exist_ok=True)
        targets[0].write_text(dense.model_dump_json(indent=2) + "\n", encoding="utf-8")
        targets[1].write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    for comparison in comparisons.values():
        print(render_comparison(comparison))
        print()
    print(
        json.dumps(
            {k: record[k] for k in ("budget", "usage", "cache", "latency")}, indent=2
        )
    )
    return 0


def smoke_inputs() -> list[EmbeddingInput]:
    """A development question and two passages exactly as the ranker embeds them."""
    for spec, _, cases in load_suite(ROOT):
        if spec.corpus != "full":
            continue
        for case, as_of in cases:
            if case.expect_no_passages:
                continue
            source = FixtureSecSource(ROOT / spec.fixtures)
            _, filings = locate_annual_filings(case.company, source, as_of, [])
            passages = [
                p
                for p in extract_passages(source.get_raw(filings[0].url))
                if p.section == "management_discussion"
            ][:2]
            if len(passages) == 2:
                return [EmbeddingInput("query", case.question)] + [
                    EmbeddingInput("document", p.text, SECTION_LABELS[p.section])
                    for p in passages
                ]
    raise EvaluationError("No development filing offers two MD&A passages.")


def smoke_test(embedder: GeminiEmbedder, key: str, options: dict) -> dict[str, object]:
    """Three live requests: separate vectors, order, and the cache round trip."""
    items = smoke_inputs()
    before = embedder.usage.requests
    first = embedder.embed(items)
    uncached = GeminiEmbedder(key, **options)
    reversed_ = uncached.embed(items[::-1])[::-1]
    single = uncached.embed(items[1:2])[0]
    reader = GeminiEmbedder(
        key,
        model=embedder.model,
        dimensions=embedder.dimensions,
        cache=embedder.cache,
        budget=EmbeddingBudget(0, 0),
    )
    cached = reader.embed(items)
    checks = {
        "dimensions": all(len(v) == embedder.dimensions for v in first),
        "distinct": max(cosine(first[a], first[b]) for a, b in ((0, 1), (0, 2), (1, 2)))
        < 0.999,
        "order_preserved": min(
            cosine(a, b) for a, b in zip(first, reversed_, strict=True)
        )
        > 0.999,
        "batch_equals_single": cosine(first[1], single) > 0.999,
        "cache_round_trip": cached == first and reader.usage.cache_hits == len(items),
    }
    result = {
        "requests": embedder.usage.requests - before,
        "similarities": {
            "query_passage_1": round(cosine(first[0], first[1]), 4),
            "query_passage_2": round(cosine(first[0], first[2]), 4),
            "passage_1_passage_2": round(cosine(first[1], first[2]), 4),
            "batch_vs_reordered_min": round(
                min(cosine(a, b) for a, b in zip(first, reversed_, strict=True)), 6
            ),
            "batch_vs_single": round(cosine(first[1], single), 6),
        },
        "checks": checks,
    }
    if not all(checks.values()):
        raise EmbeddingError(f"The live smoke test failed: {checks}.")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
