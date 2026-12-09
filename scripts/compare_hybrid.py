"""Compare Reciprocal Rank Fusion hybrids on the development benchmark.

Configurations, all on the same plans, filings, extracted passages and
four-passage budget:
  A      keyword                      production lexical ranker
  F      bm25_rules_overlap_boosts    BM25 with the keyword ranker's rules and boosts
  Dense  dense                        Gemini embeddings, exact cosine
  H1     hybrid_keyword_dense         RRF of A and Dense
  H2     hybrid_bm25f_dense           RRF of F and Dense

RRF uses equal weights, k = 60 and 20 candidates per retriever: initial
experimental choices, not tuned. Dense vectors come only from the existing
embedding cache. The embedder has a zero request budget and a placeholder key,
so no API request can be made; a missing vector stops the run.

Example:
  uv run --locked --offline python scripts/compare_hybrid.py --record 2026-12-09-hybrid
"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from statistics import median

from malamo.embeddings import (
    DEFAULT_DIMENSIONS,
    DEFAULT_EMBEDDING_MODEL,
    EmbeddingBudget,
    EmbeddingCache,
    EmbeddingError,
    GeminiEmbedder,
    use_embedder,
)
from malamo.evaluation import EvaluationError
from malamo.filings import FUSION_DEPTH, RRF_K, record_fusion
from malamo.retrieval_compare import _complete, compare_retrievers
from malamo.retrieval_eval import (
    DEVELOPMENT_SUITE,
    RetrievalReport,
    compare_reports,
    evaluate_retrieval,
)

ROOT = Path(__file__).resolve().parents[1]
EXPERIMENTS = ROOT / "evals" / "results" / "retrieval-experiments"
DEFAULT_CACHE = ROOT / ".cache" / "embeddings"
CONFIGURATIONS = {
    "A": ("keyword", ROOT / "evals/results/retrieval-baseline.json"),
    "F": ("bm25_rules_overlap_boosts", EXPERIMENTS / "2026-12-09-bm25-ablation-F.json"),
    "Dense": ("dense", EXPERIMENTS / "2026-12-09-dense.json"),
    "H1": ("hybrid_keyword_dense", None),
    "H2": ("hybrid_bm25f_dense", None),
}
PAIRS = (
    ("A", "H1"),
    ("Dense", "H1"),
    ("F", "H2"),
    ("Dense", "H2"),
    ("H1", "H2"),
    ("A", "Dense"),
    ("F", "Dense"),
)
# Queries that only dense, or only the lexical methods, answered in the dense run.
WATCHED = {
    "dense_only": (
        ("full-filing-holdout", "home-depot-pro-customers-at-cutoff"),
        ("research-holdout", "apple-hardware-categories"),
        ("research-holdout", "costco-warehouse-and-online-sales-at-cutoff"),
    ),
    "lexical_only": (
        ("investor-release", "pg-reportable-segments"),
        ("investor-release", "pg-net-earnings-explanation"),
    ),
}
SCOPES = ("full_filings", "full_filings_searched_only", "excerpt_fixtures", "all")
METRICS = (
    "recall_at_1",
    "recall_at_k",
    "micro_recall_at_k",
    "mrr_at_k",
    "mrr_full",
    "precision_at_k",
    "hit_rate_at_k",
    "complete_at_k",
)
DISCLOSURES = (
    "Development benchmark only. Every dataset informed the keyword ranker's rules, "
    "which A, F, H1 and H2 use, so the comparison favours them.",
    f"RRF uses equal weights, k={RRF_K} and {FUSION_DEPTH} candidates per retriever: "
    "initial experimental choices, not tuned on this benchmark.",
    "Each component keeps its own candidate selection; no lexical filter is applied "
    "to dense candidates and no similarity threshold, evidence gate or reranker is used.",
    "Dense vectors come only from the cache written on 2026-12-09; no API request was made.",
    "Annotated precision is a lower bound: unmarked passages can be relevant.",
)


def watched(report: RetrievalReport) -> dict[str, list[dict[str, object]]]:
    out = {}
    for group, keys in WATCHED.items():
        rows = []
        for dataset, case_id in keys:
            case = next(
                c
                for c in report.cases
                if c.dataset == dataset and c.case_id.startswith(case_id)
            )
            rows.append(
                {
                    "case": f"{dataset}:{case.case_id}",
                    "matched": sum(q.matched for q in case.filing_queries),
                    "expected": sum(q.expected for q in case.filing_queries),
                    "best_ranks": [o.best_rank for o in case.expected],
                    "stages": [o.stage for o in case.expected],
                }
            )
        out[group] = rows
    return out


def negatives(report: RetrievalReport) -> dict[str, object]:
    cases = [c for c in report.cases if c.kind == "negative"]
    returned = [c for c in cases if c.negative and c.negative.retrieved_passages]
    return {
        "cases": len(cases),
        "searched": report.negatives.searched,
        "returned_passages": len(returned),
        "sent_to_summary": sum(1 for c in returned if c.negative.summary_passages),
        "report_status_complete": sum(
            1 for c in returned if c.report_status == "complete"
        ),
        "case_ids": [f"{c.dataset}:{c.case_id}" for c in returned],
    }


def summary(report: RetrievalReport) -> dict[str, object]:
    answerable = [c for c in report.cases if c.kind == "answerable"]
    return {
        "retriever": report.retriever,
        "metrics": {
            scope: {
                "filing_queries": report.metrics[scope].filing_queries,
                **{m: getattr(report.metrics[scope], m) for m in METRICS},
            }
            for scope in SCOPES
        },
        "complete_cases": {
            corpus: [
                sum(
                    _complete(c)
                    for c in answerable
                    if corpus == "all" or c.corpus == corpus
                ),
                sum(1 for c in answerable if corpus == "all" or c.corpus == corpus),
            ]
            for corpus in ("full", "excerpt", "all")
        },
        "negatives": negatives(report),
        "latency": report.latency.model_dump(),
        "watched": watched(report),
    }


def fusion_summary(log: list[dict[str, object]]) -> dict[str, object]:
    if not log:
        return {}
    return {
        "searches": len(log),
        "candidates_median": [median(e["candidates"][i] for e in log) for i in (0, 1)],
        "overlap_at_depth_median": median(e["overlap_at_depth"] for e in log),
        "overlap_at_depth_mean": round(
            sum(e["overlap_at_depth"] for e in log) / len(log), 2
        ),
        "overlap_at_4_mean": round(sum(e["overlap_at_4"] for e in log) / len(log), 2),
        "selected_from_lexical_top4_mean": round(
            sum(e["selected_from"][0] for e in log) / len(log), 2
        ),
        "selected_from_dense_top4_mean": round(
            sum(e["selected_from"][1] for e in log) / len(log), 2
        ),
        "fused_candidates_median": median(e["fused"] for e in log),
        "fusion_ms_median": round(median(e["fusion_ns"] for e in log) / 1e6, 4),
        "fusion_ms_max": round(max(e["fusion_ns"] for e in log) / 1e6, 4),
        "component_ms_median": [
            round(median(e["component_ns"][i] for e in log) / 1e6, 3) for i in (0, 1)
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--record", metavar="NAME")
    parser.add_argument("--cache-dir", type=Path, default=None)
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    targets = {}
    if args.record:
        if Path(args.record).name != args.record or args.record.endswith(".json"):
            parser.error("--record takes a bare name such as 2026-12-09-hybrid.")
        targets = {"summary": EXPERIMENTS / f"{args.record}.json"} | {
            name: EXPERIMENTS / f"{args.record}-{name}.json" for name in ("H1", "H2")
        }
        if existing := [path for path in targets.values() if path.exists()]:
            parser.error(f"Experiment records are immutable: {existing[0]} exists.")
    cache = (
        EmbeddingCache(args.cache_dir)
        if args.cache_dir
        else EmbeddingCache.from_environment(DEFAULT_CACHE)
    )
    if not cache.directory.is_dir():
        print(f"Stopped: no embedding cache at {cache.directory}.", file=sys.stderr)
        return 2
    # A zero budget means any cache miss raises before a request is built.
    embedder = GeminiEmbedder(
        "cache-only-no-requests",
        model=DEFAULT_EMBEDDING_MODEL,
        dimensions=DEFAULT_DIMENSIONS,
        cache=cache,
        budget=EmbeddingBudget(0, 0),
    )
    reports: dict[str, RetrievalReport] = {}
    logs: dict[str, list] = {}
    try:
        for name, (retriever, saved) in CONFIGURATIONS.items():
            with use_embedder(embedder), record_fusion() as log:
                reports[name] = evaluate_retrieval(
                    ROOT, DEVELOPMENT_SUITE, label=name, retriever=retriever
                )
            logs[name] = log
            print(f"Ran {name} ({retriever}).", file=sys.stderr)
            if saved is not None and (
                differences := compare_reports(
                    reports[name],
                    RetrievalReport.model_validate_json(saved.read_bytes()),
                )
            ):
                print(f"{name} no longer reproduces {saved.name}:", file=sys.stderr)
                for line in differences:
                    print(f"- {line}", file=sys.stderr)
                return 2
        pairs = [
            {
                "baseline": before,
                "candidate": after,
                "comparison": compare_retrievers(
                    reports[before], reports[after], disclosures=DISCLOSURES
                ).model_dump(mode="json"),
            }
            for before, after in PAIRS
        ]
    except EmbeddingError as exc:
        print(
            f"Stopped: a required embedding is missing from the cache ({exc}). "
            "No request was made.",
            file=sys.stderr,
        )
        return 2
    except (EvaluationError, OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 2
    if embedder.usage.requests or embedder.usage.attempts:
        print("Stopped: an embedding request was attempted.", file=sys.stderr)
        return 2
    record = {
        "schema_version": 1,
        "executed_on": date.today().isoformat(),
        "experiment": "Reciprocal Rank Fusion hybrids on the development benchmark",
        "fusion": {
            "method": "reciprocal rank fusion, equal weights",
            "k": RRF_K,
            "depth_per_retriever": FUSION_DEPTH,
            "final_budget": reports["A"].k,
            "tie_break": "fused score, then best component rank, then document order",
            "identity": "passage ID within one filing's extraction",
            "tuned": False,
        },
        "embedding_cache": {
            "model": embedder.model,
            "dimensions": embedder.dimensions,
            "format": embedder.format.version,
            "requests": embedder.usage.requests,
            "cache_hits": embedder.usage.cache_hits,
        },
        "disclosures": list(DISCLOSURES),
        "configurations": {name: summary(report) for name, report in reports.items()},
        "fusion_diagnostics": {
            name: fusion_summary(logs[name]) for name in ("H1", "H2")
        },
        "pairs": pairs,
    }
    if targets:
        EXPERIMENTS.mkdir(parents=True, exist_ok=True)
        for name in ("H1", "H2"):
            targets[name].write_text(
                reports[name].model_dump_json(indent=2) + "\n", encoding="utf-8"
            )
        targets["summary"].write_text(
            json.dumps(record, indent=2) + "\n", encoding="utf-8"
        )
    print(
        json.dumps(
            {
                "configurations": {
                    n: {
                        "full": c["metrics"]["full_filings"],
                        "excerpt": c["metrics"]["excerpt_fixtures"]["recall_at_k"],
                        "complete": c["complete_cases"],
                        "negatives": c["negatives"],
                        "watched": c["watched"],
                        "ranking_ms": [
                            c["latency"]["ranking_median_ms"],
                            c["latency"]["ranking_p95_ms"],
                        ],
                    }
                    for n, c in record["configurations"].items()
                },
                "fusion": record["fusion_diagnostics"],
                "cache": record["embedding_cache"],
                "pairs": [
                    {
                        "pair": f"{p['baseline']}->{p['candidate']}",
                        "divergences": len(p["comparison"]["plan_divergences"]),
                        "changes": p["comparison"]["query_changes"],
                    }
                    for p in pairs
                ],
            },
            indent=1,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
