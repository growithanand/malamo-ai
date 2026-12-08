"""Compare the keyword ranker with BM25 on the development benchmark.

Both retrievers run in this process on the same frozen filings, annotations,
local rule plans and evidence budget. Before it compares anything, the script
checks that the keyword run still reproduces the saved retrieval baseline.

Examples:
  uv run --locked --offline python scripts/compare_retrievers.py
  uv run --locked --offline python scripts/compare_retrievers.py \
      --record 2026-12-08-bm25
"""

import argparse
import sys
from pathlib import Path

from malamo.evaluation import EvaluationError
from malamo.retrieval_compare import compare_retrievers, render_comparison
from malamo.retrieval_eval import (
    DEVELOPMENT_SUITE,
    RetrievalReport,
    compare_reports,
    evaluate_retrieval,
)

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "evals" / "results" / "retrieval-baseline.json"
EXPERIMENTS = ROOT / "evals" / "results" / "retrieval-experiments"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--record",
        metavar="NAME",
        help=(
            "Save NAME.json (the BM25 report) and NAME-comparison.json in the "
            "experiment folder. Existing records are never replaced."
        ),
    )
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown")
    args = parser.parse_args(argv)
    # Questions quote filings with typographic punctuation; Windows consoles
    # default to a legacy code page.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    targets = []
    if args.record:
        if Path(args.record).name != args.record or args.record.endswith(".json"):
            parser.error("--record takes a bare name such as 2026-12-08-bm25.")
        targets = [
            EXPERIMENTS / f"{args.record}.json",
            EXPERIMENTS / f"{args.record}-comparison.json",
        ]
        if existing := [path for path in targets if path.exists()]:
            parser.error(f"Experiment records are immutable: {existing[0]} exists.")

    try:
        keyword = evaluate_retrieval(
            ROOT, DEVELOPMENT_SUITE, label="keyword", retriever="keyword"
        )
        saved = RetrievalReport.model_validate_json(BASELINE.read_bytes())
        if differences := compare_reports(keyword, saved):
            print(
                "The keyword run no longer reproduces the saved baseline, so the "
                "comparison would not be controlled:",
                file=sys.stderr,
            )
            for line in differences:
                print(f"- {line}", file=sys.stderr)
            return 2
        bm25 = evaluate_retrieval(
            ROOT, DEVELOPMENT_SUITE, label="bm25", retriever="bm25"
        )
        comparison = compare_retrievers(keyword, bm25)
    except (EvaluationError, OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 2

    if targets:
        EXPERIMENTS.mkdir(parents=True, exist_ok=True)
        targets[0].write_text(bm25.model_dump_json(indent=2) + "\n", encoding="utf-8")
        targets[1].write_text(
            comparison.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
    print(
        comparison.model_dump_json(indent=2)
        if args.format == "json"
        else render_comparison(comparison)
    )
    if comparison.plan_divergences:
        print(
            "Warning: some plans differ between runs; see plan_divergences.",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
