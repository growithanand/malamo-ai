import hashlib
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from math import ceil
from pathlib import Path
from statistics import median
from time import perf_counter_ns
from typing import Literal, Self

import httpx
from pydantic import BaseModel, Field, ValidationError, model_validator

from malamo.evidence import (
    Filing,
    FilingAnswer,
    FilingComparison,
    FilingPassage,
    FilingSection,
    FinancialReport,
    Investigation,
    ModelUsage,
    PlanStep,
    ResearchPlan,
    ResearchTool,
    Status,
    Unit,
)
from malamo.financials import METRIC_LABELS, REPORTED_CONCEPTS
from malamo.investigation import investigate
from malamo.sec import FixtureSecSource

PlannerName = Literal["fixed", "rules", "gemini", "gemini_replay"]
type ReleaseCaseKind = Literal[
    "figures", "commentary", "comparison", "mixed", "missing"
]
DERIVED_INPUTS = {
    "free_cash_flow": ((0, "operating_cash_flow"), (0, "capital_expenditure")),
    "operating_margin": ((0, "operating_income"), (0, "revenue")),
    "net_margin": ((0, "net_income"), (0, "revenue")),
    "revenue_growth": ((0, "revenue"), (-1, "revenue")),
}


class EvaluationError(Exception):
    """An invalid evaluation dataset or configuration."""


class ExpectedPassage(BaseModel):
    accession: str
    section: FilingSection
    anchor: str | None = None
    contains: str = Field(min_length=1)


class ExpectedMetricChange(BaseModel):
    metric: str
    unit: Unit
    earlier_end: date
    earlier_value: int | Decimal
    later_end: date
    later_value: int | Decimal
    absolute_change: int | Decimal
    earlier_accession: str | None = Field(
        default=None, pattern=r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$"
    )
    later_accession: str | None = Field(
        default=None, pattern=r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$"
    )


class EvaluationCase(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    company: str = Field(min_length=1, max_length=160)
    question: str = Field(min_length=1, max_length=600)
    tools: list[ResearchTool] = Field(max_length=2)
    status: Status
    category: str = Field(default="general", pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    as_of: date | None = None
    note_contains: str | None = None
    expect_no_passages: bool = False
    passages: list[ExpectedPassage] = Field(default_factory=list)
    metric_changes: list[ExpectedMetricChange] = Field(default_factory=list)


class EvaluationDataset(BaseModel):
    schema_version: Literal[1] = 1
    as_of: date
    cases: list[EvaluationCase] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_cases(self) -> Self:
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("Evaluation case IDs must be unique.")
        if any(
            case.as_of is not None and case.as_of > self.as_of for case in self.cases
        ):
            raise ValueError("A case cutoff exceeds the dataset cutoff.")
        return self


class EvidenceCheck(BaseModel):
    label: str
    matched: bool


class CaseScore(BaseModel):
    case_id: str
    company: str
    question: str
    category: str
    as_of: date
    planner_requested: PlannerName
    planner_used: PlannerName
    tools_expected: list[ResearchTool]
    tools_used: list[ResearchTool]
    tool_focuses: list[str] = Field(default_factory=list)
    status_expected: Status
    status: Status
    tools_match: bool
    coverage_matches: bool
    evidence: list[EvidenceCheck]
    outcome_passed: bool
    passed: bool
    elapsed_ms: float
    planning_usage: ModelUsage | None
    notes: list[str]


class PlannerScore(BaseModel):
    planner: PlannerName
    cases_passed: int
    total_cases: int
    tool_matches: int
    coverage_matches: int
    evidence_matches: int
    evidence_checks: int
    fallbacks: int
    reported_tokens: int | None
    outcomes_passed: int
    median_ms: float
    p95_ms: float
    tools_run: int


class EvaluationReport(BaseModel):
    schema_version: Literal[1] = 1
    as_of: date
    dataset_sha256: str
    fixture_manifest_sha256: str
    scores: list[PlannerScore]
    cases: list[CaseScore]


def _can_cite_metric(
    result: FinancialReport,
    metric: str,
    value: int | Decimal,
    evidence_ids: list[str],
    period_end: date,
    unit: Unit,
    accession: str | None = None,
) -> bool:
    index = next(
        (
            index
            for index, year in enumerate(result.fiscal_years)
            if year.end == period_end
        ),
        None,
    )
    if index is None or result.issuer is None:
        return False
    year = result.fiscal_years[index]
    reported = year.metrics.get(metric)
    if (
        reported is None
        or reported.value != value
        or reported.unit != unit
        or reported.evidence_ids != evidence_ids
    ):
        return False
    if not evidence_ids or any(
        evidence_id not in result.evidence for evidence_id in evidence_ids
    ):
        return False
    concepts = REPORTED_CONCEPTS.get(metric)
    if concepts is not None:
        observations = [result.evidence[evidence_id] for evidence_id in evidence_ids]
        return all(
            observation.id == evidence_id
            and observation.issuer_cik == result.issuer.cik
            and observation.period_start == year.start
            and observation.period_end == period_end
            and observation.unit == unit
            and observation.concept in concepts
            and observation.normalized_value == value
            and observation.filing.filed_on <= result.as_of
            and (accession is None or observation.filing.accession == accession)
            and observation.source in result.sources
            for evidence_id, observation in zip(evidence_ids, observations, strict=True)
        )
    if metric not in DERIVED_INPUTS or not reported.formula:
        return False

    expected_ids = []
    for offset, input_key in DERIVED_INPUTS[metric]:
        if index + offset < 0:
            return False
        input_year = result.fiscal_years[index + offset]
        input_metric = input_year.metrics.get(input_key)
        if (
            input_metric is None
            or input_metric.value is None
            or not _can_cite_metric(
                result,
                input_key,
                input_metric.value,
                input_metric.evidence_ids,
                input_year.end,
                "USD",
                accession,
            )
        ):
            return False
        expected_ids.extend(input_metric.evidence_ids)
    return evidence_ids == expected_ids


def _matches_metric(report: Investigation, expected: ExpectedMetricChange) -> bool:
    financial = next(
        (
            step.result
            for step in report.results
            if isinstance(step.result, FinancialReport)
        ),
        None,
    )
    if financial is None:
        return False
    for change in report.metric_changes:
        if (
            change.metric == expected.metric
            and change.unit == expected.unit
            and change.earlier_end == expected.earlier_end
            and change.later_end == expected.later_end
            and change.earlier_value == expected.earlier_value
            and change.later_value == expected.later_value
            and change.absolute_change == expected.absolute_change
            and _can_cite_metric(
                financial,
                change.metric,
                change.earlier_value,
                change.earlier_evidence_ids,
                change.earlier_end,
                change.unit,
                expected.earlier_accession,
            )
            and _can_cite_metric(
                financial,
                change.metric,
                change.later_value,
                change.later_evidence_ids,
                change.later_end,
                change.unit,
                expected.later_accession,
            )
        ):
            return True
    return False


def _filed_passages(report: Investigation) -> Iterator[tuple[Filing, FilingPassage]]:
    for step in report.results:
        result = step.result
        if isinstance(result, FilingAnswer) and result.filing:
            for passage in result.passages:
                yield result.filing, passage
        elif isinstance(result, FilingComparison):
            for review in result.filings:
                for passage in review.passages:
                    yield review.filing, passage


def passage_matches(
    accession: str, filing_url: str, passage: FilingPassage, expected: ExpectedPassage
) -> bool:
    """Whether a retrieved passage satisfies one reviewed evidence annotation."""
    return (
        accession == expected.accession
        and passage.section == expected.section
        and expected.contains.casefold() in passage.text.casefold()
        and passage.url.split("#", 1)[0] == filing_url
        and (
            expected.anchor is None or passage.url == f"{filing_url}#{expected.anchor}"
        )
    )


def _matches_passage(
    passages: list[tuple[Filing, FilingPassage]], expected: ExpectedPassage
) -> bool:
    return any(
        passage_matches(filing.accession, filing.url, passage, expected)
        for filing, passage in passages
    )


def check_evidence(
    report: Investigation,
    *,
    expected_passages: list[ExpectedPassage],
    expected_changes: list[ExpectedMetricChange],
    expect_no_passages: bool,
    passage_ids: set[str] | None = None,
) -> list[EvidenceCheck]:
    passages = [
        (filing, passage)
        for filing, passage in _filed_passages(report)
        if passage_ids is None or passage.id in passage_ids
    ]
    checks = [
        EvidenceCheck(
            label=f"{expected.section} passage in {expected.accession}",
            matched=_matches_passage(passages, expected),
        )
        for expected in expected_passages
    ]
    checks.extend(
        EvidenceCheck(
            label=f"{METRIC_LABELS.get(expected.metric, expected.metric)} from "
            f"{expected.earlier_end} to {expected.later_end}",
            matched=_matches_metric(report, expected),
        )
        for expected in expected_changes
    )
    if expect_no_passages:
        checks.append(
            EvidenceCheck(
                label="no passages when evidence is missing", matched=not passages
            )
        )
    return checks


def gemini_first_run(
    kind: ReleaseCaseKind,
    report: Investigation,
    evidence_passed: bool | None,
    *,
    synthesis_evidence_passed: bool | None = None,
) -> str:
    """Check whether an answer qualifies for human review as a Gemini first-run pass."""
    plan = report.planning_trace.outcome if report.planning_trace else None
    if plan == "fallback":
        return "planning_fallback"
    if plan != "gemini":
        return "no_gemini_plan"
    if evidence_passed is not True:
        return "evidence_check_failed"
    summary = report.synthesis
    if kind == "missing":
        if (
            report.status == "partial"
            and not report.metric_changes
            and not (summary and summary.claims)
            and not any(
                isinstance(step.result, FinancialReport) and step.result.fiscal_years
                for step in report.results
            )
        ):
            return "ready_for_review"
        return "unexpected_answer"
    if kind in {"commentary", "comparison", "mixed"} and not (
        summary and summary.outcome == "written" and summary.claims
    ):
        return "summary_unavailable"
    if synthesis_evidence_passed is False:
        return "summary_input_gap"
    return "ready_for_review" if report.status == "complete" else "incomplete_report"


def _score(
    case: EvaluationCase, report: Investigation, planner: PlannerName, elapsed_ms: float
) -> CaseScore:
    tools_used = [step.tool for step in report.results]
    notes = [
        *report.notes,
        *(note for step in report.results for note in step.result.notes),
    ]
    tools_match = tools_used == case.tools
    coverage_matches = report.status == case.status and (
        case.note_contains is None
        or any(case.note_contains.casefold() in note.casefold() for note in notes)
    )
    checks = check_evidence(
        report,
        expected_passages=case.passages,
        expected_changes=case.metric_changes,
        expect_no_passages=case.expect_no_passages,
    )
    planner_used = planner if planner in {"fixed", "gemini_replay"} else report.planner
    outcome_passed = coverage_matches and all(check.matched for check in checks)
    return CaseScore(
        case_id=case.id,
        company=case.company,
        question=case.question,
        category=case.category,
        as_of=report.as_of,
        planner_requested=planner,
        planner_used=planner_used,
        tools_expected=case.tools,
        tools_used=tools_used,
        tool_focuses=[step.focus for step in report.results],
        status_expected=case.status,
        status=report.status,
        tools_match=tools_match,
        coverage_matches=coverage_matches,
        evidence=checks,
        outcome_passed=outcome_passed,
        passed=planner == planner_used and tools_match and outcome_passed,
        elapsed_ms=elapsed_ms,
        planning_usage=report.planning_usage,
        notes=notes,
    )


def _summarize(planner: PlannerName, cases: list[CaseScore]) -> PlannerScore:
    tokens = [
        item.planning_usage.total_tokens
        for item in cases
        if item.planning_usage is not None
        and item.planning_usage.total_tokens is not None
    ]
    # Keep fallback details on each case, but exclude them from the requested planner's scores.
    native = [item for item in cases if item.planner_used == planner]
    checks = [check for item in native for check in item.evidence]
    latencies = sorted(item.elapsed_ms for item in cases)
    return PlannerScore(
        planner=planner,
        cases_passed=sum(item.passed for item in cases),
        total_cases=len(cases),
        tool_matches=sum(item.tools_match for item in native),
        coverage_matches=sum(item.coverage_matches for item in native),
        evidence_matches=sum(check.matched for check in checks),
        evidence_checks=sum(len(item.evidence) for item in cases),
        fallbacks=len(cases) - len(native),
        reported_tokens=sum(tokens) if tokens else None,
        outcomes_passed=sum(item.outcome_passed for item in native),
        median_ms=round(median(latencies), 3),
        p95_ms=latencies[ceil(len(latencies) * 0.95) - 1],
        tools_run=sum(len(item.tools_used) for item in cases),
    )


def _read_saved_plans(
    path: Path, dataset_hash: str, manifest_hash: str, cases: list[EvaluationCase]
) -> dict[str, ResearchPlan]:
    try:
        saved = EvaluationReport.model_validate_json(path.read_bytes())
    except (OSError, ValidationError) as exc:
        raise EvaluationError(f"Cannot read a saved evaluation at {path}.") from exc
    if (
        saved.dataset_sha256 != dataset_hash
        or saved.fixture_manifest_sha256 != manifest_hash
    ):
        raise EvaluationError(
            "Saved plans require the original cases and SEC snapshot."
        )

    selected_ids = {case.id for case in cases}
    plans = {}
    for row in saved.cases:
        if (
            row.case_id not in selected_ids
            or row.planner_requested != "gemini"
            or row.planner_used != "gemini"
        ):
            continue
        if row.case_id in plans:
            raise EvaluationError(f"More than one saved Gemini plan for {row.case_id}.")
        try:
            plans[row.case_id] = ResearchPlan(
                steps=[
                    PlanStep(tool=tool, focus=focus)
                    for tool, focus in zip(
                        row.tools_used, row.tool_focuses, strict=True
                    )
                ]
            )
        except ValueError as exc:
            raise EvaluationError(
                f"Invalid saved Gemini plan for {row.case_id}."
            ) from exc
    missing = selected_ids - plans.keys()
    if missing:
        raise EvaluationError(
            f"Missing saved Gemini plans for {', '.join(sorted(missing))}."
        )
    return plans


def evaluate(
    cases_path: Path,
    fixture_dir: Path,
    *,
    case_ids: list[str] | None = None,
    model: str | None = None,
    api_key: str = "",
    transport: httpx.BaseTransport | None = None,
    fixed_baseline: bool = False,
    saved_plans: Path | None = None,
) -> EvaluationReport:
    try:
        dataset_bytes = cases_path.read_bytes()
        dataset = EvaluationDataset.model_validate_json(dataset_bytes)
    except (OSError, ValidationError) as exc:
        raise EvaluationError(
            f"Cannot read a valid evaluation dataset at {cases_path}."
        ) from exc

    selected_ids = set(case_ids or ())
    invalid_ids = selected_ids - {case.id for case in dataset.cases}
    if invalid_ids:
        raise EvaluationError(
            f"Unknown evaluation case: {', '.join(sorted(invalid_ids))}."
        )
    if model is not None:
        if saved_plans is not None:
            raise EvaluationError("Choose a live Gemini run or a saved-plan replay.")
        if not api_key:
            raise EvaluationError("Set GEMINI_API_KEY to compare the Gemini planner.")
    source = FixtureSecSource(fixture_dir)
    if dataset.as_of > source.manifest.as_of:
        raise EvaluationError(
            f"The evaluation cutoff exceeds the offline snapshot of {source.manifest.as_of}."
        )
    try:
        manifest_hash = hashlib.sha256(
            (source.directory / "manifest.json").read_bytes()
        ).hexdigest()
    except OSError as exc:
        raise EvaluationError("Cannot read the offline fixture manifest.") from exc
    cases = [
        case for case in dataset.cases if not selected_ids or case.id in selected_ids
    ]
    dataset_hash = hashlib.sha256(dataset_bytes).hexdigest()
    replay_plans = (
        _read_saved_plans(saved_plans, dataset_hash, manifest_hash, cases)
        if saved_plans is not None
        else {}
    )

    scores = []
    case_scores = []
    planners: list[PlannerName] = ["rules"]
    if fixed_baseline:
        planners.insert(0, "fixed")
    if model is not None:
        planners.append("gemini")
    if replay_plans:
        planners.append("gemini_replay")
    for planner in planners:
        group = []
        for case in cases:
            started = perf_counter_ns()
            plan = None
            if planner == "fixed":
                plan = ResearchPlan(
                    steps=[
                        PlanStep(tool="research", focus=case.question),
                        PlanStep(tool="ask", focus=case.question),
                    ]
                )
            elif planner == "gemini_replay":
                plan = replay_plans[case.id]
            report = investigate(
                case.company,
                case.question,
                source,
                case.as_of or dataset.as_of,
                "offline",
                model=model if planner == "gemini" else None,
                api_key=api_key,
                transport=transport if planner == "gemini" else None,
                allow_gemini_with_fixtures=(planner == "gemini"),
                plan_override=plan,
            )
            elapsed_ms = round((perf_counter_ns() - started) / 1_000_000, 3)
            group.append(_score(case, report, planner, elapsed_ms))
        scores.append(_summarize(planner, group))
        case_scores.extend(group)
    return EvaluationReport(
        as_of=dataset.as_of,
        dataset_sha256=dataset_hash,
        fixture_manifest_sha256=manifest_hash,
        scores=scores,
        cases=case_scores,
    )


def render_evaluation(report: EvaluationReport) -> str:
    output = [
        "# Research planner evaluation",
        "",
        f"**SEC snapshot cutoff** {report.as_of}",
        "",
        "| Planner | Cases passed | Tool matches | Coverage matches | Evidence checks | Fallbacks | Tokens reported | Outcomes passed | Median ms | P95 ms | Tools run |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for score in report.scores:
        total = score.total_cases
        planner = score.planner.replace("_", " ")
        tokens = (
            str(score.reported_tokens) if score.reported_tokens is not None else "—"
        )
        output.append(
            f"| {planner} | {score.cases_passed}/{total} | {score.tool_matches}/{total} "
            f"| {score.coverage_matches}/{total} | {score.evidence_matches}/{score.evidence_checks} "
            f"| {score.fallbacks} | {tokens} | {score.outcomes_passed}/{total} "
            f"| {score.median_ms:.3f} | {score.p95_ms:.3f} | {score.tools_run} |"
        )
    failed = [
        case
        for case in report.cases
        if not (
            case.outcome_passed if case.planner_requested == "fixed" else case.passed
        )
    ]
    if failed:
        output.extend(["", "## Cases to review", ""])
        for case in failed:
            issues = []
            if case.planner_requested != case.planner_used:
                issues.append(f"used {case.planner_used} fallback")
            if not case.tools_match and case.planner_requested != "fixed":
                issues.append(
                    f"expected {', '.join(case.tools_expected)} and got {', '.join(case.tools_used) or 'no tools'}"
                )
            if case.status_expected != case.status:
                issues.append(
                    f"expected {case.status_expected} coverage and got {case.status}"
                )
            elif not case.coverage_matches:
                issues.append("the reviewed coverage note was missing")
            issues.extend(
                f"failed check for {check.label}"
                for check in case.evidence
                if not check.matched
            )
            output.append(
                f"- **{case.case_id}** ({case.planner_requested.replace('_', ' ')}) — {', '.join(issues)}"
            )
    return "\n".join(output) + "\n"
