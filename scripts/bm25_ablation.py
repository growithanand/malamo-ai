"""Ablate the keyword ranker's rules on top of BM25 on the development benchmark.

Every configuration runs once in this process on the same frozen filings,
annotations, local rule plans, tokeniser and evidence budget, with BM25 fixed at
k1=1.2 and b=0.75. Before comparing anything, the script checks that the
keyword run reproduces the saved retrieval baseline and that plain BM25
reproduces the recorded BM25 experiment.

Configurations:
  A  keyword                    the production lexical ranker
  B  bm25                       plain BM25
  C  bm25_rules                 BM25 + the keyword ranker's scale-free domain rules
  D  bm25_overlap               BM25 + the minimum word-overlap filter
  E  bm25_rules_overlap         BM25 + domain rules + overlap filter
  F  bm25_rules_overlap_boosts  E + the keyword ranker's additive boosts,
                                transferred unchanged (supplementary)

Examples:
  uv run --locked --offline python scripts/bm25_ablation.py
  uv run --locked --offline python scripts/bm25_ablation.py --record 2026-12-09-bm25-ablation
"""

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from malamo.evaluation import EvaluationError
from malamo.retrieval_compare import (
    RetrieverComparison,
    _complete,
    compare_retrievers,
)
from malamo.retrieval_eval import (
    DEVELOPMENT_SUITE,
    RetrievalReport,
    compare_reports,
    evaluate_retrieval,
)

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "evals" / "results" / "retrieval-baseline.json"
EXPERIMENTS = ROOT / "evals" / "results" / "retrieval-experiments"
RECORDED_BM25 = EXPERIMENTS / "2026-12-08-bm25.json"

CONFIGURATIONS = {
    "A": ("keyword", "Existing lexical baseline (production ranker)"),
    "B": ("bm25", "Plain BM25"),
    "C": ("bm25_rules", "BM25 with the existing scale-free domain rules"),
    "D": ("bm25_overlap", "BM25 with the existing minimum word-overlap filter"),
    "E": ("bm25_rules_overlap", "BM25 with domain rules and overlap filter"),
    "F": (
        "bm25_rules_overlap_boosts",
        "Supplementary: E plus the keyword ranker's additive boosts, unchanged "
        "and not calibrated to the BM25 scale",
    ),
}
# Each pair changes one thing, except where noted.
PAIRS = (
    ("A", "B", "Scoring function and every rule together (the earlier comparison)"),
    ("B", "C", "Domain rules, without the overlap filter"),
    ("B", "D", "Overlap filter, without domain rules"),
    ("C", "E", "Overlap filter, given domain rules"),
    ("D", "E", "Domain rules, given the overlap filter"),
    ("E", "F", "Additive boosts, given rules and filter"),
    ("A", "F", "Base scoring function only: binary IDF overlap versus BM25"),
)
SCOPES = ("full_filings", "full_filings_searched_only", "excerpt_fixtures", "all")
METRICS = (
    "recall_at_1",
    "recall_at_k",
    "micro_recall_at_k",
    "mrr_at_k",
    "precision_at_k",
    "complete_at_k",
)
DISCLOSURES = (
    "Both runs use the development benchmark. Every dataset informed earlier "
    "fixes to the keyword ranker, so it favours the keyword ranker and the rules "
    "transferred from it. It is not an unseen test.",
    "BM25 uses the standard parameters k1=1.2 and b=0.75 without tuning.",
    "All configurations receive identical candidate passages, tokens, stop words, "
    "query normalisation, plans and evidence budget. They differ only in the "
    "ranking options recorded as baseline_retriever and candidate_retriever.",
    "The keyword ranker's additive boosts were set against its own score scale "
    "(a sum of log1p(N/df) over matched terms). Transferred unchanged to BM25 "
    "they are not calibrated; configuration F measures that transfer, not a "
    "tuned combination.",
    "Annotated precision is a lower bound: unmarked passages can be relevant.",
    "Latency is wall-clock time from one sequential run on one machine.",
)


def summary(report: RetrievalReport) -> dict[str, object]:
    scopes = {}
    for scope in SCOPES:
        metrics = report.metrics[scope]
        scopes[scope] = {
            "filing_queries": metrics.filing_queries,
            "required_passages": metrics.expected_passages,
            "found": metrics.matched_passages,
            **{name: getattr(metrics, name) for name in METRICS},
        }
    return {
        "retriever": report.retriever,
        "fingerprint": report.implementation.fingerprint,
        "scopes": scopes,
        "complete_cases": {
            scope: comparison_free_completeness(report, scope)
            for scope in ("full_filings", "excerpt_fixtures", "all")
        },
        "negatives": report.negatives.model_dump(),
        "ranking_median_ms": report.latency.ranking_median_ms,
        "ranking_p95_ms": report.latency.ranking_p95_ms,
        "query_paths": report.query_paths,
    }


def comparison_free_completeness(report: RetrievalReport, scope: str) -> list[int]:
    corpus = {"full_filings": "full", "excerpt_fixtures": "excerpt"}.get(scope)
    cases = [
        case
        for case in report.cases
        if case.kind == "answerable" and (corpus is None or case.corpus == corpus)
    ]
    return [sum(_complete(case) for case in cases), len(cases)]


def pair_summary(comparison: RetrieverComparison) -> dict[str, object]:
    scope = next(item for item in comparison.scopes if item.scope == "full_filings")
    return {
        "plan_divergences": len(comparison.plan_divergences),
        "query_changes": comparison.query_changes,
        "full_filings": {name: getattr(scope, name).delta for name in METRICS},
    }


def _fmt(value: float | None) -> str:
    return "-" if value is None else f"{value:.3f}"


def render(configs: dict[str, dict], pairs: list[dict]) -> str:
    lines = ["# BM25 ablation on the development benchmark (k=4)", ""]
    for scope in ("full_filings", "excerpt_fixtures", "all"):
        lines += [
            f"## {scope}",
            "",
            "| Config | R@1 | R@4 | Micro R@4 | MRR@4 | P@4 | Complete queries "
            "| Complete cases | Negatives: passages returned / reported complete "
            "| Rank ms (median) |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for letter, item in configs.items():
            metrics = item["scopes"][scope]
            done, total = item["complete_cases"][scope]
            negatives = item["negatives"]
            lines.append(
                f"| {letter} {item['retriever']} | {_fmt(metrics['recall_at_1'])} | "
                f"{_fmt(metrics['recall_at_k'])} | {_fmt(metrics['micro_recall_at_k'])} | "
                f"{_fmt(metrics['mrr_at_k'])} | {_fmt(metrics['precision_at_k'])} | "
                f"{_fmt(metrics['complete_at_k'])} | {done}/{total} | "
                f"{negatives['returned_passages']} / {negatives['reported_complete']} "
                f"of {negatives['cases']} | {item['ranking_median_ms']} |"
            )
        lines.append("")
    lines += [
        "## Pairwise (full filings, candidate minus baseline)",
        "",
        "| Pair | Isolates | dR@1 | dR@4 | dMRR@4 | dP@4 | Improved | Regressed "
        "| Unchanged | Plan divergences |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for pair in pairs:
        deltas = pair["summary"]["full_filings"]
        changes = pair["summary"]["query_changes"]
        lines.append(
            f"| {pair['baseline']}->{pair['candidate']} | {pair['isolates']} | "
            f"{_fmt(deltas['recall_at_1'])} | {_fmt(deltas['recall_at_k'])} | "
            f"{_fmt(deltas['mrr_at_k'])} | {_fmt(deltas['precision_at_k'])} | "
            f"{changes.get('improved', 0)} | {changes.get('regressed', 0)} | "
            f"{changes.get('unchanged', 0)} | {pair['summary']['plan_divergences']} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--record",
        metavar="NAME",
        help=(
            "Save NAME.json (summary and pairwise comparisons) and one report per "
            "new configuration (NAME-C.json to NAME-F.json). A and B are already "
            "recorded and are checked, not saved again. Existing records are "
            "never replaced."
        ),
    )
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    targets: dict[str, Path] = {}
    if args.record:
        if Path(args.record).name != args.record or args.record.endswith(".json"):
            parser.error("--record takes a bare name such as 2026-12-09-bm25-ablation.")
        targets = {"summary": EXPERIMENTS / f"{args.record}.json"} | {
            letter: EXPERIMENTS / f"{args.record}-{letter}.json" for letter in "CDEF"
        }
        if existing := [path for path in targets.values() if path.exists()]:
            parser.error(f"Experiment records are immutable: {existing[0]} exists.")

    try:
        reports = {}
        for letter, (retriever, _) in CONFIGURATIONS.items():
            reports[letter] = evaluate_retrieval(
                ROOT, DEVELOPMENT_SUITE, label=f"ablation-{letter}", retriever=retriever
            )
            print(f"Ran {letter} ({retriever}).", file=sys.stderr)
        checks = {
            "A": RetrievalReport.model_validate_json(BASELINE.read_bytes()),
            "B": RetrievalReport.model_validate_json(RECORDED_BM25.read_bytes()),
        }
        for letter, saved in checks.items():
            if differences := compare_reports(reports[letter], saved):
                print(
                    f"Configuration {letter} no longer reproduces its saved record, "
                    "so the ablation would not be controlled:",
                    file=sys.stderr,
                )
                for line in differences:
                    print(f"- {line}", file=sys.stderr)
                return 2
        pairs = []
        for before, after, isolates in PAIRS:
            comparison = compare_retrievers(
                reports[before], reports[after], disclosures=DISCLOSURES
            )
            pairs.append(
                {
                    "baseline": before,
                    "candidate": after,
                    "isolates": isolates,
                    "summary": pair_summary(comparison),
                    "comparison": comparison.model_dump(mode="json"),
                }
            )
    except (EvaluationError, OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 2

    configs = {
        letter: {"description": CONFIGURATIONS[letter][1], **summary(report)}
        for letter, report in reports.items()
    }
    record = {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "experiment": "BM25 ablation of the keyword ranker's rules",
        "bm25": {"k1": 1.2, "b": 0.75},
        "k": reports["A"].k,
        "dataset_hashes": {
            item.name: item.cases_sha256 for item in reports["A"].datasets
        },
        "reproduced": {
            "A": str(BASELINE.relative_to(ROOT)).replace("\\", "/"),
            "B": str(RECORDED_BM25.relative_to(ROOT)).replace("\\", "/"),
        },
        "disclosures": list(DISCLOSURES),
        "configurations": configs,
        "pairs": pairs,
    }
    if targets:
        EXPERIMENTS.mkdir(parents=True, exist_ok=True)
        for letter in "CDEF":
            targets[letter].write_text(
                reports[letter].model_dump_json(indent=2) + "\n", encoding="utf-8"
            )
        targets["summary"].write_text(
            json.dumps(record, indent=2) + "\n", encoding="utf-8"
        )
    print(render(configs, pairs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
