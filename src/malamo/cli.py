import argparse
import io
import os
import re
import sys
from collections.abc import Sequence
from contextlib import nullcontext
from datetime import date
from pathlib import Path

from pydantic import ValidationError

from malamo.checkpoint import Checkpoint, CheckpointError
from malamo.comparison import compare_filings
from malamo.evaluation import (
    EvaluationError,
    EvaluationReport,
    evaluate,
    render_evaluation,
)
from malamo.evidence import (
    FilingAnswer,
    FilingComparison,
    FinancialReport,
    Investigation,
)
from malamo.gemini import DEFAULT_MODEL
from malamo.investigation import (
    MAX_INVESTIGATION_GEMINI_REQUESTS,
    investigate,
    resume_investigation,
)
from malamo.questions import answer_question
from malamo.report import (
    render_comparison,
    render_filing_answer,
    render_investigation,
    render_markdown,
)
from malamo.research import research
from malamo.review import ReportReview, ReviewError, review_report
from malamo.sec import FixtureSecSource, SecError, SecSource
from malamo.sec import open_source as _open_source
from malamo.synthesis import add_gemini_synthesis

EXIT_STATUS = {"complete": 0, "partial": 3, "failed": 1}


def _ticker(value: str) -> str:
    ticker = value.strip().upper().replace(".", "-")
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,14}", ticker):
        raise argparse.ArgumentTypeError("Provide a valid SEC ticker, such as MSFT.")
    return ticker


def _cik(value: str) -> int:
    if not re.fullmatch(r"[0-9]{1,10}", value) or int(value) == 0:
        raise argparse.ArgumentTypeError(
            "Provide a positive SEC CIK of up to ten digits."
        )
    return int(value)


def _date(value: str) -> date:
    try:
        cutoff = date.fromisoformat(value)
        if cutoff.isoformat() == value:
            return cutoff
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("Use YYYY-MM-DD for the filing cutoff.")


def _source_options(command: argparse.ArgumentParser) -> None:
    modes = command.add_mutually_exclusive_group()
    modes.add_argument(
        "--offline",
        dest="mode",
        action="store_const",
        const="offline",
        help="Read frozen SEC fixtures (default).",
    )
    modes.add_argument(
        "--live",
        dest="mode",
        action="store_const",
        const="live",
        help="Fetch current SEC data.",
    )
    command.set_defaults(mode="offline")
    command.add_argument(
        "--cik", type=_cik, help="Use a known SEC issuer ID for this ticker."
    )
    command.add_argument(
        "--as-of", type=_date, help="Include filings through this date (YYYY-MM-DD)."
    )
    command.add_argument("--format", choices=("markdown", "json"), default="markdown")
    command.add_argument("--fixture-dir", type=Path, default=Path("tests/fixtures/sec"))


def _question_options(command: argparse.ArgumentParser) -> None:
    command.add_argument("company", help="Company name or ticker.")
    command.add_argument(
        "question", help="A focused question about the company's filings."
    )
    _source_options(command)


def _resume(path: Path) -> Investigation:
    with Checkpoint.open(path) as checkpoint:
        progress = checkpoint.read()
        model = None
        api_key = ""
        if progress.report.mode == "live":
            model = os.environ.get("GEMINI_MODEL", "").strip() or None
            api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if progress.tools_finished:
            return resume_investigation(checkpoint, model=model, api_key=api_key)
        with _open_source(progress.report.mode, progress.fixture_dir) as source:
            if (
                isinstance(source, FixtureSecSource)
                and progress.report.as_of > source.manifest.as_of
            ):
                raise SecError(
                    "The offline snapshot ends before the saved filing cutoff."
                )
            return resume_investigation(
                checkpoint, source, model=model, api_key=api_key
            )


def _run(
    args: argparse.Namespace, source: SecSource, as_of: date
) -> FinancialReport | FilingAnswer | FilingComparison | Investigation:
    if args.command == "research":
        return research(args.ticker, source, as_of, args.mode, cik=args.cik)
    if args.command == "compare":
        return compare_filings(
            args.company,
            args.question,
            source,
            as_of,
            args.mode,
            cik=args.cik,
        )
    if args.command == "investigate":
        # Live investigations always use Gemini; without it they stop explicitly.
        model = (
            (os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_MODEL)
            if args.gemini or args.mode == "live"
            else None
        )
        store = Checkpoint.create(args.checkpoint) if args.checkpoint else nullcontext()
        with store as checkpoint:
            return investigate(
                args.company,
                args.question,
                source,
                as_of,
                args.mode,
                cik=args.cik,
                model=model,
                api_key=os.environ.get("GEMINI_API_KEY", "").strip() if model else "",
                checkpoint=checkpoint,
                fixture_dir=args.fixture_dir.resolve()
                if checkpoint and args.mode == "offline"
                else None,
                synthesize=args.gemini,
            )

    answer = answer_question(
        args.company, args.question, source, as_of, args.mode, cik=args.cik
    )
    if args.gemini:
        add_gemini_synthesis(
            answer,
            os.environ.get("GEMINI_API_KEY", "").strip(),
            os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_MODEL,
        )
    return answer


def _review(path: Path, model: str | None) -> ReportReview:
    try:
        report = Investigation.model_validate_json(path.read_bytes())
    except (OSError, ValidationError) as exc:
        raise ReviewError(
            "Provide the path to a saved investigation JSON report."
        ) from exc
    revision_model = os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_MODEL
    return review_report(
        report,
        api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
        review_model=model or revision_model,
        revision_model=revision_model,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="malamo", description="Research U.S. companies using SEC filings."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    financial = commands.add_parser(
        "research", help="Generate a financial brief by ticker."
    )
    financial.add_argument("ticker", type=_ticker)
    _source_options(financial)
    question = commands.add_parser(
        "ask", help="Find cited answers in a company's latest 10-K."
    )
    _question_options(question)
    question.add_argument(
        "--gemini", action="store_true", help="Use Gemini to summarize live evidence."
    )
    comparison = commands.add_parser(
        "compare", help="Compare a question across a company's last two annual filings."
    )
    _question_options(comparison)
    investigation = commands.add_parser(
        "investigate",
        help="Choose research tools and assemble their evidence for a question.",
    )
    _question_options(investigation)
    investigation.add_argument(
        "--gemini",
        action="store_true",
        help=(
            "Use Gemini to plan research and summarize matching filing excerpts "
            f"(up to {MAX_INVESTIGATION_GEMINI_REQUESTS} requests, including a retry on HTTP 503)."
        ),
    )
    investigation.add_argument(
        "--checkpoint",
        type=Path,
        help="Save the plan and completed steps to a new local file.",
    )
    resume = commands.add_parser("resume", help="Continue a saved investigation.")
    resume.add_argument(
        "checkpoint", type=Path, help="Path to the investigation checkpoint."
    )
    resume.add_argument("--format", choices=("markdown", "json"), default="markdown")
    review = commands.add_parser(
        "review", help="Review a saved Gemini investigation against its SEC evidence."
    )
    review.add_argument(
        "report", type=Path, help="Path to the saved investigation JSON."
    )
    review.add_argument(
        "--model", help="Gemini model for review. Defaults to GEMINI_MODEL."
    )
    evaluation = commands.add_parser(
        "evaluate", help="Score research planners against reviewed SEC fixture cases."
    )
    evaluation.add_argument(
        "--cases", type=Path, default=Path("evals/cases/investigations.json")
    )
    evaluation.add_argument(
        "--fixture-dir", type=Path, default=Path("tests/fixtures/sec")
    )
    evaluation.add_argument(
        "--case", action="append", help="Run only this case ID. Can be repeated."
    )
    planning_mode = evaluation.add_mutually_exclusive_group()
    planning_mode.add_argument(
        "--gemini",
        action="store_true",
        help="Also evaluate Gemini against the same fixtures. Uses one request per selected case.",
    )
    planning_mode.add_argument(
        "--saved-plans",
        type=Path,
        help="Replay the Gemini plans from a saved evaluation without making model requests.",
    )
    evaluation.add_argument(
        "--fixed-baseline",
        action="store_true",
        help="Include an offline workflow that always runs financial research and a filing question.",
    )
    evaluation.add_argument(
        "--format", choices=("markdown", "json"), default="markdown"
    )
    args = parser.parse_args(argv)
    command = commands.choices[args.command]
    if args.command in {"ask", "compare", "investigate"}:
        args.company, args.question = args.company.strip(), args.question.strip()
        if not 1 <= len(args.company) <= 160:
            command.error("Provide a company name or ticker of up to 160 characters.")
        if not 1 <= len(args.question) <= 600:
            command.error("Provide a focused question of up to 600 characters.")
        if getattr(args, "gemini", False) and args.mode != "live":
            command.error("--gemini requires --live.")
        if args.cik is not None:
            try:
                args.company = _ticker(args.company)
            except argparse.ArgumentTypeError:
                command.error("Provide a ticker as the company when using --cik.")

    try:
        if args.command == "resume":
            report = _resume(args.checkpoint)
        elif args.command == "review":
            report = _review(args.report, args.model)
        elif args.command == "evaluate":
            report = evaluate(
                args.cases,
                args.fixture_dir,
                case_ids=args.case,
                model=(os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_MODEL)
                if args.gemini
                else None,
                api_key=os.environ.get("GEMINI_API_KEY", "").strip()
                if args.gemini
                else "",
                fixed_baseline=args.fixed_baseline,
                saved_plans=args.saved_plans,
            )
        else:
            with _open_source(args.mode, args.fixture_dir) as source:
                if isinstance(source, FixtureSecSource):
                    as_of = args.as_of or source.manifest.as_of
                    if as_of > source.manifest.as_of:
                        command.error(
                            f"The offline snapshot runs through {source.manifest.as_of}."
                        )
                else:
                    as_of = args.as_of or date.today()
                    if as_of > date.today():
                        command.error("The filing cutoff must be today or earlier.")
                report = _run(args, source, as_of)
    except (SecError, CheckpointError, EvaluationError, ReviewError) as exc:
        command.error(str(exc))
    except KeyboardInterrupt:
        print("Run interrupted.", file=sys.stderr)
        if getattr(args, "checkpoint", None):
            print(
                "If the plan was saved, continue with malamo resume and the checkpoint path.",
                file=sys.stderr,
            )
        return 130

    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    if isinstance(report, ReportReview):
        sys.stdout.write(report.model_dump_json(indent=2) + "\n")
        if report.outcome == "review_failed":
            return 1
        if report.outcome == "partial":
            return 3
        return 0
    if args.format == "json":
        sys.stdout.write(report.model_dump_json(indent=2) + "\n")
    elif isinstance(report, EvaluationReport):
        sys.stdout.write(render_evaluation(report))
    elif isinstance(report, Investigation):
        sys.stdout.write(render_investigation(report))
    elif isinstance(report, FilingComparison):
        sys.stdout.write(render_comparison(report))
    elif isinstance(report, FilingAnswer):
        sys.stdout.write(render_filing_answer(report))
    else:
        sys.stdout.write(render_markdown(report))
    if isinstance(report, EvaluationReport):
        return int(
            not all(
                case.passed
                for case in report.cases
                if case.planner_requested != "fixed"
            )
        )
    return EXIT_STATUS[report.status]


if __name__ == "__main__":
    raise SystemExit(main())
