import argparse
import hashlib
import json
import os
from datetime import UTC, date, datetime
from pathlib import Path
from time import perf_counter
from typing import Literal

from pydantic import BaseModel, Field

from malamo.evidence import Investigation
from malamo.gemini import DEFAULT_MODEL
from malamo.investigation import investigate
from malamo.report_history import (
    ReportHistoryError,
    list_reports,
    load_report,
    save_report,
)
from malamo.sec import FixtureSecSource, SecError

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CASES = ROOT / "evals/cases/investigation-release.json"
DEFAULT_FIXTURES = ROOT / "evals/fixtures/full-filings"


class ReleaseCase(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    company: str
    kind: Literal["figures", "commentary", "comparison", "mixed", "missing"]
    question: str
    expected: str
    sources: list[str]


class ReleaseDataset(BaseModel):
    as_of: date
    cases: list[ReleaseCase] = Field(min_length=1)


def run_evaluation(
    output: Path,
    *,
    model: str,
    api_key: str,
    case_id: str | None = None,
    cases_path: Path = DEFAULT_CASES,
    fixture_dir: Path = DEFAULT_FIXTURES,
) -> None:
    content = cases_path.read_bytes()
    dataset = ReleaseDataset.model_validate_json(content)
    if len({case.id for case in dataset.cases}) != len(dataset.cases):
        raise ValueError("Evaluation case IDs must be unique.")
    cases = [case for case in dataset.cases if case_id is None or case.id == case_id]
    if not cases:
        raise ValueError(f"Unknown evaluation case {case_id}.")
    source = FixtureSecSource(fixture_dir)
    if dataset.as_of > source.manifest.as_of:
        raise ValueError("The evaluation cutoff exceeds the SEC snapshot cutoff.")
    output.mkdir(parents=True, exist_ok=False)
    history = output / "history.sqlite"
    started_at = datetime.now(UTC)
    results = []
    for case in cases:
        start = perf_counter()
        report = investigate(
            case.company,
            case.question,
            source,
            dataset.as_of,
            "offline",
            model=model,
            api_key=api_key,
            allow_gemini_with_fixtures=True,
            synthesize=True,
        )
        save_report(history, report)
        saved = list_reports(history)[0]
        restored = load_report(history, saved.report_id)
        elapsed_ms = round((perf_counter() - start) * 1_000, 3)
        if not isinstance(restored, Investigation) or restored != report:
            raise ValueError(f"The saved investigation differs for {case.id}.")
        (output / f"{case.id}.json").write_text(
            restored.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
        trace = report.planning_trace
        summary = report.synthesis
        results.append(
            {
                "case_id": case.id,
                "saved_report_id": saved.report_id,
                "status": report.status,
                "tools": [step.tool for step in report.results],
                "elapsed_ms": elapsed_ms,
                "planning": trace.model_dump(mode="json") if trace else None,
                "planning_tokens": report.planning_usage.total_tokens
                if report.planning_usage
                else None,
                "summary": summary.outcome if summary else None,
                "summary_tokens": summary.usage.total_tokens
                if summary and summary.usage
                else None,
                "summary_cost_usd": str(summary.estimated_cost_usd)
                if summary and summary.estimated_cost_usd is not None
                else None,
            }
        )
        print(f"{case.id} saved ({report.status})", flush=True)
    result = {
        "started_at": started_at.isoformat(),
        "model": model,
        "as_of": dataset.as_of.isoformat(),
        "dataset_sha256": hashlib.sha256(content).hexdigest(),
        "fixture_manifest_sha256": hashlib.sha256(
            (source.directory / "manifest.json").read_bytes()
        ).hexdigest(),
        "cases": results,
    }
    (output / "run.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8"
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the complete investigation against frozen SEC filings."
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="New directory for reports and run measurements.",
    )
    parser.add_argument("--case", help="Run only the selected case ID.")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--fixture-dir", type=Path, default=DEFAULT_FIXTURES)
    args = parser.parse_args()
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        parser.error("Set GEMINI_API_KEY for the live Gemini evaluation.")
    model = os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_MODEL
    try:
        run_evaluation(
            args.output,
            model=model,
            api_key=api_key,
            case_id=args.case,
            cases_path=args.cases,
            fixture_dir=args.fixture_dir,
        )
    except (OSError, ValueError, ReportHistoryError, SecError) as exc:
        parser.exit(1, f"Could not run investigation evaluation. {exc}\n")


if __name__ == "__main__":
    main()
