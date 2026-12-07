import argparse
import hashlib
import json
import os
from collections import Counter
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Literal

from pydantic import BaseModel, Field

from malamo.evaluation import (
    ExpectedMetricChange,
    ExpectedPassage,
    ReleaseCaseKind,
    check_evidence,
    gemini_first_run,
)
from malamo.evidence import Investigation
from malamo.gemini import DEFAULT_MODEL
from malamo.investigation import MAX_INVESTIGATION_GEMINI_REQUESTS, investigate
from malamo.report_history import (
    ReportHistoryError,
    load_report,
    save_report,
)
from malamo.sec import FixtureSecSource, SecError

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CASES = ROOT / "evals/cases/investigation-release.json"
DEFAULT_FIXTURES = ROOT / "evals/fixtures/full-filings"
type Planner = Literal["rules", "gemini", "both"]


class ReleaseCase(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    company: str
    kind: ReleaseCaseKind
    question: str
    expected: str
    sources: list[str]
    passages: list[ExpectedPassage] = Field(default_factory=list)
    metric_changes: list[ExpectedMetricChange] = Field(default_factory=list)
    expect_no_passages: bool = False


class ReleaseDataset(BaseModel):
    as_of: date
    cases: list[ReleaseCase] = Field(min_length=1)


def _write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def _run_planner(
    output: Path,
    *,
    model: str | None,
    api_key: str,
    cases: list[ReleaseCase],
    source: FixtureSecSource,
    as_of: date,
    fingerprints: dict[str, str],
    retry_synthesis_on_503: bool,
) -> dict[str, object]:
    history = output / "history.sqlite"
    started_at = datetime.now(UTC)
    planner = "gemini" if model else "rules"
    results = []
    request_costs: list[Decimal | None] = []
    for case in cases:
        start = perf_counter()
        report = investigate(
            case.company,
            case.question,
            source,
            as_of,
            "offline",
            model=model,
            api_key=api_key if model else "",
            allow_gemini_with_fixtures=bool(model),
            synthesize=bool(model),
            retry_synthesis_on_503=retry_synthesis_on_503,
        )
        report_id = save_report(history, report)
        restored = load_report(history, report_id)
        elapsed_ms = round((perf_counter() - start) * 1_000, 3)
        if not isinstance(restored, Investigation) or restored != report:
            raise ValueError(f"The saved investigation differs for {case.id}.")
        (output / f"{case.id}.json").write_text(
            restored.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
        trace = report.planning_trace
        summary = report.synthesis
        checks = check_evidence(
            restored,
            expected_passages=case.passages,
            expected_changes=case.metric_changes,
            expect_no_passages=case.expect_no_passages,
        )
        evidence_passed = all(check.matched for check in checks) if checks else None
        summary_evidence_passed = None
        if summary and summary.evidence_ids is not None and case.passages:
            summary_evidence_passed = all(
                check.matched
                for check in check_evidence(
                    restored,
                    expected_passages=case.passages,
                    expected_changes=[],
                    expect_no_passages=False,
                    passage_ids=set(summary.evidence_ids),
                )
            )
        if trace and trace.attempted:
            request_costs.append(trace.estimated_cost_usd)
        if summary and summary.request_attempts:
            request_costs.extend([None] * (summary.request_attempts - 1))
            request_costs.append(summary.estimated_cost_usd)
        results.append(
            {
                "case_id": case.id,
                "kind": case.kind,
                "saved_report_id": report_id,
                "planner_used": report.planner,
                "status": report.status,
                "tools": [step.tool for step in report.results],
                "tool_focuses": [step.focus for step in report.results],
                "elapsed_ms": elapsed_ms,
                "evidence": [check.model_dump() for check in checks],
                "evidence_passed": evidence_passed,
                "summary_evidence_passed": summary_evidence_passed,
                "gemini_first_run": gemini_first_run(
                    case.kind,
                    restored,
                    evidence_passed,
                    synthesis_evidence_passed=summary_evidence_passed,
                )
                if model
                else None,
                "planning": trace.model_dump(mode="json") if trace else None,
                "planning_tokens": report.planning_usage.total_tokens
                if report.planning_usage
                else None,
                "summary": summary.outcome if summary else None,
                "summary_requests": summary.request_attempts if summary else None,
                "summary_tokens": summary.usage.total_tokens
                if summary and summary.usage
                else None,
                "summary_cost_usd": str(summary.estimated_cost_usd)
                if summary and summary.estimated_cost_usd is not None
                else None,
            }
        )
        print(f"{planner}: {case.id} saved ({report.status})", flush=True)
    known_cost = sum(
        (amount for amount in request_costs if amount is not None), Decimal(0)
    )
    unknown_cost_requests = request_costs.count(None)
    totals = {
        "saved_reports_reopened": len(results),
        "cases_with_evidence_checks": sum(
            case["evidence_passed"] is not None for case in results
        ),
        "cases_with_all_evidence_checks_passed": sum(
            case["evidence_passed"] is True for case in results
        ),
        "planning_fallbacks": sum(
            case["planning"] is not None and case["planning"]["outcome"] == "fallback"
            for case in results
        ),
        "citation_rejections": sum(
            case["summary"] == "invalid_citations" for case in results
        ),
        "gemini_request_attempts": len(request_costs),
        "median_ms": round(median(case["elapsed_ms"] for case in results), 3),
        "estimated_cost_usd": str(known_cost) if not unknown_cost_requests else None,
        "known_estimated_cost_usd": str(known_cost),
        "requests_without_cost_estimate": unknown_cost_requests,
    }
    if model:
        outcomes = Counter(case["gemini_first_run"] for case in results)
        totals["gemini_first_run"] = {
            "ready_for_review": outcomes["ready_for_review"],
            "by_outcome": dict(sorted(outcomes.items())),
        }
    result = {
        "started_at": started_at.isoformat(),
        "planner": planner,
        "model": model,
        "retry_synthesis_on_503": bool(model and retry_synthesis_on_503),
        "as_of": as_of.isoformat(),
        **fingerprints,
        "totals": totals,
        "cases": results,
    }
    _write_json(output / "run.json", result)
    return totals


def run_evaluation(
    output: Path,
    *,
    model: str,
    api_key: str,
    planner: Planner = "gemini",
    max_gemini_requests: int = 24,
    case_id: str | None = None,
    cases_path: Path = DEFAULT_CASES,
    fixture_dir: Path = DEFAULT_FIXTURES,
    retry_synthesis_on_503: bool = False,
) -> None:
    content = cases_path.read_bytes()
    dataset = ReleaseDataset.model_validate_json(content)
    if len({case.id for case in dataset.cases}) != len(dataset.cases):
        raise ValueError("Evaluation case IDs must be unique.")
    cases = [case for case in dataset.cases if case_id is None or case.id == case_id]
    if not cases:
        raise ValueError(f"Unknown evaluation case {case_id}.")
    if planner != "rules":
        if not api_key:
            raise ValueError("Set GEMINI_API_KEY for the live Gemini evaluation.")
        per_case_cap = (
            MAX_INVESTIGATION_GEMINI_REQUESTS if retry_synthesis_on_503 else 2
        )
        required = per_case_cap * len(cases)
        if required > max_gemini_requests:
            raise ValueError(
                f"The selected cases can require up to {required} Gemini requests. "
                f"The budget allows {max_gemini_requests}."
            )
    source = FixtureSecSource(fixture_dir)
    if dataset.as_of > source.manifest.as_of:
        raise ValueError("The evaluation cutoff exceeds the SEC snapshot cutoff.")
    fingerprints = {
        "dataset_sha256": hashlib.sha256(content).hexdigest(),
        "fixture_manifest_sha256": hashlib.sha256(
            (source.directory / "manifest.json").read_bytes()
        ).hexdigest(),
    }
    output.mkdir(parents=True, exist_ok=False)
    arms = ("rules", "gemini") if planner == "both" else (planner,)
    totals = {}
    for arm in arms:
        directory = output / arm if planner == "both" else output
        directory.mkdir(exist_ok=True)
        totals[arm] = _run_planner(
            directory,
            model=model if arm == "gemini" else None,
            api_key=api_key,
            cases=cases,
            source=source,
            as_of=dataset.as_of,
            fingerprints=fingerprints,
            retry_synthesis_on_503=retry_synthesis_on_503,
        )
    if planner == "both":
        _write_json(
            output / "comparison.json",
            {
                "as_of": dataset.as_of.isoformat(),
                **fingerprints,
                "cases": [case.id for case in cases],
                "max_gemini_requests": max_gemini_requests,
                "totals": totals,
            },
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
    parser.add_argument(
        "--planner", choices=("rules", "gemini", "both"), default="gemini"
    )
    parser.add_argument("--max-gemini-requests", type=int, default=24)
    parser.add_argument(
        "--retry-503",
        action="store_true",
        help="Allow one summary retry on HTTP 503 per investigation.",
    )
    args = parser.parse_args()
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    model = os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_MODEL
    try:
        run_evaluation(
            args.output,
            model=model,
            api_key=api_key,
            planner=args.planner,
            max_gemini_requests=args.max_gemini_requests,
            case_id=args.case,
            cases_path=args.cases,
            fixture_dir=args.fixture_dir,
            retry_synthesis_on_503=args.retry_503,
        )
    except (OSError, ValueError, ReportHistoryError, SecError) as exc:
        parser.exit(1, f"Could not run investigation evaluation. {exc}\n")


if __name__ == "__main__":
    main()
