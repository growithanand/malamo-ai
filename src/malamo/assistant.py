import re
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from malamo.education import Lesson, find_lessons, lessons_for_topics, library
from malamo.evidence import (
    CitedClaim,
    Filing,
    FilingAnswer,
    FilingComparison,
    FilingPassage,
    FinancialReport,
    Investigation,
    Issuer,
    Mode,
    ModelUsage,
    Observation,
    Report,
    ResearchResult,
)
from malamo.explanations import question_metrics
from malamo.filings import SECTION_LABELS, asks_for_market_quote, rank_passages
from malamo.financials import METRIC_LABELS
from malamo.investigation import filing_passages
from malamo.synthesis import citation_issue

type Question = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)
]
type ReportId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
type ResearchWorkflow = Literal["research", "ask", "compare", "investigate"]
type PerformanceMeasure = Literal["sales_growth", "profit_growth", "stock_returns"]

DEFAULT_EXPLORE_MODEL = "gemini-3.8-flash"
MAX_EVIDENCE_PER_KIND = 4
_DISCOVERY_SUBJECT = re.compile(
    r"\b(?:companies|stocks|businesses|issuers|shares|which company)\b", re.I
)
_DISCOVERY_RANKING = re.compile(
    r"\b(?:best|top|highest|strongest|fastest|rank\w*|outperform\w*|gainers|"
    r"(?:performing|doing) well)\b",
    re.I,
)
_WORKSPACE_HELP = re.compile(
    r"\b(?:what (?:can|does) (?:you|malamo|explore|this (?:app|workspace)) (?:do|help|cover)|"
    r"how does (?:malamo|explore|this (?:app|workspace)) work|what data (?:can you|does malamo|do you)|"
    r"how (?:can|do) (?:i|we) (?:start|run) (?:an? )?investigation)\b",
    re.I,
)
_MEASURE_PATTERNS: tuple[tuple[PerformanceMeasure, re.Pattern[str]], ...] = (
    ("sales_growth", re.compile(r"\b(?:revenue|sales)(?: growth)?\b", re.I)),
    (
        "profit_growth",
        re.compile(r"\b(?:profit(?: growth|ability)?|net income|earnings)\b", re.I),
    ),
    (
        "stock_returns",
        re.compile(
            r"\b(?:returns?|gainers|(?:share|stock) prices?|year.to.date)\b", re.I
        ),
    ),
)
_PERFORMANCE_QUESTIONS = {
    "sales_growth": "How did revenue change across the last two fiscal years?",
    "profit_growth": "How did net income change across the last two fiscal years?",
}
_REFERENCE_QUESTION = re.compile(
    r"\b(?:that|those|this|these|it|they|earlier|above|what about)\b", re.I
)
_CHANGE_QUESTION = re.compile(
    r"\b(?:chang\w*|compar\w*|increas\w*|decreas\w*|declin\w*|grew|fell|fall|dropped)\b",
    re.I,
)
_YEAR = re.compile(r"(?<![0-9])(?:19|20)[0-9]{2}(?![0-9])")
_CUTOFF = re.compile(
    r"\b(?:as of|cutoff(?: of)?|filings through)\s+(\d{4}-\d{2}-\d{2})\b", re.I
)
_INTERIM = re.compile(
    r"\b(?:q[1-4]|[1-4]q)\b|\b(?:first|second|third|fourth|this|last|latest)\s+quarter\b",
    re.I,
)
_TEACHING = re.compile(
    r"\b(?:mean(?:s|ing)?|defin\w*|difference|different|example|"
    r"simple terms|same as|always|can (?:a|the|they|it|you)|what (?:is|are)|"
    r"what['’]s|how (?:does|do) .+ work)\b",
    re.I,
)
_FACTUAL = re.compile(
    r"\b(?:what was|what did|how much|why did|did .+ chang\w*|latest|last year|"
    r"report(?:ed)? (?:in|for)|show .+ change|for this company)\b",
    re.I,
)
_EXAMPLE = re.compile(
    r"\b(?:example|same as|always|must mean|does that mean|why can|can .+ but)\b",
    re.I,
)
_MEANING = re.compile(
    r"\b(?:mean(?:s|ing)?|defin\w*|difference|different|example|simple terms)\b", re.I
)
_SELECT_COMPANY = re.compile(
    r"^(?:(?:can|could) we (?:look at|explore|research)|let(?:['’]s| us) "
    r"(?:look at|explore|research)|switch to|select|look at|explore|research)\s+(.+)$",
    re.I,
)
_NAMED_COMPANY = (
    re.compile(
        r"\b(?:what (?:is|was|were|are|about)|what['’]s|how did)\s+(.+?)['’]s\s", re.I
    ),
    re.compile(
        r"\b(?:what|how|why) (?:does|did)\s+(.+?)\s+(?:report|disclose|earn|make|say|sell|generate|spend|change)\b",
        re.I,
    ),
    re.compile(r"^(?:did|was|were|is|has|had)\s+(.+?)['’]s\s", re.I),
    re.compile(
        r"\b(?:for|at)\s+([A-Z][\w.&-]*(?:\s+[A-Z][\w.&-]*){0,3})(?=\s+(?:in|for|as of|today)|[.!?]|$)"
    ),
)
_FORMULAS = {
    "operating_margin": "Operating income divided by revenue.",
    "net_margin": "Net income divided by revenue.",
    "revenue_growth": "Change in revenue divided by the prior period's revenue.",
    "free_cash_flow": "Operating cash flow minus cash capital expenditure.",
}


class UnscopedContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["unscoped"] = "unscoped"


class ReportContextRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["report"] = "report"
    report_id: ReportId


class CompanyContextRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["company"] = "company"
    ticker: str = Field(pattern=r"^[A-Z0-9][A-Z0-9.-]{0,19}$")
    mode: Mode
    as_of: date


class ConversationTurn(BaseModel):
    question: Question
    answer: Annotated[str, Field(max_length=1500)]


class CompanyBrowse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Mode
    query: str = Field(default="", max_length=160)
    # Names beginning with the query, rather than a ranked name/ticker search.
    starts_with: bool = False
    offset: int = Field(default=0, ge=0, le=50_000)
    recent: list[Annotated[str, Field(pattern=r"^[A-Z0-9][A-Z0-9.-]{0,19}$")]] = Field(
        default_factory=list, max_length=6
    )


class IneligibleIssuer(BaseModel):
    issuer: Issuer
    reason: str


class AssistantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    context: Annotated[
        UnscopedContext | ReportContextRef | CompanyContextRef,
        Field(discriminator="kind"),
    ] = Field(default_factory=UnscopedContext)
    question: Question
    prior_questions: list[Question] = Field(default_factory=list, max_length=3)
    # Recent turns, oldest first. Saved conversations fill this on the server
    # from their own history, within the configured context budget.
    history: list[ConversationTurn] = Field(default_factory=list, max_length=24)
    prior_topics: list[Annotated[str, Field(pattern=r"^[a-z-]{1,48}$")]] = Field(
        default_factory=list, max_length=3
    )
    action: Literal[
        "question",
        "overview",
        "figures",
        "filings",
        "company",
        "company_search",
        "company_more",
    ] = "question"
    lookup_mode: Mode | None = None
    browse: CompanyBrowse | None = None
    performance_measure: PerformanceMeasure | None = None
    use_gemini: Annotated[bool, Field(strict=True)] | None = None


class ReportContext(ReportContextRef):
    issuer: Issuer | None
    as_of: date
    mode: Mode
    question: str | None


class CompanyContext(CompanyContextRef):
    issuer: Issuer


class EvidenceLink(BaseModel):
    label: str
    url: str


class AssistantEvidence(BaseModel):
    id: str
    kind: Literal["filing", "figure", "education", "workspace"]
    label: str
    text: str
    sources: list[EvidenceLink]


class ResearchProposal(BaseModel):
    workflow: ResearchWorkflow
    issuer: Issuer
    question: str
    mode: Mode
    as_of: date
    # True when Explore offers research as a next step the user did not ask for.
    optional: bool = False


class AssistantAnswer(BaseModel):
    context: UnscopedContext | ReportContext | CompanyContext
    outcome: Literal[
        "no_evidence",
        "saved_evidence",
        "explained",
        "partial",
        "education",
        "insufficient_coverage",
        "company_selected",
        "company_discovery",
        "workspace_help",
        "clarification",
        "company_list",
        "out_of_scope",
        "error",
    ]
    message: str
    evidence: list[AssistantEvidence] = Field(default_factory=list)
    claims: list[CitedClaim] = Field(default_factory=list)
    model_requests: int = 0
    topic_ids: list[str] = Field(default_factory=list)
    education_version: str | None = None
    hypothetical_example: str | None = None
    research_question: str | None = None
    performance_measure: PerformanceMeasure | None = None
    usage: ModelUsage | None = None
    response_mode: Literal["gemini", "error", "offline", "local"] = "local"
    failure_kind: Literal["provider", "verification"] | None = None
    general_explanation: str | None = None
    companies: list[Issuer] = Field(default_factory=list)
    # SEC-registered companies on the same page that MALAMO cannot research.
    ineligible_companies: list[IneligibleIssuer] = Field(default_factory=list)
    company_total: int | None = None
    browse: CompanyBrowse | None = None
    has_more_companies: bool = False
    proposal: ResearchProposal | None = None
    suggested_report_id: ReportId | None = None


def _asks_for_ranking(question: str) -> bool:
    return bool(
        _DISCOVERY_SUBJECT.search(question) and _DISCOVERY_RANKING.search(question)
    )


def _performance_measure(question: str) -> PerformanceMeasure | None:
    return next(
        (measure for measure, pattern in _MEASURE_PATTERNS if pattern.search(question)),
        None,
    )


def _workspace_intent(
    request: AssistantRequest,
) -> Literal["company_discovery", "workspace_help"] | None:
    if request.action != "question":
        return None
    if _asks_for_ranking(request.question):
        return "company_discovery"
    if (
        _performance_measure(request.question)
        and re.fullmatch(
            r"(?:by |based on )?(?:revenue(?: growth)?|sales(?: growth)?|profit(?: growth)?|"
            r"net income|earnings(?: growth)?|(?:stock |share )?returns?)(?:,? please)?[.!?]?",
            request.question,
            re.I,
        )
        and any(_asks_for_ranking(question) for question in request.prior_questions)
    ):
        return "company_discovery"
    return "workspace_help" if _WORKSPACE_HELP.search(request.question) else None


def company_mention(request: AssistantRequest) -> tuple[str, bool] | None:
    """Return a name or ticker and whether the user is choosing it explicitly."""
    question = request.question.rstrip(".!?").strip()
    if request.action == "company":
        return question, True
    if request.action != "question":
        return None
    if _workspace_intent(request) or asks_for_market_quote(request.question):
        return None
    if match := _SELECT_COMPANY.fullmatch(question):
        return match[1], True
    if lower := re.fullmatch(
        r"(?:(?:what|how) about|tell me about) (.+)", question, re.I
    ):
        candidate = lower[1]
        if candidate.casefold() not in {
            "it",
            "that",
            "this",
            "them",
            "those",
            "the company",
        } and not (
            _YEAR.search(candidate)
            or _FACTUAL.search(candidate)
            or re.search(r"\b(?:their|previous|last|next)\b", candidate, re.I)
            or find_lessons(candidate, [])
        ):
            return candidate, True
    for pattern in _NAMED_COMPANY:
        if match := pattern.search(question):
            candidate = match[1].strip()
            normalized = candidate.casefold()
            if normalized.startswith(("a ", "an ", "the annual", "the quarterly")):
                continue
            if normalized not in {
                "it",
                "they",
                "the company",
                "this company",
                "management",
                "the filing",
                "the report",
                "the business",
                "a company",
                "a business",
            } and not find_lessons(candidate, []):
                return candidate, False
    return None


def _sec_link(url: str) -> bool:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    host = parsed.hostname or ""
    return (
        parsed.scheme == "https"
        and parsed.username is None
        and parsed.password is None
        and (host == "sec.gov" or host.endswith(".sec.gov"))
    )


def _filings(report: Report) -> dict[str, tuple[Filing, FilingPassage]]:
    if isinstance(report, Investigation):
        steps = [
            step
            for step in report.results
            if step.result.issuer == report.issuer
            and step.result.as_of == report.as_of
            and step.result.mode == report.mode
        ]
    elif isinstance(report, FilingAnswer | FilingComparison):
        tool = "ask" if isinstance(report, FilingAnswer) else "compare"
        steps = [ResearchResult(tool=tool, focus=report.question, result=report)]
    else:
        return {}
    evidence = {}
    conflicts = set()
    for filing, passage in filing_passages(steps):
        if filing.period_end <= filing.filed_on <= report.as_of and _sec_link(
            passage.url
        ):
            source = (filing, passage)
            if evidence.setdefault(passage.id, source) != source:
                conflicts.add(passage.id)
    return {key: source for key, source in evidence.items() if key not in conflicts}


def _sources(
    financial: FinancialReport, ids: list[str], issuer: Issuer, as_of: date
) -> list[EvidenceLink]:
    sources = {}
    for evidence_id in ids:
        observation: Observation | None = financial.evidence.get(evidence_id)
        if (
            observation is None
            or observation.issuer_cik != issuer.cik
            or observation.id != evidence_id
            or not observation.period_end <= observation.filing.filed_on <= as_of
        ):
            return []
        filing = observation.filing
        url = observation.statement_url or filing.url
        if not _sec_link(url):
            return []
        sources[url] = EvidenceLink(
            label=f"{filing.form} · {filing.period_end}", url=url
        )
    return list(sources.values())


def _amount(amount: int | Decimal, unit: str) -> str:
    sign = "-" if amount < 0 else ""
    number = f"{Decimal(amount).copy_abs():,f}"
    if "." in number:
        number = number.rstrip("0").rstrip(".")
    return f"{sign}{number}%" if unit == "percent" else f"{sign}${number}"


def _figures(
    report: Report, issuer: Issuer, question: str, include_overview: bool
) -> list[AssistantEvidence]:
    financial = report if isinstance(report, FinancialReport) else None
    if isinstance(report, Investigation):
        financial = next(
            (
                step.result
                for step in report.results
                if isinstance(step.result, FinancialReport)
            ),
            None,
        )
    if (
        financial is None
        or financial.issuer != issuer
        or financial.as_of != report.as_of
        or financial.mode != report.mode
    ):
        return []
    metrics = set(question_metrics(question))
    years = set(_YEAR.findall(question))
    if not metrics and not include_overview:
        return []
    figures = []
    seen = set()
    covered_periods = set()
    if isinstance(report, Investigation) and (
        len(years) != 1 or _CHANGE_QUESTION.search(question)
    ):
        for change in report.metric_changes:
            if change.metric not in METRIC_LABELS or (
                metrics and change.metric not in metrics
            ):
                continue
            if years and not years <= {
                str(change.earlier_end.year),
                str(change.later_end.year),
            }:
                continue
            sources = _sources(
                financial,
                change.earlier_evidence_ids + change.later_evidence_ids,
                issuer,
                report.as_of,
            )
            if (
                not sources
                or not change.earlier_evidence_ids
                or not change.later_evidence_ids
            ):
                continue
            label = METRIC_LABELS[change.metric]
            delta = (
                _amount(change.absolute_change, change.unit)
                if change.unit == "USD"
                else f"{change.absolute_change} percentage points"
            )
            figures.append(
                AssistantEvidence(
                    id=f"change:{change.metric}:{change.earlier_end}:{change.later_end}",
                    kind="figure",
                    label=f"{label} change",
                    text=(
                        f"{label} was {_amount(change.earlier_value, change.unit)} for the "
                        f"fiscal year ended {change.earlier_end} and "
                        f"{_amount(change.later_value, change.unit)} for the fiscal year ended "
                        f"{change.later_end}. The change was {delta}."
                    ),
                    sources=sources,
                )
            )
            seen.add(change.metric)
            covered_periods.update(
                (change.metric, end) for end in (change.earlier_end, change.later_end)
            )
    for period in sorted(
        financial.fiscal_years, key=lambda year: year.end, reverse=True
    ):
        if period.end > report.as_of or (years and str(period.end.year) not in years):
            continue
        for key, label in METRIC_LABELS.items():
            if (
                (metrics and key not in metrics)
                or (key in seen and not years)
                or (key, period.end) in covered_periods
            ):
                continue
            metric = period.metrics.get(key)
            if metric is None or metric.value is None:
                continue
            sources = _sources(financial, metric.evidence_ids, issuer, report.as_of)
            if not sources:
                continue
            figures.append(
                AssistantEvidence(
                    id=f"figure:{key}:{period.end}",
                    kind="figure",
                    label=label,
                    text=(
                        f"{label} was {_amount(metric.value, metric.unit)} for the fiscal year "
                        f"ended {period.end}."
                        + (f" {formula}" if (formula := _FORMULAS.get(key)) else "")
                    ),
                    sources=sources,
                )
            )
            seen.add(key)
    return figures[:MAX_EVIDENCE_PER_KIND]


def _report_answer(
    request: AssistantRequest, report: Report, context: ReportContext
) -> AssistantAnswer:
    result = AssistantAnswer(
        context=context,
        outcome="no_evidence",
        message="The saved report has no matching evidence. You can search filings in Research.",
    )
    cutoff = _CUTOFF.search(request.question)
    if cutoff and cutoff[1] != report.as_of.isoformat():
        result.message = "That cutoff differs from the saved report. Prepare a new investigation to change it."
        return result
    if report.issuer is None:
        result.message = "This report has no verified company to discuss."
        return result

    intent = request.action
    if intent == "question" and request.question.casefold().rstrip(".!?") in {
        "summarize the findings",
        "summarize the report",
    }:
        intent = "overview"
    broad = intent != "question"
    focus = (context.question or "") if intent == "overview" else request.question
    if not broad and _REFERENCE_QUESTION.search(focus):
        prior = (
            request.prior_questions[-1] if request.prior_questions else context.question
        )
        if prior:
            if _YEAR.search(focus):
                prior = _YEAR.sub("", prior)
            focus = f"{focus} {prior}"
    excerpts = _filings(report) if intent != "figures" else {}
    years = set(_YEAR.findall(focus)) if not broad else set()
    if years:
        excerpts = {
            key: (filing, passage)
            for key, (filing, passage) in excerpts.items()
            if str(filing.period_end.year) in years
        }
    selection = (
        [passage for _, passage in excerpts.values()]
        if broad
        else rank_passages(
            [passage for _, passage in excerpts.values()], focus, report.issuer
        )
    )
    filing_evidence = [
        AssistantEvidence(
            id=f"filing:{passage.id}",
            kind="filing",
            label=f"{filing.form} · {SECTION_LABELS[passage.section]} · {filing.period_end}",
            text=" ".join(passage.text.split()),
            sources=[EvidenceLink(label="Open SEC filing", url=passage.url)],
        )
        for passage in selection[:MAX_EVIDENCE_PER_KIND]
        for filing, _ in [excerpts[passage.id]]
    ]
    figures = (
        _figures(
            report,
            report.issuer,
            "" if intent == "figures" else focus,
            broad,
        )
        if intent != "filings"
        else []
    )
    evidence = figures + filing_evidence
    if not evidence:
        return result
    result.evidence = evidence
    result.outcome = "saved_evidence"
    result.message = (
        "Here is the evidence already saved with this report."
        if broad
        else "Here is related material from the saved report. Check the original evidence for context."
    )
    if intent == "overview":
        saved = []
        if isinstance(report, Investigation) and report.synthesis is not None:
            saved = report.synthesis.claims
        elif isinstance(report, FilingAnswer):
            saved = report.claims
        texts = {item.id: item.text for item in filing_evidence}
        for claim in saved[:4]:
            cited = claim.model_copy(
                update={"evidence_id": f"filing:{claim.evidence_id}"}
            )
            if citation_issue([cited], texts) is None:
                result.claims.append(cited)
        if result.claims:
            result.message = (
                "Here are the answer and evidence already saved with this report."
            )
    return result


def _lesson_evidence(lesson: Lesson) -> AssistantEvidence:
    source = library().sources[lesson.source]
    return AssistantEvidence(
        id=f"education:{lesson.id}",
        kind="education",
        label=f"Learning note · {lesson.title}",
        text=lesson.explanation,
        sources=[
            EvidenceLink(
                label=f"{source.publisher} · {source.title} · {lesson.section}",
                url=source.url,
            ),
            *(
                EvidenceLink(label=f"{extra.publisher} · {extra.title}", url=extra.url)
                for extra in (
                    library().sources[key] for key in lesson.additional_sources
                )
            ),
        ],
    )


def _workspace_answer(
    result: AssistantAnswer,
) -> AssistantAnswer:
    if result.outcome == "company_discovery":
        messages = {
            None: (
                "Would you judge performance by sales growth, profit growth, or stock returns? "
                "MALAMO can research annual results for a company you choose. "
                "Market-wide rankings are outside the current workspace."
            ),
            "sales_growth": "Choose a company to see how its sales changed across fiscal years.",
            "profit_growth": "Choose a company to see how its profit changed across fiscal years.",
            "stock_returns": (
                "Stock-return rankings need historical prices. "
                "Here you can explore sales or profit growth using annual filings."
            ),
        }
        result.message = messages[result.performance_measure]
    else:
        result.message = (
            "Explore can explain financial concepts, look up a company, and help you prepare "
            "an investigation of its annual SEC filings. Open a saved report to discuss its figures and sources."
        )
    return result


def answer_assistant(
    request: AssistantRequest,
    report: Report | None,
    *,
    issuer: Issuer | None = None,
    selecting_company: bool = False,
    named_company_question: bool = False,
) -> AssistantAnswer:
    if isinstance(request.context, ReportContextRef):
        if report is None:
            raise ValueError("A saved report is required for report context.")
        context = ReportContext(
            report_id=request.context.report_id,
            issuer=report.issuer,
            as_of=report.as_of,
            mode=report.mode,
            question=None if isinstance(report, FinancialReport) else report.question,
        )
    elif isinstance(request.context, CompanyContextRef):
        if issuer is None:
            raise ValueError("A company context requires a resolved issuer.")
        context = CompanyContext(**request.context.model_dump(), issuer=issuer)
    else:
        context = request.context
    result = AssistantAnswer(
        context=context,
        outcome="insufficient_coverage",
        message="The learning library does not cover that question yet. Try asking about revenue, profit, cash flow, or annual reports.",
    )
    if intent := _workspace_intent(request):
        result.outcome = intent
        result.performance_measure = _performance_measure(request.question)
        return _workspace_answer(result)
    if asks_for_market_quote(request.question):
        result.outcome = "no_evidence"
        result.message = (
            "Live share prices require market data. MALAMO uses SEC filings."
        )
        return result
    if _INTERIM.search(request.question) and not _MEANING.search(request.question):
        result.outcome = "no_evidence"
        result.message = "The research workspace covers annual filings. It cannot answer a question about a specific quarter."
        return result
    if selecting_company:
        result.outcome = "company_selected"
        result.message = "Company selected. Prepare an annual filing investigation when you’re ready."

    teaching = bool(_TEACHING.search(request.question))
    company_facts = named_company_question or bool(
        _FACTUAL.search(request.question) or _YEAR.search(request.question)
    )
    lessons = []
    if selecting_company:
        lessons = find_lessons(request.question, []) if named_company_question else []
        lessons = lessons or lessons_for_topics(request.prior_topics)
    elif request.action == "question":
        lessons = find_lessons(request.question, request.prior_topics)
    if isinstance(context, CompanyContext):
        suggestion = next(
            (
                lesson.research_question
                for lesson in lessons
                if lesson.research_question
            ),
            None,
        )
        focused_question = (
            _PERFORMANCE_QUESTIONS.get(request.performance_measure)
            if selecting_company and request.performance_measure is not None
            else None
        )
        result.research_question = (
            focused_question
            or suggestion
            or (
                "What does the latest annual filing say about the company’s business and products?"
                if selecting_company
                else None
            )
        )
    if selecting_company and not (teaching and named_company_question):
        if named_company_question:
            result.message = "Company selected. A new investigation can look for evidence to answer your question."
        return result

    lesson_question = (
        request.action == "question"
        and (not named_company_question or _MEANING.search(request.question))
        and (
            teaching
            or (not company_facts and (report is None or bool(request.prior_topics)))
        )
    )
    if (
        report is not None
        and not request.prior_questions
        and _REFERENCE_QUESTION.search(request.question)
        and not find_lessons(request.question, [])
    ):
        lesson_question = False
    saved = None
    if (
        report is not None
        and isinstance(context, ReportContext)
        and (not lesson_question or company_facts)
    ):
        saved = _report_answer(request, report, context)
        result.outcome = saved.outcome
        result.message = saved.message
        result.evidence = saved.evidence
        result.claims = saved.claims
    elif company_facts and report is None:
        result.outcome = "no_evidence"
        result.message = "Company figures and findings require a saved report or a new investigation."

    if lesson_question and lessons:
        educational = [_lesson_evidence(lesson) for lesson in lessons]
        # A reviewed explanation is also the zero-call and provider-failure response.
        result.claims = [
            CitedClaim(text=item.text, evidence_id=item.id, quote=item.text)
            for item in educational
        ] + result.claims
        result.evidence = educational + result.evidence
        result.topic_ids = [lesson.id for lesson in lessons]
        result.education_version = library().version
        if _EXAMPLE.search(request.question):
            result.hypothetical_example = next(
                (lesson.example for lesson in lessons if lesson.example), None
            )
        if company_facts and saved is None:
            result.outcome = "partial"
            result.message = "The learning notes explain the concept. Company-specific findings need an investigation."
        elif saved is not None and not saved.evidence:
            result.outcome = "partial"
            result.message = "The learning notes explain the concept. " + saved.message
        else:
            result.outcome = "education"
            result.message = "From the financial learning library."
    elif lesson_question and not lessons and saved is None:
        return result

    return result
