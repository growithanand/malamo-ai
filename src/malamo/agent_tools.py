"""The two SEC capabilities available to the adaptive research run.

Gemini chooses which tool to call and with which arguments. Python owns
everything else: the issuer, the filing cutoff, which fiscal periods and
accessions exist, how many SEC documents may be read, and how results become
evidence with stable IDs and provenance. Tool arguments never name an issuer
or a cutoff, so a model reply cannot widen the scope.
"""

import contextvars
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Annotated, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from malamo.embeddings import Embedder, EmbeddingError, EmbeddingInput, use_embedder
from malamo.evidence import (
    AgentTool,
    EvidenceRecord,
    Filing,
    FilingAnswer,
    FilingSection,
    FinancialReport,
    Issuer,
    Metric,
    Mode,
    SourceRecord,
)
from malamo.filings import (
    SECTION_LABELS,
    FilingPassage,
    extract_passages,
    filing_fiscal_year,
    rank_passages,
    use_retrieval_method,
)
from malamo.questions import locate_annual_filings, review_filing
from malamo.research import research
from malamo.sec import Document, RawDocument, SecError, SecSource

MetricName = Literal[
    "revenue",
    "operating_income",
    "net_income",
    "operating_cash_flow",
    "capital_expenditure",
    "free_cash_flow",
    "operating_margin",
    "net_margin",
    "revenue_growth",
]
REPORTED_METRICS = (
    "revenue",
    "operating_income",
    "net_income",
    "operating_cash_flow",
    "capital_expenditure",
)
DERIVED_METRICS = ("free_cash_flow", "operating_margin", "net_margin", "revenue_growth")
# Derived ratios: a level for one year, never summed into a USD change.
RATIO_METRICS = {"operating_margin", "net_margin", "revenue_growth"}
DEFAULT_METRICS = (*REPORTED_METRICS, "free_cash_flow")
# Upper bounds used to check that a tool fits the remaining logical SEC read
# budget before it starts. Each logical read is one document; LiveSecSource
# may retry it upstream at most three times within the run's deadline.
TOOL_READ_ESTIMATE = {"annual_financials": 4, "filing_search": 3}
ErrorCategory = Literal[
    "invalid_arguments",
    "out_of_scope",
    "sec_unavailable",
    "budget_exhausted",
    "no_match",
]


class ToolRejected(Exception):
    """Arguments that cannot be executed within the validated scope."""

    def __init__(self, category: ErrorCategory, message: str):
        super().__init__(message)
        self.category = category


class FinancialArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fiscal_years: list[int] | None = Field(default=None, min_length=1, max_length=2)
    metrics: list[MetricName] | None = Field(default=None, min_length=1, max_length=8)


class SearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=3, max_length=300)
    ]
    accession: str | None = Field(
        default=None, pattern=r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$"
    )
    fiscal_year: int | None = None
    sections: list[FilingSection] | None = Field(default=None, max_length=3)


class ScopedFiling(BaseModel):
    accession: str
    form: str
    filed_on: date
    period_end: date
    url: str


class RunScope(BaseModel):
    """What the run may touch. Resolved by Python before any model call."""

    issuer: Issuer
    as_of: date
    mode: Mode
    filings: list[ScopedFiling]
    tools: list[AgentTool] = ["annual_financials", "filing_search"]
    # Fiscal years the question asks about, resolved against the eligible
    # filings when the scope is fixed. Tool admission and final validation
    # read them from here; the cutoff (as_of) is a separate limit.
    fiscal_targets: list[int] = []
    unavailable_targets: list[int] = []
    # Names that refer to this issuer, and the SEC directory used to tell
    # other companies apart (stored once in the run store by its hash).
    aliases: list[str] = []
    directory_sha256: str | None = None

    @property
    def fiscal_years(self) -> set[int]:
        # Company Facts labels a fiscal year by its end year, or by the prior
        # calendar year for retailers whose year ends in January or February.
        return {year for filing in self.filings for year in _fiscal_labels(filing)}

    def filing(self, accession: str) -> ScopedFiling | None:
        return next((f for f in self.filings if f.accession == accession), None)


def _fiscal_labels(filing: ScopedFiling) -> set[int]:
    end = filing.period_end
    return {end.year, end.year - 1} if end.month <= 3 else {end.year}


class SecLedger(Protocol):
    """Durable accounting for SEC work, implemented by the runner."""

    def logical(self, url: str) -> int:
        """Reserve one logical read (a budget slot); raise SecError if none."""

    def physical(self, read: int, url: str) -> tuple[Callable[[str], None], float]:
        """Reserve and admit one physical attempt immediately before sending.

        Returns a settle callback and the seconds left; raises SecError (and
        records the attempt as suppressed) when the deadline has passed.
        """

    def finish(self, read: int, status: str) -> None:
        """Record a logical read's outcome."""


@dataclass
class BoundedSource:
    """Count and cap SEC document reads for one run.

    With a ``ledger`` (the adaptive runner), each uncached logical read is
    reserved durably before any request, and every physical attempt (retries
    included) is reserved and admitted against the run's deadline immediately
    before it is sent. A crash therefore leaves each possibly-sent attempt in
    the ledger. A document already read in this process is served from memory
    and takes no slot. Without a ledger, reads are counted in memory.
    """

    source: SecSource
    used: int
    limit: int
    remaining_seconds: Callable[[], float]
    ledger: SecLedger | None = None
    documents: dict[str, Document] = field(default_factory=dict)
    raw: dict[str, RawDocument] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if hasattr(self.source, "remaining"):
            # A live source checks the run deadline before every wait.
            self.source.remaining = self.remaining_seconds  # type: ignore[union-attr]

    def _fetch(self, url: str, read: Callable[[str], Any]) -> Any:
        if self.remaining_seconds() <= 0:
            raise SecError("The run's time limit expired before an SEC read.")
        if self.ledger is None:
            if self.used >= self.limit:
                raise SecError("The run's SEC document budget is exhausted.")
            self.used += 1
            return read(url)
        ledger = self.ledger
        logical = ledger.logical(url)
        self.used += 1
        try:
            if hasattr(self.source, "dispatch"):
                # The source admits each of its own attempts and retries.
                self.source.dispatch = lambda u: ledger.physical(logical, u)  # type: ignore[union-attr]
                try:
                    result = read(url)
                finally:
                    self.source.dispatch = None  # type: ignore[union-attr]
            else:
                settle, _ = ledger.physical(logical, url)
                try:
                    result = read(url)
                except SecError as exc:
                    settle(f"error: {exc}")
                    raise
                settle("ok")
        except SecError:
            ledger.finish(logical, "failed")
            raise
        ledger.finish(logical, "read")
        return result

    def get(self, url: str) -> Document:
        if url not in self.documents:
            self.documents[url] = self._fetch(url, self.source.get)
        return self.documents[url]

    def get_raw(self, url: str) -> RawDocument:
        if url not in self.raw:
            self.raw[url] = self._fetch(url, self.source.get_raw)
        return self.raw[url]


def resolve_scope(
    company: str, source: SecSource, as_of: date, mode: Mode, *, cik: int | None
) -> tuple[RunScope, list[SourceRecord]]:
    sources: list[SourceRecord] = []
    try:
        issuer, filings = locate_annual_filings(
            company, source, as_of, sources, cik=cik
        )
    except ValidationError as exc:
        raise SecError(
            "An SEC document was missing required fields or had invalid values."
        ) from exc
    eligible = [
        ScopedFiling(**filing.model_dump())
        for filing in filings
        if filing.filed_on <= as_of and filing.period_end <= as_of
    ]
    if not eligible:
        raise SecError(
            "No annual 10-K in SEC Submissions was filed by the cutoff date."
        )
    return RunScope(issuer=issuer, as_of=as_of, mode=mode, filings=eligible), sources


def validate_arguments(
    tool: str,
    arguments: dict[str, object],
    scope: RunScope,
    requested_years: list[int] | None = None,
) -> FinancialArgs | SearchArgs:
    """Reject a request before any SEC work if it leaves the validated scope.

    ``requested_years`` are the fiscal years the user's question names. A
    financial comparison must stay within them: two named years must be the
    pair compared, and a single named year must be one of the pair. A filing
    search may read another eligible year as supporting context; the runner
    attributes it in the report.
    """
    if tool not in scope.tools:
        raise ToolRejected("invalid_arguments", f"Unknown tool {tool!r}.")
    model = FinancialArgs if tool == "annual_financials" else SearchArgs
    try:
        args = model.model_validate(arguments)
    except ValidationError as exc:
        error = exc.errors(include_url=False, include_input=False)[0]
        where = ".".join(str(part) for part in error["loc"]) or "arguments"
        raise ToolRejected("invalid_arguments", f"{where}: {error['msg']}") from exc
    allowed = scope.fiscal_years
    requested = sorted(
        set(scope.fiscal_targets if requested_years is None else requested_years)
    )
    if isinstance(args, FinancialArgs):
        args.metrics = sorted(set(args.metrics or DEFAULT_METRICS))
        if not args.fiscal_years and requested:
            args.fiscal_years = _requested_pair(requested, allowed)
        elif args.fiscal_years and len(args.fiscal_years) == 1:
            # Changes need two years, so one named year brings its neighbour.
            pair = requested if args.fiscal_years[0] in requested else []
            args.fiscal_years = (
                _requested_pair(pair, allowed) if len(pair) >= 2 else None
            ) or _requested_pair(args.fiscal_years, allowed)
    if isinstance(args, FinancialArgs) and args.fiscal_years:
        first, second = sorted(args.fiscal_years)
        if second != first + 1:
            raise ToolRejected(
                "invalid_arguments", "Choose two consecutive fiscal years."
            )
        # The earlier year may lack a 10-K. The result then says it is missing.
        if second > scope.as_of.year or second not in allowed:
            raise ToolRejected(
                "out_of_scope",
                f"Fiscal years {first}-{second} are not covered by annual 10-Ks "
                f"filed by {scope.as_of}.",
            )
        if (len(requested) >= 2 and not {first, second} <= set(requested)) or (
            len(requested) == 1 and requested[0] not in {first, second}
        ):
            names = " and ".join(f"fiscal {year}" for year in requested)
            raise ToolRejected(
                "out_of_scope",
                f"The question asks about {names}; fiscal years {first}-{second} "
                "would substitute another comparison window.",
            )
        args.fiscal_years = [first, second]
    if isinstance(args, SearchArgs):
        filing = scope.filing(args.accession) if args.accession else None
        if filing and args.fiscal_year in _fiscal_labels(filing):
            # Naming a filing and its own year is one request, not two.
            args.fiscal_year = None
        if args.accession and args.fiscal_year:
            raise ToolRejected(
                "invalid_arguments",
                "The accession and the fiscal year name different filings.",
            )
        if args.accession and filing is None:
            raise ToolRejected(
                "out_of_scope",
                f"Accession {args.accession} is not an eligible annual 10-K for "
                "this issuer and cutoff.",
            )
        if args.fiscal_year is not None and args.fiscal_year not in allowed:
            raise ToolRejected(
                "out_of_scope",
                f"No eligible annual 10-K covers fiscal {args.fiscal_year} by "
                f"{scope.as_of}.",
            )
        if args.sections:
            args.sections = sorted(set(args.sections))
    return args


def _requested_pair(requested: list[int], allowed: set[int]) -> list[int] | None:
    if len(requested) >= 2:
        return requested[-2:] if requested[-1] == requested[-2] + 1 else None
    year = requested[0]
    for pair in ([year - 1, year], [year, year + 1]):
        if set(pair) <= allowed:
            return pair
    return [year - 1, year]


_KEY_WORD = re.compile(r"[a-z0-9]+")
_KEY_STOP = {"the", "a", "an", "of", "for", "in", "and", "to", "on", "what", "did"}


def action_key(tool: str, args: FinancialArgs | SearchArgs, scope: RunScope) -> str:
    """Identify equivalent requests so duplicates reuse the recorded result."""
    if isinstance(args, FinancialArgs):
        years = ",".join(map(str, sorted(args.fiscal_years or []) or ["latest"]))
        metrics = ",".join(sorted(set(args.metrics or DEFAULT_METRICS)))
        return f"{tool}|{years}|{metrics}"
    filing = _search_filing_key(args, scope)
    words = sorted(set(_KEY_WORD.findall(args.query.lower())) - _KEY_STOP)
    sections = ",".join(args.sections or ["all"])
    return f"{tool}|{filing}|{sections}|{' '.join(words)}"


def record_labels(
    record: EvidenceRecord, evidence: dict[str, EvidenceRecord]
) -> set[int]:
    """Fiscal-year labels of a record.

    A verified label (from Company Facts) is used alone. Without one, a year
    ending in January to March may carry either calendar label. A calculation
    carries the labels of its inputs.
    """
    if record.kind == "calculation" and record.inputs:
        labels: set[int] = set()
        for input_id in record.inputs:
            if input_id in evidence:
                labels |= record_labels(evidence[input_id], evidence)
        if labels:
            return labels
    if record.fiscal_year:
        return {record.fiscal_year}
    if record.period_end:
        end = record.period_end
        return {end.year, end.year - 1} if end.month <= 3 else {end.year}
    return set()


def reusable(
    record: dict[str, Any],
    result: dict[str, Any] | None,
    args: FinancialArgs | SearchArgs,
    evidence: dict[str, EvidenceRecord],
    *,
    equivalent: bool,
) -> bool:
    """Whether a committed action's outcome already satisfies a new request.

    Equivalence of the arguments is not enough: a call that failed (an SEC
    outage) or returned only part of what was asked never suppresses a later
    eligible request. A valid empty search result is reused for an equivalent
    search. A financial result is reused only if its committed evidence holds
    every requested metric for the requested years.
    """
    result = result or {}
    outcome = result.get("outcome")
    if outcome == "error" or outcome is None:
        return False
    if isinstance(args, SearchArgs):
        return equivalent and (
            outcome in {"ok", "partial"}
            or (outcome == "empty" and result.get("error_category") == "no_match")
        )
    if outcome not in {"ok", "partial"}:
        return False
    prior_years = sorted(record.get("arguments", {}).get("fiscal_years") or [])
    if prior_years != sorted(args.fiscal_years or []):
        return False
    years = set(args.fiscal_years or [])
    committed = [evidence[i] for i in result.get("evidence_ids", []) if i in evidence]
    for metric in args.metrics or DEFAULT_METRICS:
        if metric in RATIO_METRICS:
            levels = [r for r in committed if r.metric == metric]
            if not levels or (
                years
                and max(years)
                not in set().union(*(record_labels(r, evidence) for r in levels))
            ):
                return False
            continue
        changes = [r for r in committed if r.metric == f"change_in_{metric}"]
        if not any(years <= record_labels(r, evidence) for r in changes):
            return False
    return True


def _search_filing_key(args: SearchArgs, scope: RunScope) -> str:
    if args.accession:
        return args.accession
    if args.fiscal_year is not None:
        return f"fy{args.fiscal_year}"
    return scope.filings[0].accession


@dataclass
class ToolOutcome:
    status: Literal["ok", "partial", "empty", "error"]
    evidence: list[EvidenceRecord]
    gaps: list[str]
    summary: str
    error_category: ErrorCategory | None = None
    result: FinancialReport | FilingAnswer | None = None
    sources: list[SourceRecord] = field(default_factory=list)
    # How a filing search ranked passages: "hybrid" (keyword + Gemini
    # embeddings, fused), "keyword", or "keyword_fallback" with the reason.
    retrieval: dict[str, Any] | None = None


@dataclass(frozen=True)
class SemanticSearch:
    """Hybrid retrieval (H1) for filing searches: keyword and Gemini embeddings
    fused with Reciprocal Rank Fusion. The embedder caches vectors on disk, so
    a filing is embedded once; wait_seconds bounds how long a search waits for
    a cold filing before falling back to keyword ranking (disclosed)."""

    embedder: Embedder
    wait_seconds: float = 15.0


def run_tool(
    tool: str,
    args: FinancialArgs | SearchArgs,
    scope: RunScope,
    source: BoundedSource,
    action_id: str,
    semantic: SemanticSearch | None = None,
) -> ToolOutcome:
    try:
        if isinstance(args, FinancialArgs):
            return _annual_financials(args, scope, source, action_id)
        return _filing_search(args, scope, source, action_id, semantic)
    except SecError as exc:
        message = str(exc)
        category: ErrorCategory = (
            "budget_exhausted" if "budget" in message else "sec_unavailable"
        )
        return ToolOutcome("error", [], [message], message, category)


def _fact_id(accession: str, metric: str, end: date) -> str:
    return f"fact:{accession}:{metric}:{end}"


def _annual_financials(
    args: FinancialArgs, scope: RunScope, source: BoundedSource, action_id: str
) -> ToolOutcome:
    issuer = scope.issuer
    report = research(
        issuer.ticker,
        source,
        scope.as_of,
        scope.mode,
        cik=issuer.cik,
        fiscal_years=set(args.fiscal_years) if args.fiscal_years else None,
    )
    wanted = list(args.metrics or (*REPORTED_METRICS, "free_cash_flow"))
    gaps = list(report.notes)
    records: dict[str, EvidenceRecord] = {}
    fact_ids: dict[str, str] = {}
    labels = (
        dict(zip([year.end for year in report.fiscal_years], args.fiscal_years))
        if args.fiscal_years and len(report.fiscal_years) == 2
        else {}
    )

    def fact(observation_id: str, metric: str) -> str:
        observation = report.evidence[observation_id]
        record_id = _fact_id(
            observation.filing.accession, metric, observation.period_end
        )
        fact_ids[observation_id] = record_id
        records.setdefault(
            record_id,
            EvidenceRecord(
                id=record_id,
                kind="reported_fact",
                action_id=action_id,
                issuer_cik=observation.issuer_cik,
                accession=observation.filing.accession,
                form=observation.filing.form,
                period_start=observation.period_start,
                period_end=observation.period_end,
                fiscal_year=labels.get(observation.period_end),
                metric=metric,
                unit="USD",
                value=observation.normalized_value,
                source_url=observation.source.url,
                source_sha256=observation.source.sha256,
                location=observation.statement_url
                or f"XBRL {observation.concept}, period ending {observation.period_end}",
            ),
        )
        return record_id

    needed = set(wanted)
    if "free_cash_flow" in needed:
        needed |= {"operating_cash_flow", "capital_expenditure"}
    if "operating_margin" in needed:
        needed |= {"operating_income", "revenue"}
    if "net_margin" in needed:
        needed |= {"net_income", "revenue"}
    if "revenue_growth" in needed:
        needed.add("revenue")
    for year in report.fiscal_years:
        for metric in [m for m in REPORTED_METRICS if m in needed]:
            value = year.metrics.get(metric)
            if value is None or value.value is None or not value.evidence_ids:
                note = value.note if value else None
                gaps.append(
                    f"No eligible {metric.replace('_', ' ')} for the fiscal year ending "
                    f"{year.end}." + (f" {note}" if note else "")
                )
                continue
            fact(value.evidence_ids[0], metric)
        for metric in [m for m in DERIVED_METRICS if m in needed]:
            derived = year.metrics.get(metric)
            if derived is None or derived.value is None:
                continue
            inputs = [fact_ids[i] for i in derived.evidence_ids if i in fact_ids]
            if len(inputs) != len(derived.evidence_ids):
                continue
            records[f"calc:{metric}:{year.end}"] = _calculation(
                f"calc:{metric}:{year.end}",
                action_id,
                issuer,
                metric,
                derived,
                inputs,
                year.start,
                year.end,
                labels.get(year.end),
            )
    years = report.fiscal_years
    if len(years) >= 2 and years[-1].start and years[-2].end:
        earlier, later = years[-2], years[-1]
        for metric in wanted:
            if metric in RATIO_METRICS:
                continue
            before = _year_record(records, metric, earlier.end)
            after = _year_record(records, metric, later.end)
            if before is None or after is None:
                continue
            with localcontext(Context(prec=50)):
                delta = Decimal(after.value) - Decimal(before.value)
            change_id = f"calc:change:{metric}:{earlier.end}:{later.end}"
            records[change_id] = EvidenceRecord(
                id=change_id,
                kind="calculation",
                action_id=action_id,
                issuer_cik=issuer.cik,
                period_start=earlier.end,
                period_end=later.end,
                fiscal_year=after.fiscal_year,
                metric=f"change_in_{metric}",
                unit="USD",
                value=int(delta) if delta == delta.to_integral_value() else delta,
                formula=f"{metric} for year ending {later.end} - {metric} for year "
                f"ending {earlier.end}",
                inputs=[before.id, after.id],
            )
            # The relative change, only from a positive base: a percentage of
            # a loss or a zero is not meaningful.
            base = Decimal(before.value)
            if before.unit == "USD" and base > 0:
                with localcontext(Context(prec=50, rounding=ROUND_HALF_EVEN)):
                    percent = (delta / base * 100).quantize(Decimal("0.0001"))
                percent_id = f"calc:pct_change:{metric}:{earlier.end}:{later.end}"
                records[percent_id] = EvidenceRecord(
                    id=percent_id,
                    kind="calculation",
                    action_id=action_id,
                    issuer_cik=issuer.cik,
                    period_start=earlier.end,
                    period_end=later.end,
                    fiscal_year=after.fiscal_year,
                    metric=f"pct_change_in_{metric}",
                    unit="percent",
                    value=percent,
                    formula=f"({metric} for year ending {later.end} - {metric} for "
                    f"year ending {earlier.end}) / {metric} for year ending "
                    f"{earlier.end} * 100",
                    inputs=[before.id, after.id],
                )
    if not records:
        status = "error" if report.status == "failed" else "empty"
    else:
        status = "ok" if report.status == "complete" and not gaps else "partial"
    ends = ", ".join(str(year.end) for year in years) or "none"
    unavailable = report.status == "failed" and any(
        note.startswith("SEC returned HTTP") or " attempts for " in note
        for note in report.notes
    )
    return ToolOutcome(
        status,
        list(records.values()),
        gaps,
        f"Annual SEC financial facts for fiscal years ending {ends}.",
        None if records else "sec_unavailable" if unavailable else "no_match",
        report,
        report.sources,
    )


def _year_record(
    records: dict[str, EvidenceRecord], metric: str, end: date
) -> EvidenceRecord | None:
    if metric in DERIVED_METRICS:
        return records.get(f"calc:{metric}:{end}")
    return next(
        (
            record
            for record in records.values()
            if record.kind == "reported_fact"
            and record.metric == metric
            and record.period_end == end
        ),
        None,
    )


def _calculation(
    record_id: str,
    action_id: str,
    issuer: Issuer,
    metric: str,
    value: Metric,
    inputs: list[str],
    start: date | None,
    end: date,
    fiscal_year: int | None,
) -> EvidenceRecord:
    return EvidenceRecord(
        id=record_id,
        kind="calculation",
        action_id=action_id,
        issuer_cik=issuer.cik,
        period_start=start,
        period_end=end,
        fiscal_year=fiscal_year,
        metric=metric,
        unit=value.unit,
        value=value.value,
        formula=value.formula,
        inputs=inputs,
    )


def _filing_for_year(
    year: int, scope: RunScope, source: BoundedSource
) -> tuple[ScopedFiling | None, RawDocument | None]:
    """Verify the 10-K for a fiscal year from its DEI tag.

    When the document carries no fiscal-year tag, the SEC Submissions period
    end is accepted only if it identifies a single eligible filing.
    """
    candidates = [f for f in scope.filings if year in _fiscal_labels(f)]
    untagged = []
    for candidate in candidates:
        raw = source.get_raw(candidate.url)
        tagged = filing_fiscal_year(raw)
        if tagged == year:
            return candidate, raw
        if tagged is None:
            untagged.append((candidate, raw))
    if len(candidates) == 1 and len(untagged) == 1:
        return untagged[0]
    return None, None


def _embed_passages(semantic: SemanticSearch, passages: list[FilingPassage]) -> str:
    """Make sure the filing's passage vectors are cached; return a fallback reason.

    Embedding runs on a worker thread so the wait is bounded. A search that
    gives up keeps the worker running: it finishes warming the cache, within
    the embedder's own request budget, for the next search of this filing.
    """
    inputs = [
        EmbeddingInput("document", passage.text, SECTION_LABELS[passage.section])
        for passage in passages
    ]
    pool = ThreadPoolExecutor(1)
    future = pool.submit(
        contextvars.copy_context().run, semantic.embedder.embed, inputs
    )
    pool.shutdown(wait=False)
    try:
        future.result(timeout=max(semantic.wait_seconds, 0))
    except FutureTimeout:
        return f"embedding the filing took longer than {semantic.wait_seconds:g} s"
    except EmbeddingError as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001 - any failure falls back, disclosed
        return f"embedding failed ({type(exc).__name__})"
    return ""


def _ranked(
    search: Callable[[], Any],
    semantic: SemanticSearch | None,
    passages: list[FilingPassage],
) -> tuple[Any, dict[str, Any]]:
    """Run a search with hybrid retrieval, or with keyword ranking as fallback."""
    if semantic is None:
        return search(), {"method": "keyword"}
    usage = semantic.embedder.usage if hasattr(semantic.embedder, "usage") else None
    before = (usage.requests, usage.cache_hits) if usage else (0, 0)
    reason = _embed_passages(semantic, passages)
    if not reason:
        try:
            with (
                use_retrieval_method("hybrid_keyword_dense"),
                use_embedder(semantic.embedder),
            ):
                result = search()
        except EmbeddingError as exc:
            reason = str(exc)
        else:
            info: dict[str, Any] = {"method": "hybrid"}
            if usage:
                info["embedding_requests"] = usage.requests - before[0]
                info["embedding_cache_hits"] = usage.cache_hits - before[1]
            return result, info
    return search(), {"method": "keyword_fallback", "reason": reason}


def _filing_search(
    args: SearchArgs,
    scope: RunScope,
    source: BoundedSource,
    action_id: str,
    semantic: SemanticSearch | None = None,
) -> ToolOutcome:
    issuer = scope.issuer
    filing: ScopedFiling | None
    document: RawDocument | None = None
    if args.accession:
        filing = scope.filing(args.accession)
    elif args.fiscal_year is not None:
        filing, document = _filing_for_year(args.fiscal_year, scope, source)
        if filing is None:
            message = f"Could not verify an annual 10-K for fiscal {args.fiscal_year}."
            return ToolOutcome("error", [], [message], message, "out_of_scope")
    else:
        filing = scope.filings[0]
    assert filing is not None
    if document is None:
        document = source.get_raw(filing.url)
    sources: list[SourceRecord] = []
    record = Filing(**filing.model_dump())
    extracted = extract_passages(document)
    if args.sections:
        if document.source not in sources:
            sources.append(document.source)
        candidates = [p for p in extracted if p.section in args.sections]
        passages, retrieval = _ranked(
            lambda: rank_passages(
                candidates,
                args.query,
                issuer,
                sections=set(args.sections),
                original_question=args.query,
            ),
            semantic,
            candidates,
        )
        note = (
            None
            if passages
            else ("The requested filing sections did not provide a close match.")
        )
    else:

        def review_once():
            # A fresh source list per attempt, so a fallback does not double it.
            attempt_sources: list[SourceRecord] = []
            review = review_filing(
                record, args.query, issuer, source, attempt_sources, document=document
            )
            return review, attempt_sources

        (review, sources), retrieval = _ranked(review_once, semantic, extracted)
        passages, note = review.passages, review.note
    answer = FilingAnswer(
        company_query=issuer.ticker,
        issuer=issuer,
        question=args.query,
        as_of=scope.as_of,
        mode=scope.mode,
        status="complete" if passages and not note else "partial",
        filing=record,
        passages=passages,
        sources=sources,
        notes=[note] if note else [],
    )
    evidence = [
        EvidenceRecord(
            id=f"doc:{filing.accession}:{passage.id}",
            kind="filing_passage",
            action_id=action_id,
            issuer_cik=issuer.cik,
            accession=filing.accession,
            form=filing.form,
            period_end=filing.period_end,
            section=passage.section,
            text=passage.text,
            source_url=passage.url,
            source_sha256=document.source.sha256,
            location=f"{passage.section} passage {passage.id}",
        )
        for passage in passages
    ]
    gaps = (
        [f"{note} (query: {args.query!r}, filing {filing.accession})"] if note else []
    )
    summary = (
        f"{len(evidence)} passage(s) from the 10-K for the year ending "
        f"{filing.period_end} ({filing.accession})."
    )
    if retrieval["method"] == "keyword_fallback":
        summary += " Semantic search was unavailable; keyword ranking only."
    return ToolOutcome(
        "ok" if evidence and not gaps else ("partial" if evidence else "empty"),
        evidence,
        gaps,
        summary,
        None if evidence else "no_match",
        answer,
        sources,
        retrieval,
    )
