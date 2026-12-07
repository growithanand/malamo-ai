import argparse
import hashlib
import json
import os
from datetime import UTC, datetime
from decimal import Decimal
from importlib import import_module
from pathlib import Path
from statistics import median
from time import perf_counter

from pydantic import BaseModel, Field

from malamo.evidence import Investigation
from malamo.gemini import DEFAULT_MODEL
from malamo.review import (
    DEFAULT_REVIEW_TIMEOUT_SECONDS,
    MAX_REVIEW_REQUESTS,
    ReviewError,
    gemini_draft,
    review_report,
)
from scripts.evaluate_investigations import ReleaseDataset


class Judgment(BaseModel):
    baseline_passed: bool
    with_review_passed: bool
    reason: str = Field(min_length=1)


def _write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def run_evaluation(
    *,
    cases_path: Path,
    reports: Path,
    output: Path,
    case_ids: list[str] | None,
    max_gemini_requests: int,
    api_key: str,
    review_model: str,
    revision_model: str,
    review_timeout_seconds: int = DEFAULT_REVIEW_TIMEOUT_SECONDS,
) -> None:
    if review_timeout_seconds <= 0:
        raise ValueError("The reviewer timeout must be a positive number of seconds.")
    dataset_bytes = cases_path.read_bytes()
    dataset = ReleaseDataset.model_validate_json(dataset_bytes)
    cases = {case.id: case for case in dataset.cases}
    if len(cases) != len(dataset.cases):
        raise ValueError("Evaluation case IDs must be unique.")
    selected = list(dict.fromkeys(case_ids)) if case_ids else list(cases)
    if unknown := set(selected) - cases.keys():
        raise ValueError(f"Unknown evaluation cases: {', '.join(sorted(unknown))}.")

    pending = []
    for case_id in selected:
        case = cases[case_id]
        content = (reports / f"{case_id}.json").read_bytes().replace(b"\r\n", b"\n")
        report = Investigation.model_validate_json(content)
        if (
            report.question != case.question
            or report.as_of != dataset.as_of
            or report.company_query.casefold() != case.company.casefold()
        ):
            raise ValueError(f"The saved investigation does not match case {case_id}.")
        pending.append((case, report, content))

    cap = MAX_REVIEW_REQUESTS * sum(
        gemini_draft(report) is not None for _, report, _ in pending
    )
    if cap > max_gemini_requests:
        raise ValueError(
            f"The selected drafts can require {cap} requests. The budget allows {max_gemini_requests}."
        )
    if cap:
        if not api_key:
            raise ValueError("Set GEMINI_API_KEY for the live review evaluation.")
        try:
            import_module("google.adk")
        except ImportError as exc:
            raise ValueError(
                "Install the adk extra for the live review evaluation."
            ) from exc

    output.mkdir(parents=True, exist_ok=False)
    started_at = datetime.now(UTC)
    pairs = []
    requests = []
    for case, report, content in pending:
        draft = gemini_draft(report)
        result = None
        failure = None
        elapsed_ms = 0.0
        (output / f"{case.id}.original.json").write_bytes(content)
        if draft:
            start = perf_counter()
            try:
                result = review_report(
                    report,
                    api_key=api_key,
                    review_model=review_model,
                    revision_model=revision_model,
                    review_timeout_seconds=review_timeout_seconds,
                )
            except ReviewError as exc:
                failure = str(exc)
            elapsed_ms = round((perf_counter() - start) * 1_000, 3)
        if result:
            requests.extend(result.requests)
            (output / f"{case.id}.review.json").write_text(
                result.model_dump_json(indent=2) + "\n", encoding="utf-8"
            )
        reviewed = result is not None and result.outcome == "revised"
        outcome = (
            result.outcome if result else "rejected" if failure else "no_gemini_draft"
        )
        pairs.append(
            {
                "case_id": case.id,
                "kind": case.kind,
                "question": case.question,
                "expected": case.expected,
                "sources": case.sources,
                "original_sha256": hashlib.sha256(content).hexdigest(),
                "baseline_status": report.status,
                "baseline_claims": (
                    [claim.model_dump(mode="json") for claim in report.synthesis.claims]
                    if report.synthesis
                    else []
                ),
                "baseline_notes": report.notes,
                "metric_changes": [
                    change.model_dump(mode="json") for change in report.metric_changes
                ],
                "review_outcome": outcome,
                "assessment": result.assessment.model_dump(mode="json")
                if result and result.assessment
                else None,
                "review_notes": result.notes
                if result
                else [failure]
                if failure
                else [],
                "revision_claims": [
                    claim.model_dump(mode="json") for claim in result.claims
                ]
                if reviewed and result.claims
                else None,
                "additional_ms": elapsed_ms,
                "requests": [
                    request.model_dump(mode="json") for request in result.requests
                ]
                if result
                else [],
            }
        )
        print(f"{case.id}: {outcome}", flush=True)

    estimates = [request.estimated_cost_usd for request in requests]
    unknown_cost = estimates.count(None)
    known_cost = sum((amount for amount in estimates if amount is not None), Decimal(0))
    elapsed = [
        pair["additional_ms"]
        for pair in pairs
        if pair["review_outcome"] != "no_gemini_draft"
    ]
    _write_json(
        output / "run.json",
        {
            "schema_version": 1,
            "started_at": started_at.isoformat(),
            "dataset_sha256": hashlib.sha256(dataset_bytes).hexdigest(),
            "as_of": dataset.as_of.isoformat(),
            "review_model": review_model,
            "revision_model": revision_model,
            "review_timeout_seconds": review_timeout_seconds,
            "totals": {
                "max_gemini_requests": max_gemini_requests,
                "request_attempts": len(requests),
                "median_additional_ms_for_eligible_cases": round(median(elapsed), 3)
                if elapsed
                else None,
                "estimated_cost_usd": str(known_cost) if not unknown_cost else None,
                "known_estimated_cost_usd": str(known_cost),
                "requests_without_cost_estimate": unknown_cost,
            },
            "cases": pairs,
        },
    )


def score_evaluation(run: dict, judgments: dict[str, Judgment]) -> dict:
    pairs = {case["case_id"]: case for case in run["cases"]}
    if len(pairs) != len(run["cases"]) or pairs.keys() != judgments.keys():
        raise ValueError("Supply one judgment for every case in the run.")
    results = []
    for case_id, case in pairs.items():
        judgment = judgments[case_id]
        if (
            case["revision_claims"] is None
            and judgment.baseline_passed != judgment.with_review_passed
        ):
            raise ValueError(
                f"{case_id} kept its original answer and must keep its verdict."
            )
        results.append({**case, "judgment": judgment.model_dump()})
    return {
        **run,
        "totals": {
            **run["totals"],
            "baseline_passed": sum(j.baseline_passed for j in judgments.values()),
            "with_review_passed": sum(j.with_review_passed for j in judgments.values()),
            "improved": sum(
                not j.baseline_passed and j.with_review_passed
                for j in judgments.values()
            ),
            "regressed": sum(
                j.baseline_passed and not j.with_review_passed
                for j in judgments.values()
            ),
            "false_accepts": sum(
                (case["assessment"] or {}).get("decision") == "accept"
                and not judgments[case_id].baseline_passed
                for case_id, case in pairs.items()
            ),
            "missing_evidence_passes": sum(
                case["kind"] == "missing" and judgments[case_id].with_review_passed
                for case_id, case in pairs.items()
            ),
        },
        "cases": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Evaluate ADK review against saved investigations."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Review saved reports with Gemini.")
    run.add_argument("--cases", required=True, type=Path)
    run.add_argument("--reports", required=True, type=Path)
    run.add_argument("--output", required=True, type=Path)
    run.add_argument(
        "--case", action="append", help="Select a case ID. May be repeated."
    )
    run.add_argument("--max-gemini-requests", required=True, type=int)
    run.add_argument(
        "--model", help="Gemini model for review. Defaults to GEMINI_MODEL."
    )
    run.add_argument(
        "--review-timeout",
        type=int,
        default=DEFAULT_REVIEW_TIMEOUT_SECONDS,
        help=f"Reviewer deadline in seconds. Defaults to {DEFAULT_REVIEW_TIMEOUT_SECONDS}.",
    )
    score = commands.add_parser(
        "score", help="Apply independent judgments without model calls."
    )
    score.add_argument("--run", required=True, type=Path)
    score.add_argument("--judgments", required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.command == "score":
            judgments = {
                case_id: Judgment.model_validate(value)
                for case_id, value in json.loads(args.judgments.read_bytes()).items()
            }
            scored = score_evaluation(json.loads(args.run.read_bytes()), judgments)
            print(json.dumps(scored, indent=2, ensure_ascii=True))
            return
        model = os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_MODEL
        run_evaluation(
            cases_path=args.cases,
            reports=args.reports,
            output=args.output,
            case_ids=args.case,
            max_gemini_requests=args.max_gemini_requests,
            api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
            review_model=args.model or model,
            revision_model=model,
            review_timeout_seconds=args.review_timeout,
        )
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"Could not evaluate review. {exc}\n")


if __name__ == "__main__":
    main()
