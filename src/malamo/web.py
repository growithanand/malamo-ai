import argparse
import asyncio
import binascii
import hmac
import json
import logging
import os
import random
import re
from base64 import b64decode
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import date
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path
from secrets import token_hex
from threading import Lock
from time import monotonic
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from malamo.agent import resume_run, semantic_search, start_run
from malamo.agent_export import export_run
from malamo.agent_store import Event as RunEvent
from malamo.agent_store import RunBusy, RunNotFound, RunStore, RunStoreError
from malamo.agent_tools import resolve_scope
from malamo.assistant import (
    DEFAULT_EXPLORE_MODEL,
    AssistantAnswer,
    AssistantRequest,
    CompanyBrowse,
    CompanyContext,
    CompanyContextRef,
    IneligibleIssuer,
    PerformanceMeasure,
    Question,
    ReportContext,
    ReportContextRef,
    UnscopedContext,
    answer_assistant,
    company_mention,
)
from malamo.comparison import compare_filings
from malamo.conversations import (
    ConversationError,
    ConversationNotFound,
    ConversationState,
    ConversationStore,
    recent_context,
)
from malamo.evidence import (
    EarlierResearch,
    FilingAnswer,
    FilingComparison,
    FinancialReport,
    Investigation,
    Issuer,
    Mode,
    Report,
)
from malamo.explore import ChosenIssuer, ExploreFailure, explore
from malamo.gemini import (
    DEFAULT_MODEL,
    GeminiBudget,
    GeminiRequestTooLarge,
    gemini_budget,
    usage_meter,
)
from malamo.questions import answer_question
from malamo.report import (
    render_comparison,
    render_filing_answer,
    render_investigation,
    render_markdown,
)
from malamo.report_history import (
    ReportHistoryError,
    list_reports,
    load_report,
    save_report,
)
from malamo.research import research
from malamo.sec import (
    TICKERS_URL,
    FixtureSecSource,
    SecError,
    SecUnavailable,
    browse_issuers,
    find_company,
    open_source,
    rank_issuers,
    read_submissions,
    submissions_url,
)
from malamo.synthesis import add_gemini_synthesis
from malamo.usage import Limits, UsageError, UsageLedger, UsageMeter

type Workflow = Literal["research", "ask", "compare", "investigate"]
type Event = dict[str, object]

STATIC_DIR = Path(__file__).with_name("static")
FIXTURE_DIR = Path("tests/fixtures/sec")
REPORT_DATABASE = Path("reports/history.sqlite")
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
REPORT_TYPES = {
    "research": FinancialReport,
    "ask": FilingAnswer,
    "compare": FilingComparison,
    "investigate": Investigation,
}
REPORT_KINDS = {report_type: kind for kind, report_type in REPORT_TYPES.items()}
LOGGER = logging.getLogger(__name__)


class ResearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    workflow: Workflow
    company: Annotated[str, Field(min_length=1, max_length=160)]
    question: Annotated[str, Field(max_length=600)] = ""
    mode: Mode = "offline"
    as_of: date | None = None
    use_gemini: Annotated[bool, Field(strict=True)] | None = None
    cik: Annotated[int, Field(strict=True, gt=0, le=9_999_999_999)] | None = None
    # A follow-up carries the previous question and its findings as background.
    follow_up: EarlierResearch | None = None

    @model_validator(mode="after")
    def check_workflow(self) -> Self:
        if self.workflow != "research" and not self.question:
            raise ValueError("Enter a research question.")
        if self.mode == "live" and self.cik is None:
            raise ValueError("Select a company from the SEC directory.")
        if self.use_gemini and (
            self.mode != "live" or self.workflow not in {"ask", "investigate"}
        ):
            raise ValueError("Gemini requires a live investigation or filing question.")
        if self.workflow == "investigate" and self.use_gemini is False:
            raise ValueError("Investigations require Gemini.")
        if self.follow_up is not None and self.workflow != "investigate":
            raise ValueError("Follow-up context is only used by investigations.")
        return self


class SaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Workflow
    report: dict[str, object]


class EmptyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


type ContextRef = Annotated[
    UnscopedContext | ReportContextRef | CompanyContextRef,
    Field(discriminator="kind"),
]


class ConversationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    context: ContextRef = Field(default_factory=UnscopedContext)


class ConversationUpdate(BaseModel):
    """Rename a conversation, or attach a company or saved report to it."""

    model_config = ConfigDict(extra="forbid")

    title: (
        Annotated[
            str,
            StringConstraints(strip_whitespace=True, min_length=1, max_length=120),
        ]
        | None
    ) = None
    context: ContextRef | None = None

    @model_validator(mode="after")
    def check_change(self) -> Self:
        if self.title is None and self.context is None:
            raise ValueError("Send a title or a context.")
        return self


class ConversationMessage(BaseModel):
    """One turn in a saved conversation; the server supplies its history."""

    model_config = ConfigDict(extra="forbid")

    question: Question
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
    performance_measure: PerformanceMeasure | None = None
    # Browse the directory from its start instead of continuing the last list.
    restart_browse: bool = False


def _context_ref(context: object) -> dict[str, object]:
    """The stored reference for a reply's context, without display details."""
    if isinstance(context, CompanyContextRef):
        return CompanyContextRef(
            ticker=context.ticker, mode=context.mode, as_of=context.as_of
        ).model_dump(mode="json")
    if isinstance(context, ReportContextRef):
        return {"kind": "report", "report_id": context.report_id}
    return {"kind": "unscoped"}


def _context_label(context: object) -> str | None:
    issuer = getattr(context, "issuer", None)
    return f"{issuer.name} ({issuer.ticker})" if issuer else None


def _gemini_configured() -> bool:
    return bool(
        os.environ.get("GEMINI_API_KEY", "").strip()
        and find_spec("google") is not None
        and find_spec("google.genai") is not None
    )


BROWSE_PAGE = 8
# Directory companies checked for research eligibility when MALAMO picks one.
CHOOSE_CANDIDATES = 12
_choice = random.SystemRandom()


def _live_sec_configured() -> bool:
    agent = os.environ.get("MALAMO_SEC_USER_AGENT", "").strip()
    return bool(agent and agent.isascii() and agent.isprintable())


def _report_data(report: Report) -> dict[str, object]:
    if isinstance(report, FinancialReport):
        markdown = render_markdown(report)
    elif isinstance(report, FilingAnswer):
        markdown = render_filing_answer(report)
    elif isinstance(report, FilingComparison):
        markdown = render_comparison(report)
    else:
        markdown = render_investigation(report)
    data: dict[str, object] = {
        "kind": REPORT_KINDS[type(report)],
        "report": report.model_dump(mode="json"),
        "markdown": markdown,
    }
    if isinstance(report, Investigation):
        trace = report.planning_trace
        if trace and trace.outcome == "fallback":
            data["research_fallback"] = (
                trace.fallback_reason or "Local planning was used."
            )
        elif (
            not report.interruption
            and report.synthesis
            and report.synthesis.outcome
            in {
                "provider_error",
                "incomplete",
                "invalid_format",
                "invalid_citations",
            }
        ):
            data["research_fallback"] = (
                "Gemini did not produce a verified summary. The saved evidence is available."
            )
    return data


def _run_store(report_database: Path) -> RunStore:
    return RunStore(report_database.with_name(f"{report_database.name}.runs.sqlite"))


_RUN_ID = re.compile(r"[a-f0-9]{64}")


class _AgentActivity:
    """Turn committed run events into the workspace's activity stream.

    Each update carries only facts the run has recorded: the resolved issuer
    and filings, each tool call with its stated purpose and outcome, and the
    phase the agent is in.
    """

    def __init__(self, run_id: str, emit: Callable[[Event], None]) -> None:
        self.run_id = run_id
        self.emit = emit
        self.steps: dict[str, dict[str, object]] = {}
        self.scope: dict[str, object] | None = None
        self.phase = "planning"

    def __call__(self, event: RunEvent) -> None:
        data, status = event.data, "running"
        if event.type == "scope_resolved":
            issuer, years = data["issuer"], sorted(data.get("fiscal_years") or [])
            self.scope = {
                "issuer": issuer,
                "as_of": data.get("as_of"),
                "filings": len(data.get("filings") or []),
                "fiscal_years": [years[0], years[-1]] if years else [],
            }
            self.phase = "scoped"
        elif event.type == "tool_started":
            self.steps[data["action_id"]] = {
                "tool": "research" if data["tool"] == "annual_financials" else "ask",
                "focus": data["purpose"],
                "status": "running",
            }
            self.phase = "tool"
        elif event.type == "tool_completed":
            outcome = data["outcome"]
            step = self.steps.setdefault(
                data["action_id"],
                {
                    "tool": "research"
                    if data["tool"] == "annual_financials"
                    else "ask",
                    "focus": "",
                },
            )
            step["status"] = (
                "complete"
                if outcome == "ok"
                else "failed"
                if outcome == "error"
                else "partial"
            )
            step["evidence"] = len(data.get("new_evidence_ids") or [])
            retrieval = data.get("retrieval") or {}
            if retrieval.get("method"):
                step["retrieval"] = retrieval["method"]
        elif event.type == "decision_requested":
            if data["finalize_only"]:
                status = "summarizing"
                self.phase = "finalizing"
            else:
                self.phase = "deciding"
        elif event.type == "final_received":
            status = "summarizing"
            self.phase = "validating"
        elif event.type != "run_resumed":
            return
        self.emit(
            {
                "type": "activity",
                "status": status,
                "planner": "agent",
                "run_id": self.run_id,
                "event": {"seq": event.seq, "type": event.type},
                "phase": self.phase,
                "scope": self.scope,
                "steps": list(self.steps.values()),
            }
        )


def _run_research(
    request: ResearchRequest,
    fixture_dir: Path,
    report_database: Path,
    emit: Callable[[Event], None],
) -> Report:
    model, api_key = None, ""
    if request.use_gemini:
        if not _gemini_configured():
            if request.workflow == "investigate":
                raise SecError(
                    "Investigations require Gemini. Install the Gemini extra, "
                    "configure GEMINI_API_KEY and retry."
                )
            raise SecError("Install the Gemini extra and configure GEMINI_API_KEY.")
        model = os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_MODEL
        api_key = os.environ["GEMINI_API_KEY"].strip()

    company, question, mode = request.company, request.question, request.mode
    emit(
        {
            "type": "activity",
            "status": "planning" if request.workflow == "investigate" else "running",
        }
    )
    with open_source(mode, fixture_dir) as source:
        latest = (
            source.manifest.as_of
            if isinstance(source, FixtureSecSource)
            else date.today()
        )
        as_of = request.as_of or latest
        if as_of > latest:
            raise SecError(f"The filing cutoff must be on or before {latest}.")
        if request.cik is not None:
            # Confirm the selected issuer, its scope and an eligible 10-K
            # before any workflow starts or Gemini is called.
            resolve_scope(company, source, as_of, mode, cik=request.cik)

        if request.workflow == "investigate":
            run_id = token_hex(32)
            emit(
                {
                    "type": "activity",
                    "status": "planning",
                    "planner": "agent",
                    "run_id": run_id,
                }
            )
            runs = _run_store(report_database)
            return start_run(
                runs,
                company,
                question,
                source,
                as_of,
                mode,
                model=model,
                api_key=api_key,
                cik=request.cik,
                run_id=run_id,
                on_event=_AgentActivity(run_id, emit),
                semantic=semantic_search(api_key, runs.path),
                earlier=request.follow_up,
            )
        if request.workflow == "compare":
            return compare_filings(
                company, question, source, as_of, mode, cik=request.cik
            )
        if request.workflow == "research":
            if request.cik is not None:
                return research(company, source, as_of, mode, cik=request.cik)
            index = source.get(TICKERS_URL)
            try:
                ticker, cik = find_company(index, company)
            except ValidationError as exc:
                raise SecError("The SEC ticker index has invalid values.") from exc
            report = research(ticker, source, as_of, mode, cik=cik)
            report.sources.insert(0, index.source)
            return report

        answer = answer_question(
            company, question, source, as_of, mode, cik=request.cik
        )
        if model:
            add_gemini_synthesis(answer, api_key, model)
        return answer


@contextmanager
def _metered(meter: UsageMeter | None) -> Iterator[None]:
    if meter is None:
        yield
        return
    with usage_meter(meter):
        yield


async def _research_events(
    request: ResearchRequest,
    fixture_dir: Path,
    report_database: Path,
    budget: GeminiBudget,
    meter: UsageMeter | None = None,
) -> AsyncIterator[str]:
    queue: asyncio.Queue[Event] = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def emit(event: Event) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, event)

    def run() -> None:
        try:
            with gemini_budget(budget), _metered(meter):
                report = _run_research(request, fixture_dir, report_database, emit)
            event: Event = {"type": "result", **_report_data(report)}
            if isinstance(report, Investigation):
                try:
                    event["report_id"] = save_report(report_database, report)
                    event["saved"] = True
                except ReportHistoryError as exc:
                    event["save_error"] = str(exc)
            emit(event)
        except SecError as exc:
            emit({"type": "error", "message": str(exc)})
        except RunStoreError as exc:
            emit({"type": "error", "message": str(exc)})
        except Exception:
            LOGGER.exception("Research request failed")
            emit(
                {
                    "type": "error",
                    "message": "Could not complete this research request.",
                }
            )

    task = asyncio.create_task(asyncio.to_thread(run))
    while (event := await queue.get())["type"] == "activity":
        yield json.dumps(event, ensure_ascii=False) + "\n"
    yield json.dumps(event, ensure_ascii=False) + "\n"
    await task


def _same_origin(request: Request) -> None:
    """Refuse writes from other sites; browsers send these headers."""
    origin = request.headers.get("origin")
    if request.headers.get("sec-fetch-site") == "cross-site" or (
        origin and origin != f"{request.url.scheme}://{request.headers.get('host')}"
    ):
        raise HTTPException(403, "Use the same MALAMO workspace origin.")


async def _read_body[Model: BaseModel](request: Request, model: type[Model]) -> Model:
    _same_origin(request)
    content_type = (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    )
    if content_type != "application/json":
        raise HTTPException(415, "Send this request as JSON.")
    try:
        return model.model_validate_json(await request.body())
    except ValidationError as exc:
        error = exc.errors(
            include_url=False, include_context=False, include_input=False
        )[0]
        location = ".".join(str(part) for part in error["loc"])
        message = error["msg"].removeprefix("Value error, ")
        raise HTTPException(
            422, f"{location}: {message}" if location else message
        ) from exc


class HealthCheck:
    """Answer /healthz before host and password checks, for the host's probes."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] == "/healthz":
            response = PlainTextResponse("ok", headers={"Cache-Control": "no-store"})
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


class AccessPassword:
    """HTTP Basic authentication with one shared password for a hosted workspace.

    Any user name is accepted; only the password is checked.
    """

    def __init__(self, app: ASGIApp, password: str) -> None:
        self.app = app
        self.password = password.encode()

    def _authorized(self, scope: Scope) -> bool:
        header = dict(scope["headers"]).get(b"authorization", b"")
        scheme, _, value = header.partition(b" ")
        if scheme.lower() != b"basic":
            return False
        try:
            _, _, password = b64decode(value, validate=True).partition(b":")
        except (binascii.Error, ValueError):
            return False
        return hmac.compare_digest(password, self.password)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self._authorized(scope):
            await self.app(scope, receive, send)
            return
        response = PlainTextResponse(
            "Sign in to use this MALAMO workspace.",
            status_code=401,
            headers={"WWW-Authenticate": 'Basic realm="MALAMO", charset="UTF-8"'},
        )
        await response(scope, receive, send)


def create_app(
    fixture_dir: Path = FIXTURE_DIR,
    report_database: Path = REPORT_DATABASE,
    *,
    max_gemini_requests: int | None = None,
    allowed_hosts: Sequence[str] = (),
    access_password: str = "",
    limits: Limits = Limits(),
) -> Starlette:
    budget = GeminiBudget(max_gemini_requests)
    # Token usage persists in the workspace database, so limits survive
    # restarts and apply across every conversation and research run.
    ledger = UsageLedger(report_database)
    conversations = ConversationStore(report_database)
    answering: set[str] = set()
    answering_lock = Lock()

    @lru_cache(maxsize=3)
    def company_index(mode: Mode, cache_hour: int):
        with open_source(mode, fixture_dir) as source:
            latest = (
                source.manifest.as_of
                if isinstance(source, FixtureSecSource)
                else date.today()
            )
            return source.get(TICKERS_URL), latest

    eligibility_cache: dict[tuple[Mode, int, date, int], str | None] = {}

    def research_eligibility(mode: Mode, issuer: Issuer, cutoff: date) -> str | None:
        """None when MALAMO can research the issuer, otherwise the reason."""
        key = (mode, issuer.cik, cutoff, int(monotonic() // 3600))
        if key not in eligibility_cache:
            try:
                with open_source(mode, fixture_dir) as source:
                    resolve_scope(issuer.ticker, source, cutoff, mode, cik=issuer.cik)
                reason = None
            except SecUnavailable as exc:
                raise HTTPException(
                    503, "SEC filings could not be loaded. Try again shortly."
                ) from exc
            except SecError as exc:
                reason = str(exc)
            if len(eligibility_cache) > 5000:
                eligibility_cache.clear()
            eligibility_cache[key] = reason
        return eligibility_cache[key]

    def resolve_explore_company(query: str, mode: Mode, cutoff: date | None):
        if len(query) > 160:
            raise HTTPException(
                422, "Enter a company name or ticker up to 160 characters."
            )
        try:
            index, latest = company_index(mode, int(monotonic() // 3600))
            ticker, cik = find_company(index, query)
            name = next(
                entry["title"]
                for entry in index.data.values()
                if isinstance(entry, dict)
                and entry.get("ticker") == ticker
                and entry.get("cik_str") in {cik, str(cik)}
                and isinstance(entry.get("title"), str)
            )
        except SecError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (StopIteration, ValidationError) as exc:
            raise HTTPException(
                503, "The SEC company index could not verify this issuer."
            ) from exc
        if cutoff is not None and cutoff > latest:
            raise HTTPException(
                422, f"The filing cutoff must be on or before {latest}."
            )
        return CompanyContextRef(
            ticker=ticker, mode=mode, as_of=cutoff or latest
        ), Issuer(ticker=ticker, cik=cik, name=name)

    def config(_request: Request) -> JSONResponse:
        try:
            snapshot = FixtureSecSource(fixture_dir)
        except SecError as exc:
            raise HTTPException(503, str(exc)) from exc
        try:
            ticker_entries = snapshot.get(TICKERS_URL).data.values()
        except SecError:
            ticker_entries = ()
        tickers = sorted(
            {
                entry["ticker"]
                for entry in ticker_entries
                if isinstance(entry, dict) and isinstance(entry.get("ticker"), str)
            }
        )
        return JSONResponse(
            {
                "snapshot_date": snapshot.manifest.as_of.isoformat(),
                "snapshot_tickers": tickers,
                "gemini_configured": _gemini_configured(),
                "live_configured": _live_sec_configured(),
            }
        )

    def live_directory_mode(mode: str) -> Mode:
        if mode not in {"live", "offline"}:
            raise HTTPException(422, "Choose live or offline SEC data.")
        if mode == "live" and not _live_sec_configured():
            raise HTTPException(
                503,
                "Live SEC data is not configured. Set MALAMO_SEC_USER_AGENT.",
            )
        return mode  # type: ignore[return-value]

    def issuer_search(request: Request) -> JSONResponse:
        query = request.query_params.get("q", "").strip()
        mode = live_directory_mode(request.query_params.get("mode", "live"))
        if len(query) > 160:
            raise HTTPException(
                422, "Enter a company name or ticker up to 160 characters."
            )
        try:
            index, _ = company_index(mode, int(monotonic() // 3600))
            issuers = rank_issuers(index, query) if query else []
        except SecError as exc:
            raise HTTPException(
                503, "The SEC company directory is unavailable. Try again shortly."
            ) from exc
        return JSONResponse(
            {
                "query": query,
                "issuers": [issuer.model_dump(mode="json") for issuer in issuers],
            },
            headers={"Cache-Control": "private, max-age=300"},
        )

    def check_issuer(cik: int, ticker: str, mode: Mode, cutoff: date | None):
        with open_source(mode, fixture_dir) as source:
            latest = (
                source.manifest.as_of
                if isinstance(source, FixtureSecSource)
                else date.today()
            )
            as_of = cutoff or latest
            if as_of > latest:
                raise HTTPException(
                    422, f"The filing cutoff must be on or before {latest}."
                )
            try:
                scope, _ = resolve_scope(ticker, source, as_of, mode, cik=cik)
            except SecUnavailable as exc:
                raise HTTPException(
                    503, "SEC filings could not be loaded. Try again shortly."
                ) from exc
            except SecError as exc:
                raise HTTPException(422, str(exc)) from exc
        filing = max(scope.filings, key=lambda item: (item.filed_on, item.accession))
        return {
            "issuer": scope.issuer.model_dump(mode="json"),
            "as_of": as_of.isoformat(),
            "latest_filing": {
                "form": filing.form,
                "filed_on": filing.filed_on.isoformat(),
                "period_end": filing.period_end.isoformat(),
            },
        }

    async def issuer_detail(request: Request) -> JSONResponse:
        params = request.query_params
        mode = live_directory_mode(params.get("mode", "live"))
        ticker = params.get("ticker", "").strip().upper()
        try:
            cik = int(request.path_params["cik"])
            cutoff = (
                date.fromisoformat(params["as_of"]) if params.get("as_of") else None
            )
        except ValueError as exc:
            raise HTTPException(422, "Enter a valid SEC issuer and date.") from exc
        if (
            not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,19}", ticker)
            or not 0 < cik < 10**10
        ):
            raise HTTPException(422, "Select a company from the SEC directory.")
        return JSONResponse(
            await run_in_threadpool(check_issuer, cik, ticker, mode, cutoff),
            headers={"Cache-Control": "no-store"},
        )

    async def start_research(request: Request) -> StreamingResponse:
        payload = await _read_body(request, ResearchRequest)
        if payload.use_gemini is None:
            # An investigation always requests Gemini; if it is not configured
            # the request stops with an explicit error.
            payload = payload.model_copy(
                update={
                    "use_gemini": payload.workflow == "investigate"
                    or bool(
                        payload.mode == "live"
                        and payload.workflow == "ask"
                        and _gemini_configured()
                    )
                }
            )
        return StreamingResponse(
            _research_events(
                payload,
                fixture_dir,
                report_database,
                budget,
                UsageMeter(ledger, "research"),
            ),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store"},
        )

    def report_index(_request: Request) -> JSONResponse:
        try:
            entries = list_reports(report_database)
        except ReportHistoryError as exc:
            raise HTTPException(503, str(exc)) from exc
        return JSONResponse([entry.model_dump(mode="json") for entry in entries])

    def saved_report(report_id: str) -> Report:
        if not re.fullmatch(r"[a-f0-9]{64}", report_id):
            raise HTTPException(404, "The selected report is unavailable.")
        try:
            return load_report(report_database, report_id)
        except ReportHistoryError as exc:
            raise HTTPException(404, str(exc)) from exc

    def report_detail(request: Request) -> JSONResponse:
        report_id = request.path_params["report_id"]
        report = saved_report(report_id)
        data = {"report_id": report_id, **_report_data(report)}
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    def explore_turn(payload: AssistantRequest, meter: UsageMeter | None = None):
        meter = meter or UsageMeter(
            ledger, "explore", request_limit=limits.request_tokens
        )
        if payload.action in {"company_search", "company_more"}:
            answer = live_explore_turn(payload)
            answer.response_mode = "local"
            return answer
        if payload.action == "question":
            if not _gemini_configured():
                raise HTTPException(
                    503,
                    "Gemini is unavailable. Configure GEMINI_API_KEY and install the Gemini extra.",
                )
            if payload.use_gemini is False:
                raise HTTPException(422, "Explore questions require Gemini.")
            try:
                with gemini_budget(budget), usage_meter(meter):
                    return live_explore_turn(payload)
            except GeminiRequestTooLarge as exc:
                raise HTTPException(413, str(exc)) from exc
        answer = local_explore_turn(payload)
        answer.response_mode = "local"
        return answer

    def local_explore_turn(payload: AssistantRequest):
        report = (
            saved_report(payload.context.report_id)
            if isinstance(payload.context, ReportContextRef)
            else None
        )
        current = payload.context
        selected = False
        issuer = None
        named_question = False
        if mention := company_mention(payload):
            name, choose = mention
            mode = payload.lookup_mode or (
                report.mode
                if report is not None
                else current.mode
                if isinstance(current, CompanyContextRef)
                else "live"
            )
            already_attached = (
                not choose
                and report is not None
                and report.issuer is not None
                and name.casefold()
                in {report.issuer.ticker.casefold(), report.issuer.name.casefold()}
            )
            named_question = not choose
            if not already_attached:
                context, issuer = resolve_explore_company(name, mode, None)
                if (
                    choose
                    or report is None
                    or report.issuer is None
                    or report.issuer.cik != issuer.cik
                ):
                    payload = payload.model_copy(
                        update={"context": context, "prior_questions": []}
                    )
                    report = None
                    selected = True
        elif isinstance(current, CompanyContextRef):
            _, issuer = resolve_explore_company(
                current.ticker, current.mode, current.as_of
            )
        answer = answer_assistant(
            payload,
            report,
            issuer=issuer,
            selecting_company=selected,
            named_company_question=named_question,
        )
        return answer

    def live_explore_turn(payload: AssistantRequest) -> AssistantAnswer:
        ref = payload.context
        report = None
        if isinstance(ref, ReportContextRef):
            report = saved_report(ref.report_id)
            scope = ReportContext(
                report_id=ref.report_id,
                issuer=report.issuer,
                mode=report.mode,
                as_of=report.as_of,
                question=getattr(report, "question", None),
            )
        elif isinstance(ref, CompanyContextRef):
            verified, issuer = resolve_explore_company(ref.ticker, ref.mode, ref.as_of)
            scope = CompanyContext(**verified.model_dump(), issuer=issuer)
        else:
            scope = UnscopedContext()
        live_sec = _live_sec_configured()
        mode = payload.lookup_mode or (
            scope.mode
            if isinstance(scope, CompanyContext | ReportContext)
            else "live"
            if live_sec
            else "offline"
        )

        def browse(
            query: str | None, starts_with: bool | None = None
        ) -> AssistantAnswer:
            if mode == "live" and not live_sec:
                raise HTTPException(
                    422, "Live SEC data is unavailable in this workspace."
                )
            previous = (
                payload.browse
                if payload.browse and payload.browse.mode == mode
                else None
            )
            query = (
                query.strip()
                if query is not None
                else previous.query
                if previous
                else ""
            )
            if len(query) > 160:
                raise HTTPException(
                    422, "Enter a company name or ticker up to 160 characters."
                )
            if starts_with is None:
                starts_with = previous.starts_with if previous else False
            starts_with = starts_with and bool(query)
            if (
                previous is None
                or query.casefold() != previous.query.casefold()
                or starts_with != previous.starts_with
            ):
                previous = CompanyBrowse(
                    mode=mode, query=query, starts_with=starts_with
                )
            try:
                index, latest = company_index(mode, int(monotonic() // 3600))
                matches = browse_issuers(index, query, starts_with=starts_with)
            except SecError as exc:
                raise HTTPException(
                    503, "The SEC company directory is unavailable. Try again shortly."
                ) from exc
            cutoff = (
                getattr(scope, "as_of", latest)
                if getattr(scope, "mode", None) == mode
                else latest
            )
            start = min(previous.offset, len(matches))
            page = matches[start : start + BROWSE_PAGE]
            companies, ineligible = [], []
            # Directory entries are SEC registrants; research eligibility needs
            # each issuer's submissions, so only the shown page is checked.
            for issuer in page:
                reason = research_eligibility(mode, issuer, cutoff)
                if reason is None:
                    companies.append(issuer)
                else:
                    ineligible.append(IneligibleIssuer(issuer=issuer, reason=reason))
            end = start + len(page)
            total = len(matches)
            has_more = end < total
            source = (
                "the offline SEC snapshot"
                if mode == "offline"
                else "the SEC company directory"
            )
            if not page:
                message = (
                    f"No companies in {source} match “{query}”. Try another name "
                    "or ticker."
                    if query and not total
                    else f"No more companies in {source} match “{query}”."
                    if query
                    else f"There are no more companies in {source}."
                )
            else:
                scope_text = (
                    f"start with “{query}”"
                    if starts_with
                    else f"match “{query}”"
                    if query
                    else "are listed"
                )
                message = (
                    f"Showing {start + 1}–{end} of {total:,} companies that "
                    f"{scope_text} in {source}"
                    + (
                        " (ranked by match)."
                        if query and not starts_with
                        else " (SEC order)."
                    )
                    + f" {len(companies)} of these can be researched in MALAMO."
                )
                if ineligible:
                    message += (
                        " The rest are SEC-registered but outside MALAMO's research "
                        "scope."
                    )
                if not has_more:
                    message += " That is every match." if query else ""
            return AssistantAnswer(
                context=scope,
                outcome="company_list",
                message=message,
                companies=companies,
                ineligible_companies=ineligible,
                company_total=total,
                browse=CompanyBrowse(
                    mode=mode,
                    query=query,
                    starts_with=starts_with,
                    offset=end,
                    recent=[issuer.ticker for issuer in companies][:6]
                    or previous.recent,
                ),
                has_more_companies=has_more,
            )

        def choose(
            query: str, starts_with: bool, randomly: bool
        ) -> ChosenIssuer | None:
            """Pick a researchable company from the SEC directory."""
            if mode == "live" and not live_sec:
                raise HTTPException(
                    422, "Live SEC data is unavailable in this workspace."
                )
            try:
                index, latest = company_index(mode, int(monotonic() // 3600))
                matches = browse_issuers(index, query, starts_with=starts_with)
            except SecError as exc:
                raise HTTPException(
                    503, "The SEC company directory is unavailable. Try again shortly."
                ) from exc
            cutoff = (
                getattr(scope, "as_of", latest)
                if getattr(scope, "mode", None) == mode
                else latest
            )
            candidates = (
                _choice.sample(matches, min(len(matches), CHOOSE_CANDIDATES))
                if randomly
                else matches[:CHOOSE_CANDIDATES]
            )
            # Eligibility needs each issuer's submissions, so only a bounded
            # number of candidates are checked.
            for issuer in candidates:
                if research_eligibility(mode, issuer, cutoff) is None:
                    return ChosenIssuer(issuer=issuer, matches=len(matches))
            return None

        if payload.action in {"company_search", "company_more"}:
            if payload.action == "company_search":
                # A typed search is a ranked name or ticker search.
                return browse(payload.question, False)
            return browse(None)

        scoped_issuer = getattr(scope, "issuer", None)
        try:
            entries = [
                item
                for item in list_reports(report_database)
                if scoped_issuer is None or item.company == scoped_issuer.ticker
            ][:6]
        except ReportHistoryError:
            entries = []
        saved = {
            f"R{i}": {"id": item.report_id, "kind": item.kind, "company": item.company}
            for i, item in enumerate(entries, 1)
        }

        def resolve(query: str, as_of: date | None, eligible: bool) -> CompanyContext:
            try:
                context, issuer = resolve_explore_company(query, mode, as_of)
                if (
                    as_of is None
                    and scoped_issuer is not None
                    and issuer.cik == scoped_issuer.cik
                    and isinstance(scope, CompanyContext | ReportContext)
                    and scope.mode == mode
                ):
                    context.as_of = scope.as_of
                if eligible:
                    with open_source(mode, fixture_dir) as source:
                        _, filings = read_submissions(
                            source.get(submissions_url(issuer.cik)),
                            issuer.ticker,
                            issuer.cik,
                            context.as_of,
                            source=source,
                            sources=[],
                        )
                    if not filings:
                        raise SecError(
                            "No eligible annual filings are available through that cutoff."
                        )
            except HTTPException as exc:
                raise ExploreFailure(str(exc.detail)) from exc
            except (SecError, ValidationError) as exc:
                raise ExploreFailure(
                    str(exc)
                    if isinstance(exc, SecError)
                    else "The issuer's filing data could not be verified."
                ) from exc
            return CompanyContext(**context.model_dump(), issuer=issuer)

        try:
            return explore(
                payload,
                scope,
                report=report,
                api_key=os.environ["GEMINI_API_KEY"].strip(),
                model=os.environ.get("GEMINI_EXPLORE_MODEL", "").strip()
                or DEFAULT_EXPLORE_MODEL,
                mode=mode,
                live_sec=live_sec,
                saved=saved,
                resolve=resolve,
                browse=browse,
                choose=choose,
                max_output_tokens=limits.explore_output_tokens,
            )
        except ExploreFailure as exc:
            return AssistantAnswer(
                context=scope,
                outcome="error",
                response_mode="error",
                failure_kind="provider" if exc.provider_error else "verification",
                message=str(exc),
                model_requests=exc.attempts,
            )

    async def assistant_turn(request: Request) -> JSONResponse:
        payload = await _read_body(request, AssistantRequest)
        answer = await run_in_threadpool(explore_turn, payload)
        return JSONResponse(
            answer.model_dump(mode="json"), headers={"Cache-Control": "no-store"}
        )

    def conversation_detail(conversation_id: str) -> dict[str, object]:
        summary = conversations.get(conversation_id)
        state = conversations.state(conversation_id)
        return {
            "conversation": summary.model_dump(mode="json"),
            "state": state.model_dump(mode="json"),
            "messages": [
                message.model_dump(mode="json")
                for message in conversations.messages(conversation_id)
            ],
            "answering": conversation_id in answering,
        }

    def verified_context(context: object) -> tuple[dict, str | None, str | None]:
        """A checked context reference, its display label and a chat title."""
        if isinstance(context, ReportContextRef):
            report = saved_report(context.report_id)
            if report.issuer is None:
                return _context_ref(context), None, "About a saved report"
            issuer = report.issuer
            label = f"{issuer.name} ({issuer.ticker})"
            return _context_ref(context), label, f"About {issuer.name}"
        if isinstance(context, CompanyContextRef):
            verified, issuer = resolve_explore_company(
                context.ticker, context.mode, context.as_of
            )
            label = f"{issuer.name} ({issuer.ticker})"
            return _context_ref(verified), label, f"About {issuer.name}"
        return _context_ref(context), None, None

    def create_conversation(body: ConversationCreate) -> dict[str, object]:
        context, label, title = verified_context(body.context)
        state = ConversationState(context=context, context_label=label)
        summary = conversations.create(state, title)
        return conversation_detail(summary.id)

    def update_conversation(
        conversation_id: str, body: ConversationUpdate
    ) -> dict[str, object]:
        if body.title is not None:
            conversations.rename(conversation_id, body.title)
        if body.context is not None:
            state = conversations.state(conversation_id)
            state.context, state.context_label, _ = verified_context(body.context)
            conversations.update_state(conversation_id, state)
        return conversation_detail(conversation_id)

    def conversation_turn(
        conversation_id: str, body: ConversationMessage
    ) -> dict[str, object]:
        with answering_lock:
            if conversation_id in answering:
                raise HTTPException(
                    409, "This chat is still answering. Wait for the reply."
                )
            answering.add(conversation_id)
        try:
            state = conversations.state(conversation_id)
            turns = conversations.turns(conversation_id)
            # Only this conversation's own turns, newest first within budget.
            history = recent_context(
                turns,
                token_budget=limits.context_tokens,
                max_turns=min(limits.context_turns, 24),
            )
            payload = AssistantRequest(
                context=state.context,
                question=body.question,
                action=body.action,
                prior_questions=[turn.question for turn in turns[-3:]],
                history=history,
                prior_topics=state.topics[-3:],
                browse=None if body.restart_browse else state.browse,
                performance_measure=body.performance_measure
                or state.performance_measure,
                lookup_mode=body.lookup_mode,
            )
            meter = UsageMeter(
                ledger,
                "explore",
                conversation_id,
                request_limit=limits.request_tokens,
            )
            answer = explore_turn(payload, meter)
            if answer.response_mode == "error":
                # Failed turns are not stored; the user can retry the question.
                return {
                    "stored": False,
                    "reply": answer.model_dump(mode="json"),
                }
            if answer.browse:
                state.browse = answer.browse.model_dump(mode="json")
            if isinstance(answer.context, CompanyContextRef):
                state.context = _context_ref(answer.context)
                state.context_label = _context_label(answer.context)
            if answer.outcome == "company_discovery":
                state.performance_measure = answer.performance_measure
            if answer.outcome == "company_selected":
                state.performance_measure = None
            if answer.topic_ids:
                state.topics = answer.topic_ids[-3:]
            messages = conversations.record_turn(
                conversation_id,
                question=body.question,
                action=body.action,
                answer=answer,
                state=state,
            )
            return {
                "stored": True,
                "messages": [message.model_dump(mode="json") for message in messages],
                "conversation": conversations.get(conversation_id).model_dump(
                    mode="json"
                ),
                "state": state.model_dump(mode="json"),
            }
        finally:
            with answering_lock:
                answering.discard(conversation_id)

    def conversation_call(function, *args):
        try:
            return function(*args)
        except ConversationNotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        except ConversationError as exc:
            raise HTTPException(503, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    def conversation_index(_request: Request) -> JSONResponse:
        entries = conversation_call(conversations.recent)
        return JSONResponse(
            [entry.model_dump(mode="json") for entry in entries],
            headers={"Cache-Control": "no-store"},
        )

    async def conversation_create(request: Request) -> JSONResponse:
        body = await _read_body(request, ConversationCreate)
        data = await run_in_threadpool(conversation_call, create_conversation, body)
        return JSONResponse(data, status_code=201)

    async def conversation(request: Request) -> JSONResponse:
        conversation_id = request.path_params["conversation_id"]
        if request.method == "GET":
            data = await run_in_threadpool(
                conversation_call, conversation_detail, conversation_id
            )
            return JSONResponse(data, headers={"Cache-Control": "no-store"})
        if request.method == "DELETE":
            _same_origin(request)
            await run_in_threadpool(
                conversation_call, conversations.delete, conversation_id
            )
            return JSONResponse({"status": "deleted"})
        body = await _read_body(request, ConversationUpdate)
        data = await run_in_threadpool(
            conversation_call, update_conversation, conversation_id, body
        )
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    async def conversation_message(request: Request) -> JSONResponse:
        body = await _read_body(request, ConversationMessage)
        data = await run_in_threadpool(
            conversation_call,
            conversation_turn,
            request.path_params["conversation_id"],
            body,
        )
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    def continue_run(run_id: str) -> dict[str, object]:
        if not _RUN_ID.fullmatch(run_id):
            raise HTTPException(404, "The research run is unavailable.")
        try:
            store = _run_store(report_database)
            state = store.state(run_id)

            def source():
                return open_source(state["mode"], fixture_dir)

            api_key = os.environ.get("GEMINI_API_KEY", "").strip()
            with gemini_budget(budget), usage_meter(UsageMeter(ledger, "research")):
                report = resume_run(
                    store,
                    run_id,
                    source,
                    api_key=api_key,
                    semantic=semantic_search(api_key, store.path),
                )
        except RunNotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        except RunBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        except (RunStoreError, SecError) as exc:
            raise HTTPException(503, str(exc)) from exc
        try:
            data = _report_data(report)
        except Exception as exc:
            LOGGER.exception("Could not present resumed run %s", run_id)
            raise HTTPException(
                500,
                "The investigation finished, but its report could not be displayed. "
                "Its evidence is saved.",
            ) from exc
        try:
            data.update(report_id=save_report(report_database, report), saved=True)
        except ReportHistoryError as exc:
            data["save_error"] = str(exc)
        return data

    async def start_run_resume(request: Request) -> JSONResponse:
        await _read_body(request, EmptyRequest)
        return JSONResponse(
            await run_in_threadpool(continue_run, request.path_params["run_id"]),
            headers={"Cache-Control": "no-store"},
        )

    def run_trace(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        if not _RUN_ID.fullmatch(run_id):
            raise HTTPException(404, "The research run is unavailable.")
        try:
            exported = export_run(_run_store(report_database), run_id)
        except RunNotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        except RunStoreError as exc:
            raise HTTPException(503, str(exc)) from exc
        return JSONResponse(
            exported.model_dump(mode="json"), headers={"Cache-Control": "no-store"}
        )

    def usage(_request: Request) -> JSONResponse:
        try:
            tokens = ledger.summary()
        except UsageError as exc:
            raise HTTPException(503, str(exc)) from exc
        return JSONResponse(
            {**budget.snapshot(), "tokens": tokens},
            headers={"Cache-Control": "no-store"},
        )

    def persist_report(payload: SaveRequest) -> str:
        report_type = REPORT_TYPES[payload.kind]
        try:
            if payload.report.keys() - report_type.model_fields.keys():
                raise ValueError("Report fields do not match the report type.")
            report = report_type.model_validate(payload.report)
            _report_data(report)
        except (KeyError, IndexError, ValueError) as exc:
            raise HTTPException(
                422, "Report data does not match the report type."
            ) from exc
        try:
            return save_report(report_database, report)
        except ReportHistoryError as exc:
            raise HTTPException(503, str(exc)) from exc

    async def save(request: Request) -> JSONResponse:
        payload = await _read_body(request, SaveRequest)
        report_id = await asyncio.to_thread(persist_report, payload)
        return JSONResponse({"status": "saved", "report_id": report_id})

    async def error(_request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse({"message": exc.detail}, status_code=exc.status_code)

    return Starlette(
        routes=[
            Route("/api/config", config),
            Route("/api/usage", usage),
            Route("/api/assistant", assistant_turn, methods=["POST"]),
            Route("/api/conversations", conversation_index),
            Route("/api/conversations", conversation_create, methods=["POST"]),
            Route(
                "/api/conversations/{conversation_id}",
                conversation,
                methods=["GET", "PATCH", "DELETE"],
            ),
            Route(
                "/api/conversations/{conversation_id}/messages",
                conversation_message,
                methods=["POST"],
            ),
            Route("/api/issuers", issuer_search),
            Route("/api/issuers/{cik:int}", issuer_detail),
            Route("/api/research", start_research, methods=["POST"]),
            Route("/api/runs/{run_id}", run_trace),
            Route("/api/runs/{run_id}/resume", start_run_resume, methods=["POST"]),
            Route("/api/reports", report_index),
            Route("/api/reports", save, methods=["POST"]),
            Route("/api/reports/{report_id}", report_detail),
            Mount("/", StaticFiles(directory=STATIC_DIR, html=True, check_dir=False)),
        ],
        middleware=[
            Middleware(HealthCheck),
            Middleware(
                TrustedHostMiddleware,
                allowed_hosts=[*LOOPBACK_HOSTS, *allowed_hosts],
            ),
            *(
                [Middleware(AccessPassword, password=access_password)]
                if access_password
                else []
            ),
        ],
        exception_handlers={HTTPException: error},
    )


def _env_list(name: str) -> list[str]:
    return [
        item.strip() for item in os.environ.get(name, "").split(",") if item.strip()
    ]


_LIMIT_SETTINGS = {
    "request_tokens": "MALAMO_REQUEST_TOKEN_LIMIT",
    "explore_output_tokens": "MALAMO_EXPLORE_MAX_OUTPUT_TOKENS",
    "context_tokens": "MALAMO_EXPLORE_CONTEXT_TOKENS",
    "context_turns": "MALAMO_EXPLORE_CONTEXT_TURNS",
}


def _env_limits() -> Limits:
    """Per-request limits from the environment; unset values keep defaults."""
    values = {}
    for field, name in _LIMIT_SETTINGS.items():
        raw = os.environ.get(name, "").strip()
        if raw:
            try:
                values[field] = int(raw.replace("_", ""))
            except ValueError as exc:
                raise ValueError(f"{name} must be a whole number.") from exc
    return Limits(**values)


def main(argv: list[str] | None = None) -> None:
    import uvicorn

    data_dir = os.environ.get("MALAMO_DATA_DIR", "").strip()
    parser = argparse.ArgumentParser(description="Start the MALAMO workspace.")
    parser.add_argument(
        "--host",
        default=os.environ.get("MALAMO_HOST", "").strip() or "127.0.0.1",
        help="Interface to bind. A non-loopback host requires MALAMO_ACCESS_PASSWORD.",
    )
    parser.add_argument(
        "--port", type=int, default=int(os.environ.get("PORT", "") or 8512)
    )
    parser.add_argument("--fixture-dir", type=Path, default=FIXTURE_DIR)
    parser.add_argument(
        "--report-database",
        type=Path,
        default=Path(data_dir) / "history.sqlite" if data_dir else REPORT_DATABASE,
    )
    parser.add_argument(
        "--max-gemini-requests",
        type=int,
        default=int(os.environ["MALAMO_MAX_GEMINI_REQUESTS"])
        if os.environ.get("MALAMO_MAX_GEMINI_REQUESTS", "").strip()
        else None,
        help=(
            "Optionally cap Gemini requests for this workspace process. "
            "Unset by default: spending limits belong to the provider account."
        ),
    )
    args = parser.parse_args(argv)
    if args.max_gemini_requests is not None and args.max_gemini_requests < 0:
        parser.error("--max-gemini-requests must be zero or greater")
    try:
        limits = _env_limits()
    except ValueError as exc:
        parser.error(str(exc))
    password = os.environ.get("MALAMO_ACCESS_PASSWORD", "").strip()
    if args.host not in LOOPBACK_HOSTS and not password:
        parser.error(
            "Set MALAMO_ACCESS_PASSWORD before binding to a non-loopback host."
        )
    uvicorn.run(
        create_app(
            fixture_dir=args.fixture_dir,
            report_database=args.report_database,
            max_gemini_requests=args.max_gemini_requests,
            allowed_hosts=_env_list("MALAMO_ALLOWED_HOSTS"),
            access_password=password,
            limits=limits,
        ),
        host=args.host,
        port=args.port,
        # The host's TLS proxy sets X-Forwarded-Proto, so the same-origin
        # check compares https with https.
        proxy_headers=True,
        forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"),
    )


if __name__ == "__main__":
    main()
