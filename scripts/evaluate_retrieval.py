"""Score the filing search on frozen SEC fixtures without model calls.

Examples:
  uv run --locked --offline python scripts/evaluate_retrieval.py
  uv run --locked --offline python scripts/evaluate_retrieval.py \
      --output evals/results/retrieval-baseline.json
  uv run --locked --offline python scripts/evaluate_retrieval.py \
      --check evals/results/retrieval-baseline.json
  uv run --locked --offline python scripts/evaluate_retrieval.py --retriever bm25
"""

import argparse
import sys
from pathlib import Path

from malamo.evaluation import EvaluationError
from malamo.filings import RETRIEVAL_METHODS
from malamo.retrieval_eval import (
    DEVELOPMENT_SUITE,
    RetrievalReport,
    compare_reports,
    evaluate_retrieval,
    render_markdown,
)

ROOT = Path(__file__).resolve().parents[1]
EXPERIMENTS = ROOT / "evals" / "results" / "retrieval-experiments"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--dataset",
        action="append",
        choices=[spec.name for spec in DEVELOPMENT_SUITE],
        help="Limit the run to a dataset. Repeat to select several.",
    )
    parser.add_argument("--case", action="append", help="Limit the run to a case ID.")
    parser.add_argument("--output", type=Path, help="Write the JSON report here.")
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace an existing --output file. Experiment records stay immutable.",
    )
    parser.add_argument("--label", help="Name the run, such as the retriever tested.")
    parser.add_argument(
        "--retriever",
        choices=RETRIEVAL_METHODS,
        default="keyword",
        help="Passage ranker to evaluate. The application always uses keyword.",
    )
    parser.add_argument(
        "--check",
        type=Path,
        help="Fail if retrieval quality differs from this saved report.",
    )
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown")
    args = parser.parse_args(argv)

    if args.output and args.output.exists():
        if EXPERIMENTS in args.output.resolve().parents:
            parser.error("Experiment records are immutable. Choose a new file name.")
        if not args.overwrite:
            parser.error(f"{args.output} exists. Pass --overwrite to replace it.")
    specs = [
        spec
        for spec in DEVELOPMENT_SUITE
        if not args.dataset or spec.name in args.dataset
    ]
    try:
        report = evaluate_retrieval(
            ROOT,
            specs,
            case_ids=set(args.case) if args.case else None,
            label=args.label,
            retriever=args.retriever,
        )
    except EvaluationError as exc:
        print(exc, file=sys.stderr)
        return 2
    if args.output:
        args.output.write_text(
            report.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
    print(
        report.model_dump_json(indent=2)
        if args.format == "json"
        else render_markdown(report)
    )
    if args.check:
        baseline = RetrievalReport.model_validate_json(args.check.read_bytes())
        differences = compare_reports(report, baseline)
        if differences:
            print("Retrieval quality differs from the baseline:", file=sys.stderr)
            for line in differences:
                print(f"- {line}", file=sys.stderr)
            return 1
        print("Retrieval quality matches the baseline.", file=sys.stderr)
        if report.implementation.fingerprint != baseline.implementation.fingerprint:
            print(
                "Note: the retrieval source files differ from the ones that "
                "produced the baseline, but their results match.",
                file=sys.stderr,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
