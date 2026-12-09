"""Versioned report-and-trace exports for a separate evaluator.

Both orchestration arms, the adaptive run and the Milestone 0 fixed plan,
export the same shape, so a judge or a human reviewer can compare them on the
same case. Exports hold sanitized tool arguments, evidence references, action
outcomes, stop reasons, timings, attempts and token usage. They never hold
credentials, private model reasoning or the raw prompts sent to Gemini.
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from malamo.agent_store import RunStore
from malamo.evidence import (
    EvidenceRecord,
    FilingAnswer,
    FinancialReport,
    Finding,
    Investigation,
    PartCoverage,
)
from malamo.gemini import estimate_gemini_cost

EXPORT_VERSION = "malamo-research-trace/1"
FIXED_PLAN_WORKFLOW_VERSION = "fixed-plan-v5"


class TraceDecision(BaseModel):
    attempt: int
    purpose: str
    status: str
    finalize_only: bool = False
    visible_evidence_ids: list[str] = Field(default_factory=list)
    full_text_evidence_ids: list[str] = Field(default_factory=list)
    open_gap_ids: list[str] = Field(default_factory=list)
    action: str | None = None
    action_purpose: str | None = None
    gap_id: str | None = None
    rejection: str | None = None
    error: str | None = None
    elapsed_ms: float | None = None
    estimated_input_tokens: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None


class TraceAction(BaseModel):
    action_id: str
    tool: str
    purpose: str
    arguments: dict[str, Any]
    outcome: str
    error_category: str | None = None
    decision_attempt: int | None = None
    input_evidence_ids: list[str] = Field(default_factory=list)
    output_evidence_ids: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    elapsed_ms: float | None = None


class TraceEvent(BaseModel):
    seq: int
    at: str
    type: str
    data: dict[str, Any]


class TraceUsage(BaseModel):
    generation_attempts: int
    generation_attempts_unknown: int = 0
    tool_invocations: int
    sec_reads: int | None = None
    # Upstream SEC request attempts, including retries, behind the logical reads.
    sec_requests: int | None = None
    # Physical requests reserved but never settled: possibly sent.
    sec_requests_uncertain: int | None = None
    # Gemini attempts refused at dispatch, known not sent and not charged.
    generation_attempts_suppressed: int | None = None
    latency_ms: float | None = None
    estimated_input_tokens: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    estimated_cost_usd: Decimal | None = None
    usage_unknown: bool = False


class RunExport(BaseModel):
    export_version: Literal["malamo-research-trace/1"] = EXPORT_VERSION
    exported_at: datetime
    case_id: str | None = None
    run_id: str | None = None
    workflow: Literal["adaptive", "fixed_plan"]
    workflow_version: str
    prompt_versions: list[str]
    configuration: dict[str, Any]
    company: str
    issuer: dict[str, Any] | None
    question: str
    as_of: str
    mode: str
    status: str
    execution_status: str | None
    # Additive in version 1: the run phase and last event sequence number of
    # the single storage snapshot this export was read from.
    phase: str | None = None
    snapshot_seq: int | None = None
    requested_years: list[int] = Field(default_factory=list)
    stop_reason: str | None = None
    collection_stop: str | None = None
    stop_detail: str | None = None
    findings: list[Finding] = Field(default_factory=list)
    parts: list[PartCoverage] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    rejected_findings: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    evidence: list[EvidenceRecord] = Field(default_factory=list)
    decisions: list[TraceDecision] = Field(default_factory=list)
    actions: list[TraceAction] = Field(default_factory=list)
    events: list[TraceEvent] = Field(default_factory=list)
    usage: TraceUsage
    injected_faults: list[str] = Field(default_factory=list)


def export_run(
    store: RunStore,
    run_id: str,
    *,
    case_id: str | None = None,
    injected_faults: list[str] | None = None,
) -> RunExport:
    from malamo.agent import report_view

    # One read transaction: the phase, report view, evidence, attempts,
    # actions and events all describe the same committed state.
    snapshot = store.snapshot(run_id)
    state = snapshot.saved_state
    report = report_view(snapshot)
    agent = report.agent
    assert agent is not None
    events = snapshot.events(run_id)
    attempts = {a.attempt: a for a in snapshot.attempts(run_id)}
    decisions: dict[int, TraceDecision] = {}
    actions: dict[str, TraceAction] = {}
    for event in events:
        data = event.data
        if event.type == "decision_requested":
            attempt = attempts.get(data["attempt"])
            usage = (attempt.usage if attempt else None) or {}
            decisions[data["attempt"]] = TraceDecision(
                attempt=data["attempt"],
                purpose=data["purpose"],
                status=attempt.status if attempt else "reserved",
                finalize_only=data["finalize_only"],
                visible_evidence_ids=data["visible_evidence_ids"],
                full_text_evidence_ids=data["full_text_evidence_ids"],
                open_gap_ids=data["open_gap_ids"],
                estimated_input_tokens=data["estimated_input_tokens"],
                input_tokens=usage.get("input_tokens"),
                output_tokens=usage.get("output_tokens"),
                thinking_tokens=usage.get("thinking_tokens"),
                error=attempt.error if attempt else None,
            )
        elif event.type == "decision_received":
            decision = decisions[data["attempt"]]
            decision.action = data["action"]
            decision.action_purpose = data["purpose"]
            decision.gap_id = data.get("gap_id")
            decision.elapsed_ms = data.get("elapsed_ms")
        elif event.type == "decision_rejected":
            decision = decisions[data["attempt"]]
            decision.action = data.get("action")
            decision.rejection = data["reason"]
        elif event.type == "tool_rejected":
            decision = decisions[data["attempt"]]
            decision.rejection = f"{data['error_category']}: {data['reason']}"
        elif event.type == "tool_duplicate":
            decision = decisions[data["attempt"]]
            decision.rejection = f"duplicate of {data['duplicate_of']}"
        elif event.type == "tool_started":
            visible = decisions.get(data["attempt"])
            actions[data["action_id"]] = TraceAction(
                action_id=data["action_id"],
                tool=data["tool"],
                purpose=data["purpose"],
                arguments=data["arguments"],
                outcome="started",
                decision_attempt=data["attempt"],
                input_evidence_ids=visible.visible_evidence_ids if visible else [],
            )
        elif event.type == "tool_completed":
            action = actions[data["action_id"]]
            action.outcome = data["outcome"]
            action.error_category = data.get("error_category")
            action.output_evidence_ids = data["new_evidence_ids"]
            action.elapsed_ms = data.get("elapsed_ms")
        elif event.type == "tool_discarded":
            actions[data["action_id"]].outcome = "discarded"
    for record in agent.actions:
        if record.action_id in actions:
            actions[record.action_id].gaps = record.gaps
    config = dict(state["config"])
    usage = agent.usage
    return RunExport(
        exported_at=datetime.now(UTC),
        case_id=case_id or state.get("case_id"),
        run_id=run_id,
        workflow="adaptive",
        workflow_version=agent.workflow_version,
        prompt_versions=[agent.prompt_version],
        configuration={**config, "model": agent.model, "ranker": "keyword"},
        company=state["company_query"],
        issuer=report.issuer.model_dump() if report.issuer else None,
        question=report.question,
        as_of=str(report.as_of),
        mode=report.mode,
        status=report.status,
        execution_status=report.execution_status,
        phase=snapshot.phase,
        snapshot_seq=events[-1].seq if events else None,
        requested_years=agent.requested_years,
        stop_reason=agent.stop_reason,
        collection_stop=agent.collection_stop,
        stop_detail=agent.stop_detail,
        findings=agent.findings,
        parts=agent.parts,
        unknowns=agent.unknowns,
        limitations=agent.limitations,
        rejected_findings=agent.rejected_findings,
        notes=report.notes,
        evidence=agent.evidence,
        decisions=list(decisions.values()),
        actions=list(actions.values()),
        events=[TraceEvent(**event.model_dump()) for event in events],
        usage=TraceUsage(
            generation_attempts=usage.generation_attempts,
            generation_attempts_unknown=usage.generation_attempts_unknown,
            tool_invocations=usage.tool_invocations,
            sec_reads=usage.sec_reads,
            sec_requests=usage.sec_requests,
            sec_requests_uncertain=usage.sec_requests_uncertain,
            generation_attempts_suppressed=usage.generation_attempts_suppressed,
            latency_ms=usage.time_used_ms,
            estimated_input_tokens=usage.estimated_input_tokens,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            thinking_tokens=usage.thinking_tokens,
            estimated_cost_usd=usage.estimated_cost_usd,
            usage_unknown=usage.usage_unknown,
        ),
        injected_faults=injected_faults or [],
    )


def _fixed_evidence(report: Investigation) -> list[EvidenceRecord]:
    cik = report.issuer.cik if report.issuer else 0
    records: dict[str, EvidenceRecord] = {}
    for index, step in enumerate(report.results, 1):
        result = step.result
        action_id = f"P{index}"
        if isinstance(result, FinancialReport):
            for observation in result.evidence.values():
                record_id = (
                    f"fact:{observation.filing.accession}:{observation.concept}:"
                    f"{observation.period_end}"
                )
                records.setdefault(
                    record_id,
                    EvidenceRecord(
                        id=record_id,
                        kind="reported_fact",
                        action_id=action_id,
                        issuer_cik=cik,
                        accession=observation.filing.accession,
                        period_start=observation.period_start,
                        period_end=observation.period_end,
                        metric=observation.concept,
                        unit="USD",
                        value=observation.normalized_value,
                        source_url=observation.source.url,
                        source_sha256=observation.source.sha256,
                    ),
                )
            continue
        reviews = (
            [(result.filing, result.passages)]
            if isinstance(result, FilingAnswer)
            else [(review.filing, review.passages) for review in result.filings]
        )
        for filing, passages in reviews:
            if filing is None:
                continue
            for passage in passages:
                record_id = f"doc:{filing.accession}:{passage.id}"
                records.setdefault(
                    record_id,
                    EvidenceRecord(
                        id=record_id,
                        kind="filing_passage",
                        action_id=action_id,
                        issuer_cik=cik,
                        accession=filing.accession,
                        period_end=filing.period_end,
                        section=passage.section,
                        text=passage.text,
                        source_url=passage.url,
                    ),
                )
    for change in report.metric_changes:
        record_id = (
            f"calc:change:{change.metric}:{change.earlier_end}:{change.later_end}"
        )
        records[record_id] = EvidenceRecord(
            id=record_id,
            kind="calculation",
            action_id="finish",
            issuer_cik=cik,
            period_start=change.earlier_end,
            period_end=change.later_end,
            metric=f"change_in_{change.metric}",
            unit=change.unit,
            value=change.absolute_change,
            formula=f"{change.metric} later - earlier",
        )
    return list(records.values())


def export_investigation(
    report: Investigation,
    *,
    case_id: str | None = None,
    latency_ms: float | None = None,
    injected_faults: list[str] | None = None,
    configuration: dict[str, Any] | None = None,
) -> RunExport:
    """Export a Milestone 0 fixed-plan investigation in the shared format."""
    evidence = _fixed_evidence(report)
    findings = [
        Finding(
            kind="calculation",
            part=change.metric.replace("_", " "),
            text=f"{change.metric.replace('_', ' ')} changed by {change.absolute_change} "
            f"{change.unit} from the year ending {change.earlier_end} to the year "
            f"ending {change.later_end}.",
            evidence_ids=[
                f"calc:change:{change.metric}:{change.earlier_end}:{change.later_end}"
            ],
        )
        for change in report.metric_changes
    ]
    by_passage = {
        record.id.rsplit(":", 1)[1]: record.id
        for record in evidence
        if record.kind == "filing_passage"
    }
    for claim in report.synthesis.claims if report.synthesis else []:
        findings.append(
            Finding(
                kind="management_explanation",
                part="summary",
                text=claim.text,
                quote=claim.quote,
                evidence_ids=[by_passage.get(claim.evidence_id, claim.evidence_id)],
            )
        )
    usages = [report.planning_usage] if report.planning_usage else []
    if report.synthesis and report.synthesis.usage:
        usages.append(report.synthesis.usage)
    attempts = int(bool(report.planning_trace and report.planning_trace.attempted))
    attempts += (report.synthesis.request_attempts or 0) if report.synthesis else 0
    costs = [estimate_gemini_cost(usage) for usage in usages]

    def total(name: str) -> int | None:
        values = [getattr(usage, name) for usage in usages]
        return sum(values) if values and None not in values else None

    decisions = []
    if report.planning_trace:
        decisions.append(
            TraceDecision(
                attempt=1,
                purpose="plan",
                status=report.planning_trace.outcome,
                action="plan",
                action_purpose=", ".join(step.tool for step in report.results),
                elapsed_ms=report.planning_trace.elapsed_ms,
                input_tokens=report.planning_usage.input_tokens
                if report.planning_usage
                else None,
            )
        )
    if report.synthesis:
        decisions.append(
            TraceDecision(
                attempt=len(decisions) + 1,
                purpose="synthesis",
                status=report.synthesis.outcome,
                visible_evidence_ids=[
                    by_passage.get(i, i) for i in report.synthesis.evidence_ids or []
                ],
                elapsed_ms=report.synthesis.elapsed_ms,
            )
        )
    actions = [
        TraceAction(
            action_id=f"P{index}",
            tool={"research": "annual_financials", "ask": "filing_search"}.get(
                step.tool, step.tool
            ),
            purpose=step.focus,
            arguments={"focus": step.focus},
            outcome=step.result.status,
            output_evidence_ids=[r.id for r in evidence if r.action_id == f"P{index}"],
            gaps=step.result.notes,
            elapsed_ms=step.elapsed_ms,
        )
        for index, step in enumerate(report.results, 1)
    ]
    prompt_versions = sorted({usage.prompt_version for usage in usages})
    return RunExport(
        exported_at=datetime.now(UTC),
        case_id=case_id,
        workflow="fixed_plan",
        workflow_version=FIXED_PLAN_WORKFLOW_VERSION,
        prompt_versions=prompt_versions,
        configuration=configuration or {"ranker": "keyword"},
        company=report.company_query,
        issuer=report.issuer.model_dump() if report.issuer else None,
        question=report.question,
        as_of=str(report.as_of),
        mode=report.mode,
        status=report.status,
        execution_status=report.execution_status,
        stop_reason=report.interruption.stage if report.interruption else None,
        stop_detail=report.interruption.reason if report.interruption else None,
        findings=findings,
        notes=report.notes,
        evidence=evidence,
        decisions=decisions,
        actions=actions,
        usage=TraceUsage(
            generation_attempts=attempts,
            tool_invocations=len(report.results),
            latency_ms=latency_ms,
            input_tokens=total("input_tokens"),
            output_tokens=total("output_tokens"),
            thinking_tokens=total("thinking_tokens"),
            estimated_cost_usd=sum(costs, Decimal(0))
            if costs and None not in costs
            else None,
            usage_unknown=not usages and attempts > 0,
        ),
        injected_faults=injected_faults or [],
    )


__all__ = ["EXPORT_VERSION", "RunExport", "export_investigation", "export_run"]
