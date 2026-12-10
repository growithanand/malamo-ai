from datetime import date, datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    computed_field,
    model_validator,
)

Mode = Literal["offline", "live"]
Unit = Literal["USD", "percent"]
Status = Literal["complete", "partial", "failed"]
ExecutionStatus = Literal["running", "awaiting_synthesis", "finished", "interrupted"]
FilingSection = Literal["business", "risk_factors", "management_discussion"]
ResearchTool = Literal["research", "ask", "compare"]


class Issuer(BaseModel):
    ticker: str
    cik: int
    name: str


class SourceRecord(BaseModel):
    url: str
    retrieved_at: datetime
    sha256: str


class Filing(BaseModel):
    accession: str = Field(pattern=r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$")
    form: Literal["10-K", "10-K/A"]
    filed_on: date
    period_end: date
    url: str


class Observation(BaseModel):
    issuer_cik: int
    concept: str
    period_start: date
    period_end: date
    unit: Literal["USD"] = "USD"
    original_value: int | Decimal
    normalized_value: int | Decimal
    filing: Filing
    source: SourceRecord
    statement_url: str | None = None

    @property
    def id(self) -> str:
        return (
            f"{self.filing.accession}:{self.concept}:"
            f"{self.period_start}:{self.period_end}:{self.unit}:{self.original_value}"
        )


class Metric(BaseModel):
    value: int | Decimal | None = None
    unit: Unit
    evidence_ids: list[str] = Field(default_factory=list)
    alternative_evidence_ids: list[str] = Field(default_factory=list)
    formula: str | None = None
    note: str | None = None


class FiscalYear(BaseModel):
    start: date | None
    end: date
    metrics: dict[str, Metric]


class FinancialReport(BaseModel):
    schema_version: Literal[1] = 1
    ticker: str
    as_of: date
    mode: Mode
    status: Status = "failed"
    issuer: Issuer | None = None
    fiscal_years: list[FiscalYear] = Field(default_factory=list)
    evidence: dict[str, Observation] = Field(default_factory=dict)
    sources: list[SourceRecord] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


MAX_PASSAGE_LENGTH = 760


class FilingPassage(BaseModel):
    id: str
    section: FilingSection
    url: str
    text: str


class CitedClaim(BaseModel):
    text: str = Field(min_length=8, max_length=450)
    evidence_id: str
    quote: str = Field(min_length=12, max_length=MAX_PASSAGE_LENGTH)


class ModelUsage(BaseModel):
    model: str
    prompt_version: str
    max_output_tokens: int
    thinking_level: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    total_tokens: int | None = None


# Experimental and opt-in (evidence_policy="assessed"). "unassessed" means a
# model did not classify the evidence, so passages alone do not make a report
# complete. Retrieval relevance, evidence sufficiency and answer correctness are
# separate: a relevant passage can be insufficient, and a sufficient answer can
# still be wrong.
type EvidenceSufficiency = Literal[
    "sufficient", "partial", "insufficient", "unassessed"
]
type EvidencePolicy = Literal["retrieval", "assessed"]


class RequestedPart(BaseModel):
    """One part of the question and whether the cited evidence establishes it."""

    part: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=3, max_length=180)
    ]
    status: Literal["supported", "not_in_evidence"]
    evidence_ids: list[str] = Field(default_factory=list, max_length=8)


class FilingAnswer(BaseModel):
    schema_version: Literal[1] = 1
    company_query: str
    question: str
    as_of: date
    mode: Mode
    status: Status = "failed"
    issuer: Issuer | None = None
    filing: Filing | None = None
    passages: list[FilingPassage] = Field(default_factory=list)
    claims: list[CitedClaim] = Field(default_factory=list)
    synthesis: Literal["excerpts", "gemini"] = "excerpts"
    usage: ModelUsage | None = None
    request_attempts: int | None = None
    sources: list[SourceRecord] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    evidence_sufficiency: EvidenceSufficiency | None = None
    requested_parts: list[RequestedPart] | None = None


class FilingReview(BaseModel):
    filing: Filing
    status: Status
    passages: list[FilingPassage] = Field(default_factory=list)
    note: str | None = None


class WordingMatch(BaseModel):
    kind: Literal["repeated", "similar"]
    earlier_id: str
    earlier_text: str
    later_id: str
    later_text: str


class FilingComparison(BaseModel):
    schema_version: Literal[1] = 1
    company_query: str
    question: str
    as_of: date
    mode: Mode
    status: Status = "failed"
    issuer: Issuer | None = None
    filings: list[FilingReview] = Field(default_factory=list)
    matches: list[WordingMatch] = Field(default_factory=list)
    sources: list[SourceRecord] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class PlanStep(BaseModel):
    tool: ResearchTool
    focus: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)
    ]


class ResearchPlan(BaseModel):
    steps: list[PlanStep] = Field(min_length=1, max_length=2)

    @model_validator(mode="after")
    def distinct_tools(self) -> Self:
        if len({step.tool for step in self.steps}) != len(self.steps):
            raise ValueError("A research tool can appear only once.")
        return self


class ResearchResult(BaseModel):
    tool: ResearchTool
    focus: str
    result: FinancialReport | FilingAnswer | FilingComparison
    elapsed_ms: float | None = None


class MetricChange(BaseModel):
    metric: str
    unit: Unit
    earlier_end: date
    earlier_value: int | Decimal
    later_end: date
    later_value: int | Decimal
    absolute_change: int | Decimal
    earlier_evidence_ids: list[str]
    later_evidence_ids: list[str]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def percent_change(self) -> Decimal | None:
        """The relative change of an amount, from a positive base only.

        Ratios change in percentage points, and a percentage of a loss or
        a zero is not meaningful, so those have none.
        """
        if self.unit != "USD":
            return None
        before = Decimal(self.earlier_value)
        if before <= 0:
            return None
        with localcontext(Context(prec=50, rounding=ROUND_HALF_EVEN)):
            change = (Decimal(self.later_value) - before) / before * 100
            return change.quantize(Decimal("0.0001"))


class MetricExplanation(BaseModel):
    metric: str
    passage_id: str
    quote: str
    url: str


class PlanningTrace(BaseModel):
    elapsed_ms: float = 0
    requested_model: str | None = None
    attempted: bool = False
    # "interrupted": a live investigation stopped because Gemini could not plan;
    # no local plan was substituted.
    outcome: Literal["rules", "gemini", "fallback", "provided", "interrupted"] = "rules"
    fallback_reason: str | None = None
    estimated_cost_usd: Decimal | None = None


type SynthesisOutcome = Literal[
    "no_evidence",
    "missing_key",
    "provider_error",
    "incomplete",
    "invalid_format",
    "invalid_citations",
    "abstained",
    "written_with_gaps",
    "written",
]


class InvestigationClaim(CitedClaim):
    url: str
    period_end: date | None = None


class InvestigationSynthesis(BaseModel):
    outcome: SynthesisOutcome
    elapsed_ms: float
    claims: list[InvestigationClaim]
    evidence_ids: list[str] | None = None
    usage: ModelUsage | None = None
    estimated_cost_usd: Decimal | None = None
    request_attempts: int | None = None
    evidence_sufficiency: EvidenceSufficiency | None = None
    requested_parts: list[RequestedPart] | None = None


class InvestigationInterruption(BaseModel):
    """Why a live investigation stopped short of a Gemini-written result.

    Live investigations require Gemini for planning and synthesis. When it is
    unavailable the report says so here instead of substituting local rules;
    evidence already collected is kept, and the report is never complete.
    """

    # "research": an adaptive run stopped while collecting or finalizing.
    stage: Literal["configuration", "planning", "synthesis", "research"]
    reason: str
    retryable: bool = True
    recovery_id: str | None = None


class Investigation(BaseModel):
    schema_version: Literal[1] = 1
    company_query: str
    question: str
    as_of: date
    mode: Mode
    status: Status = "failed"
    execution_status: ExecutionStatus | None = None
    issuer: Issuer | None = None
    # "agent": the adaptive research run chose each tool after reading the
    # previous result (see the agent field).
    planner: Literal["rules", "gemini", "agent"] = "rules"
    results: list[ResearchResult] = Field(default_factory=list)
    metric_changes: list[MetricChange] = Field(default_factory=list)
    metric_explanations: list[MetricExplanation] = Field(default_factory=list)
    planning_usage: ModelUsage | None = None
    planning_trace: PlanningTrace | None = None
    synthesis: InvestigationSynthesis | None = None
    sources: list[SourceRecord] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    evidence_policy: EvidencePolicy | None = None
    evidence_sufficiency: EvidenceSufficiency | None = None
    interruption: InvestigationInterruption | None = None
    agent: "AgentOutcome | None" = None


type Report = FinancialReport | FilingAnswer | FilingComparison | Investigation


class InvestigationProgress(BaseModel):
    schema_version: Literal[1] = 1
    report: Investigation
    plan: ResearchPlan | None = None
    fixture_dir: Path | None = None
    tool_status: Status | None = None
    tool_note_count: int | None = Field(default=None, ge=0)
    evidence_policy: EvidencePolicy = "retrieval"

    @property
    def tools_finished(self) -> bool:
        return self.plan is None or len(self.report.results) == len(self.plan.steps)

    @model_validator(mode="after")
    def completed_steps_match_plan(self) -> Self:
        results = self.report.results
        if self.plan is None:
            if results or self.report.status != "failed":
                raise ValueError(
                    "An investigation without a plan must have failed before execution."
                )
            return self
        if self.report.issuer is None or len(results) > len(self.plan.steps):
            raise ValueError(
                "Investigation progress is inconsistent with the saved plan."
            )
        if (
            not self.tools_finished
            and self.report.execution_status != "interrupted"
            and self.report.status != "failed"
        ):
            raise ValueError(
                "An investigation still collecting evidence cannot have a final status."
            )
        for result, step in zip(results, self.plan.steps):
            if (result.tool, result.focus) != (step.tool, step.focus):
                raise ValueError(
                    "Saved results do not match the corresponding plan steps."
                )
            expected_type = {
                "research": FinancialReport,
                "ask": FilingAnswer,
                "compare": FilingComparison,
            }
            if (
                not isinstance(result.result, expected_type[step.tool])
                or result.result.as_of != self.report.as_of
                or result.result.mode != self.report.mode
                or (
                    result.result.issuer
                    and result.result.issuer.cik != self.report.issuer.cik
                )
            ):
                raise ValueError("Saved evidence does not match the investigation.")
        return self


# Adaptive research. These models describe what a finished or
# interrupted adaptive run returns. The run state itself lives in agent_store.

AgentTool = Literal["annual_financials", "filing_search"]
EvidenceKind = Literal["reported_fact", "calculation", "filing_passage"]
FindingKind = Literal[
    "reported_fact",
    "calculation",
    "filing_statement",
    "management_explanation",
    "interpretation",
]
AgentPhase = Literal["collecting", "finalizing", "finished", "interrupted"]
AgentStopReason = Literal[
    "answered",
    "abstained",
    "configuration",
    "invalid_scope",
    "attempt_budget",
    "deadline",
    "context_limit",
    "model_error",
    "invalid_final",
]
CollectionStop = Literal[
    "model_finished", "no_progress", "tool_budget", "attempt_reserve", "time_reserve"
]


class EvidenceRecord(BaseModel):
    """One committed observation with enough provenance to resolve its source.

    IDs are namespaced by accession, so passage P3 of two different 10-Ks
    yields two distinct records.
    """

    id: str
    kind: EvidenceKind
    action_id: str
    issuer_cik: int
    accession: str | None = None
    form: str | None = None
    period_start: date | None = None
    period_end: date | None = None
    fiscal_year: int | None = None
    metric: str | None = None
    unit: Unit | None = None
    value: int | Decimal | None = None
    formula: str | None = None
    inputs: list[str] = Field(default_factory=list)
    section: FilingSection | None = None
    text: str | None = None
    source_url: str | None = None
    source_sha256: str | None = None
    location: str | None = None


class Finding(BaseModel):
    kind: FindingKind
    text: str
    part: str
    evidence_ids: list[str]
    quote: str | None = None
    requirement_ids: list[str] = Field(default_factory=list)
    # Rendered by Python from the cited, validated records.
    verified: list[str] = Field(default_factory=list)
    # Gemini's validated wording of a reported fact or calculation; the
    # published text of those findings is rendered from the records.
    stated: str | None = None


class PartCoverage(BaseModel):
    part: str
    status: Literal["answered", "partial", "unknown"]
    finding_count: int = 0
    # Set for a requirement recognized in the original question.
    requirement_id: str | None = None
    origin: Literal["question", "model"] = "model"
    detail: str | None = None


class AgentActionRecord(BaseModel):
    action_id: str
    step: int
    tool: AgentTool
    purpose: str
    arguments: dict[str, object]
    outcome: Literal["ok", "partial", "empty", "error", "duplicate", "discarded"]
    error_category: str | None = None
    new_evidence_ids: list[str] = Field(default_factory=list)
    duplicate_of: str | None = None
    gaps: list[str] = Field(default_factory=list)
    elapsed_ms: float | None = None
    # Filing searches: "hybrid", "keyword" or "keyword_fallback".
    retrieval: str | None = None


class AgentUsage(BaseModel):
    generation_attempts: int = 0
    generation_attempts_unknown: int = 0
    generation_attempt_limit: int
    tool_invocations: int = 0
    tool_invocation_limit: int
    time_used_ms: float = 0
    time_limit_ms: float
    sec_reads: int = 0
    sec_read_limit: int
    sec_requests: int | None = None
    # Physical SEC requests reserved but never settled: possibly sent.
    sec_requests_uncertain: int | None = None
    # Gemini attempts reserved but refused at dispatch (known not sent).
    generation_attempts_suppressed: int = 0
    estimated_input_tokens: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    estimated_cost_usd: Decimal | None = None
    usage_unknown: bool = False


class EarlierResearch(BaseModel):
    """The previous question in a follow-up and its validated findings.

    It is background for reading the new question, never evidence: every
    finding in the follow-up must cite evidence gathered in its own run.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question: Annotated[str, Field(min_length=1, max_length=600)]
    findings: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=800)]],
        Field(max_length=12),
    ] = Field(default_factory=list)


class AgentOutcome(BaseModel):
    run_id: str
    workflow_version: str
    prompt_version: str
    model: str | None = None
    phase: AgentPhase
    stop_reason: AgentStopReason | None = None
    collection_stop: CollectionStop | None = None
    stop_detail: str | None = None
    findings: list[Finding] = Field(default_factory=list)
    parts: list[PartCoverage] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    rejected_findings: list[str] = Field(default_factory=list)
    # Gemini's direct answer, kept only when every figure and period in it
    # binds to the evidence behind an accepted finding.
    summary: str | None = None
    # Questions the user might ask next; no figures.
    follow_up_questions: list[str] = Field(default_factory=list)
    evidence: list[EvidenceRecord] = Field(default_factory=list)
    actions: list[AgentActionRecord] = Field(default_factory=list)
    usage: AgentUsage
    requested_years: list[int] = Field(default_factory=list)
    # Set when the run answered a follow-up to an earlier question.
    earlier_research: EarlierResearch | None = None


Investigation.model_rebuild()
