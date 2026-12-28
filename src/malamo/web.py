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
from dataclasses import dataclass
from datetime import UTC, date, datetime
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
from starlette.datastructures import MutableHeaders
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
    delete_report,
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
from malamo.sessions import (
    SESSION_HEADER,
    RateLimiter,
    SessionPolicy,
    SessionStore,
    SessionStoreError,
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


def _comparison_installed() -> bool:
    return find_spec("a2a") is not None and find_spec("langgraph") is not None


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
    run_id: str | None = None,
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
            run_id = run_id or token_hex(32)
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


class SessionFull(Exception):
    """A guest session already holds as many records of a kind as it may."""


class SessionEnded(Exception):
    """The visitor's session ended while its request was still running."""


async def _research_events(
    request: ResearchRequest,
    fixture_dir: Path,
    report_database: Path,
    budget: GeminiBudget,
    meter: UsageMeter | None = None,
    *,
    keep: Callable[[Report], dict[str, object]],
    run_id: str | None = None,
    finished: Callable[[], None] | None = None,
) -> AsyncIterator[str]:
    """Stream a research run; ``keep`` saves an investigation for its session."""
    queue: asyncio.Queue[Event] = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def emit(event: Event) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, event)

    def run() -> None:
        try:
            with gemini_budget(budget), _metered(meter):
                report = _run_research(
                    request, fixture_dir, report_database, emit, run_id
                )
            event: Event = {"type": "result", **_report_data(report)}
            if isinstance(report, Investigation):
                event.update(keep(report))
            emit(event)
        except SessionEnded as exc:
            emit({"type": "error", "message": str(exc)})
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
        finally:
            if finished is not None:
                finished()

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


# The largest saved report is tens of kilobytes; anything far beyond that is
# refused before it is held in memory or written to the database.
MAX_BODY_BYTES = 1_000_000


async def _bounded_body(request: Request) -> bytes:
    too_large = HTTPException(413, "This request is too large.")
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise too_large
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise too_large
    return bytes(body)


async def _read_body[Model: BaseModel](request: Request, model: type[Model]) -> Model:
    _same_origin(request)
    content_type = (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    )
    if content_type != "application/json":
        raise HTTPException(415, "Send this request as JSON.")
    body = await _bounded_body(request)
    try:
        return model.model_validate_json(body)
    except ValidationError as exc:
        error = exc.errors(
            include_url=False, include_context=False, include_input=False
        )[0]
        location = ".".join(str(part) for part in error["loc"])
        message = error["msg"].removeprefix("Value error, ")
        raise HTTPException(
            422, f"{location}: {message}" if location else message
        ) from exc


@dataclass(frozen=True)
class AbuseLimits:
    """Request limits for a public workspace, per client address and overall.

    The overall limits hold however many sessions or addresses a visitor
    uses; the per-address limits keep one visitor from using them all.
    """

    sessions_per_hour: int = 20
    sessions_per_hour_total: int = 400
    research_per_hour: int = 12
    research_per_hour_total: int = 120
    research_at_once: int = 3
    # A comparison runs two investigations, so a few a day fit the Gemini limit.
    comparisons_per_hour: int = 3
    comparisons_per_day_total: int = 6
    explore_per_hour: int = 60
    explore_per_hour_total: int = 1200
    lookups_per_hour: int = 600
    # Stored records one guest session may hold at once.
    reports_per_session: int = 50
    chats_per_session: int = 100


class ActiveResearch:
    """Research requests in progress: a few overall, one per session.

    Entries expire on their own after a run's longest possible time, so a
    request that never reports back cannot hold a slot.
    """

    def __init__(self, at_once: int, *, stale_seconds: float = 300.0):
        self.at_once = at_once
        self.stale = stale_seconds
        self._started: dict[str, float] = {}
        self._lock = Lock()

    def start(self, session: str) -> str | None:
        """None when the request may run, otherwise why not."""
        now = monotonic()
        with self._lock:
            self._started = {
                key: at for key, at in self._started.items() if now - at < self.stale
            }
            if session in self._started:
                return "Your previous research request is still running."
            if len(self._started) >= self.at_once:
                return (
                    "MALAMO is busy with other research right now. Try again in a "
                    "minute."
                )
            self._started[session] = now
            return None

    def finish(self, session: str) -> None:
        with self._lock:
            self._started.pop(session, None)


_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; "
    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


class SecurityHeaders:
    """Browser protections for every response.

    The session token lives in the tab's storage, so scripts are limited to
    MALAMO's own files and the page cannot be framed by another site.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_headers(message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("Content-Security-Policy", _CONTENT_SECURITY_POLICY)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", "no-referrer")
                headers.setdefault("X-Frame-Options", "DENY")
            await send(message)

        await self.app(scope, receive, with_headers)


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
    session_policy: SessionPolicy = SessionPolicy(),
    abuse: AbuseLimits = AbuseLimits(),
    client_ip_header: str = "",
    daily_gemini_requests: int | None = None,
    operator_token: str = "",
) -> Starlette:
    # Token usage persists in the workspace database, so limits survive
    # restarts and apply across every conversation and research run.
    ledger = UsageLedger(report_database)

    def day_exhausted() -> bool:
        if daily_gemini_requests is None:
            return False
        try:
            return ledger.requests_today() >= daily_gemini_requests
        except UsageError:
            return True  # Without the ledger, spending cannot be bounded.

    budget = GeminiBudget(max_gemini_requests, day_exhausted=day_exhausted)
    conversations = ConversationStore(report_database)
    sessions = SessionStore(report_database, session_policy)
    answering: set[str] = set()
    answering_lock = Lock()
    active_research = ActiveResearch(abuse.research_at_once)
    hour = 3600.0
    limiters = {
        "session": RateLimiter(abuse.sessions_per_hour, hour),
        "session-all": RateLimiter(abuse.sessions_per_hour_total, hour),
        "research": RateLimiter(abuse.research_per_hour, hour),
        "research-all": RateLimiter(abuse.research_per_hour_total, hour),
        "compare": RateLimiter(abuse.comparisons_per_hour, hour),
        "compare-all": RateLimiter(abuse.comparisons_per_day_total, 24 * hour),
        "explore": RateLimiter(abuse.explore_per_hour, hour),
        "explore-all": RateLimiter(abuse.explore_per_hour_total, hour),
        "lookup": RateLimiter(abuse.lookups_per_hour, hour),
    }
    header_name = client_ip_header.strip().lower()

    def client_address(request: Request) -> str:
        # Behind a proxy, only a header the proxy itself sets can be trusted.
        if header_name and (value := request.headers.get(header_name, "").strip()):
            return value[:64]
        return request.client.host if request.client else "unknown"

    def throttle(
        request: Request,
        kind: str,
        message: str = "Too many requests from this workspace. Try again later.",
    ) -> None:
        """Refuse a request over its per-address or overall hourly limit."""
        overall = limiters.get(f"{kind}-all")
        if not limiters[kind].allow(client_address(request)) or (
            overall is not None and not overall.allow("*")
        ):
            raise HTTPException(429, message)

    def purge(key: str) -> None:
        """Delete every record a session created."""
        for conversation_id in sessions.items(key, "conversation"):
            try:
                conversations.delete(conversation_id)
            except ConversationNotFound:
                pass
        if run_ids := sessions.items(key, "run"):
            store = _run_store(report_database)
            for run_id in run_ids:
                store.delete(run_id)
        for report_id in sessions.items(key, "report"):
            # Identical reports share an ID; another session may still hold it.
            if not sessions.shared(key, "report", report_id):
                delete_report(report_database, report_id)
        sessions.release(key)

    def sweep() -> None:
        with sessions.sweeping() as due:
            if not due:
                return
            for key in sessions.expired():
                try:
                    purge(key)
                except (
                    ConversationError,
                    ReportHistoryError,
                    RunStoreError,
                    SessionStoreError,
                ):
                    LOGGER.warning("Could not delete an expired session's records.")

    def visitor(request: Request) -> str:
        """The caller's live session key; every user record is scoped to it."""
        try:
            if sessions.due_for_sweep():
                sweep()
            key = sessions.resolve(request.headers.get(SESSION_HEADER))
        except SessionStoreError as exc:
            raise HTTPException(503, str(exc)) from exc
        if key is None:
            raise HTTPException(
                401,
                "This guest session has ended. Its chats and reports are no longer "
                "available.",
            )
        return key

    def require_owner(key: str, kind, item: str, missing: str) -> None:
        if not sessions.owns(key, kind, item):
            # The same answer as a missing record: an ID alone reveals nothing.
            raise HTTPException(404, missing)

    def discard(key: str, report_id: str) -> None:
        """Remove a report saved just as its session ended, unless still held."""
        try:
            if not sessions.shared(key, "report", report_id):
                delete_report(report_database, report_id)
        except (ReportHistoryError, SessionStoreError):
            LOGGER.warning("Could not discard a report from an ended session.")

    def room_for(key: str, kind, limit: int, noun: str) -> None:
        """Refuse a new record once a session holds as many as it may."""
        if len(sessions.items(key, kind)) >= limit:
            raise SessionFull(
                f"This guest session already holds {limit} {noun}. Delete some or "
                "end the session to start again."
            )

    def adopt(key: str, kind, item: str) -> None:
        """Record a new item for a session that is still live."""
        if not sessions.alive(key):
            raise SessionEnded(
                "This guest session ended before the request finished, so its "
                "result was discarded."
            )
        sessions.own(key, kind, item)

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
                "comparison_configured": _comparison_installed(),
                "session": {
                    "idle_minutes": round(session_policy.idle_seconds / 60),
                    "max_hours": round(session_policy.max_seconds / 3600, 1),
                },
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
        visitor(request)
        throttle(request, "lookup")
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
        await run_in_threadpool(visitor, request)
        throttle(request, "lookup")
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
        key = await run_in_threadpool(visitor, request)
        throttle(request, "research")
        if reason := active_research.start(key):
            raise HTTPException(429, reason)
        run_id = None
        try:
            if payload.workflow == "investigate":
                # Owned before it starts, so its progress and resume are scoped.
                run_id = token_hex(32)
                await run_in_threadpool(sessions.own, key, "run", run_id)
        except SessionStoreError as exc:
            active_research.finish(key)
            raise HTTPException(503, str(exc)) from exc

        def keep(report: Report) -> dict[str, object]:
            report_id = None
            try:
                room_for(key, "report", abuse.reports_per_session, "saved reports")
                report_id = save_report(report_database, report)
                adopt(key, "report", report_id)
            except SessionEnded:
                if report_id:
                    discard(key, report_id)
                if run_id:
                    _run_store(report_database).delete(run_id)
                raise
            except (ReportHistoryError, SessionStoreError, SessionFull) as exc:
                return {"save_error": str(exc)}
            return {"report_id": report_id, "saved": True}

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
                run_id=run_id,
                keep=keep,
                finished=lambda: active_research.finish(key),
            ),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store"},
        )

    async def start_comparison(request: Request) -> StreamingResponse:
        if not _comparison_installed():
            raise HTTPException(503, "Company comparisons are not installed here.")
        # Imported here because the agent libraries are optional.
        from malamo.comparison_agent import ComparisonError
        from malamo.web_comparison import (
            ComparisonRequest,
            compare_companies,
            comparison_view,
        )

        payload = await _read_body(request, ComparisonRequest)
        key = await run_in_threadpool(visitor, request)
        live_directory_mode("live")
        if not _gemini_configured():
            raise HTTPException(503, "Company comparisons require Gemini.")
        throttle(request, "lookup")
        details = await asyncio.gather(
            *(
                run_in_threadpool(check_issuer, c.cik, c.ticker, "live", None)
                for c in payload.companies
            )
        )
        issuers = [Issuer.model_validate(detail["issuer"]) for detail in details]
        throttle(
            request,
            "compare",
            "The limit for live comparisons is reached for now. The example "
            "comparisons stay available.",
        )
        if reason := active_research.start(key):
            raise HTTPException(429, reason)
        queue: asyncio.Queue[Event] = asyncio.Queue()
        loop = asyncio.get_running_loop()

        def emit(event: Event) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, event)

        def run() -> None:
            try:
                comparison = compare_companies(
                    payload.question,
                    issuers,
                    lambda company, text: emit(
                        {"type": "activity", "company": company, "message": text}
                    ),
                    api_key=os.environ["GEMINI_API_KEY"].strip(),
                    model=os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_MODEL,
                    run_store=_run_store(report_database).path,
                    budget=budget,
                    meter=UsageMeter(ledger, "research"),
                    fixture_dir=fixture_dir,
                    sources=open_source,
                )
                emit({"type": "result", "comparison": comparison_view(comparison)})
            except ComparisonError as exc:
                emit({"type": "error", "message": str(exc)})
            except Exception:
                LOGGER.exception("Comparison request failed")
                emit(
                    {"type": "error", "message": "Could not complete this comparison."}
                )
            finally:
                active_research.finish(key)

        async def events() -> AsyncIterator[str]:
            event: Event = {"type": "activity"}
            while event["type"] == "activity":
                event = await queue.get()
                yield json.dumps(event, ensure_ascii=False) + "\n"

        # The run ends on its own, also when the visitor leaves the page.
        loop.run_in_executor(None, run)
        return StreamingResponse(
            events(),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store"},
        )

    def session_reports(key: str):
        owned = sessions.items(key, "report")
        return [
            item for item in list_reports(report_database) if item.report_id in owned
        ]

    def report_index(request: Request) -> JSONResponse:
        key = visitor(request)
        try:
            entries = session_reports(key)
        except (ReportHistoryError, SessionStoreError) as exc:
            raise HTTPException(503, str(exc)) from exc
        return JSONResponse(
            [entry.model_dump(mode="json") for entry in entries],
            headers={"Cache-Control": "no-store"},
        )

    def saved_report(key: str, report_id: str) -> Report:
        if not re.fullmatch(r"[a-f0-9]{64}", report_id):
            raise HTTPException(404, "The selected report is unavailable.")
        require_owner(key, "report", report_id, "The selected report is unavailable.")
        try:
            return load_report(report_database, report_id)
        except ReportHistoryError as exc:
            raise HTTPException(404, str(exc)) from exc

    def report_detail(request: Request) -> JSONResponse:
        key = visitor(request)
        report_id = request.path_params["report_id"]
        report = saved_report(key, report_id)
        data = {"report_id": report_id, **_report_data(report)}
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    def explore_turn(
        payload: AssistantRequest, key: str, meter: UsageMeter | None = None
    ):
        meter = meter or UsageMeter(
            ledger, "explore", request_limit=limits.request_tokens
        )
        if payload.action in {"company_search", "company_more"}:
            answer = live_explore_turn(payload, key)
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
                    return live_explore_turn(payload, key)
            except GeminiRequestTooLarge as exc:
                raise HTTPException(413, str(exc)) from exc
        answer = local_explore_turn(payload, key)
        answer.response_mode = "local"
        return answer

    def local_explore_turn(payload: AssistantRequest, key: str):
        report = (
            saved_report(key, payload.context.report_id)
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

    def live_explore_turn(payload: AssistantRequest, key: str) -> AssistantAnswer:
        ref = payload.context
        report = None
        if isinstance(ref, ReportContextRef):
            report = saved_report(key, ref.report_id)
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
                for item in session_reports(key)
                if scoped_issuer is None or item.company == scoped_issuer.ticker
            ][:6]
        except (ReportHistoryError, SessionStoreError):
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
        key = await run_in_threadpool(visitor, request)
        throttle(request, "explore" if payload.action == "question" else "lookup")
        answer = await run_in_threadpool(explore_turn, payload, key)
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

    def verified_context(
        key: str, context: object
    ) -> tuple[dict, str | None, str | None]:
        """A checked context reference, its display label and a chat title."""
        if isinstance(context, ReportContextRef):
            report = saved_report(key, context.report_id)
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

    def owned_chat(key: str, conversation_id: str) -> str:
        if not sessions.owns(key, "conversation", conversation_id):
            raise ConversationNotFound("The selected chat is unavailable.")
        return conversation_id

    def create_conversation(key: str, body: ConversationCreate) -> dict[str, object]:
        context, label, title = verified_context(key, body.context)
        try:
            room_for(key, "conversation", abuse.chats_per_session, "chats")
        except SessionFull as exc:
            raise HTTPException(429, str(exc)) from exc
        state = ConversationState(context=context, context_label=label)
        summary = conversations.create(state, title)
        try:
            adopt(key, "conversation", summary.id)
        except SessionEnded:
            conversations.delete(summary.id)
            raise ConversationNotFound("This guest session has ended.") from None
        return conversation_detail(summary.id)

    def update_conversation(
        key: str, conversation_id: str, body: ConversationUpdate
    ) -> dict[str, object]:
        owned_chat(key, conversation_id)
        if body.title is not None:
            conversations.rename(conversation_id, body.title)
        if body.context is not None:
            state = conversations.state(conversation_id)
            state.context, state.context_label, _ = verified_context(key, body.context)
            conversations.update_state(conversation_id, state)
        return conversation_detail(conversation_id)

    def conversation_turn(
        key: str, conversation_id: str, body: ConversationMessage
    ) -> dict[str, object]:
        owned_chat(key, conversation_id)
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
            answer = explore_turn(payload, key, meter)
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
            if not sessions.alive(key):
                # The session ended while Gemini answered: store nothing.
                raise ConversationNotFound("This guest session has ended.")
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
        except (ConversationError, SessionStoreError) as exc:
            raise HTTPException(503, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    def session_chats(key: str):
        owned = sessions.items(key, "conversation")
        return [entry for entry in conversations.recent() if entry.id in owned]

    def conversation_index(request: Request) -> JSONResponse:
        key = visitor(request)
        entries = conversation_call(session_chats, key)
        return JSONResponse(
            [entry.model_dump(mode="json") for entry in entries],
            headers={"Cache-Control": "no-store"},
        )

    async def conversation_create(request: Request) -> JSONResponse:
        body = await _read_body(request, ConversationCreate)
        key = await run_in_threadpool(visitor, request)
        data = await run_in_threadpool(
            conversation_call, create_conversation, key, body
        )
        return JSONResponse(data, status_code=201)

    def read_chat(key: str, conversation_id: str) -> dict[str, object]:
        return conversation_detail(owned_chat(key, conversation_id))

    def delete_chat(key: str, conversation_id: str) -> None:
        conversations.delete(owned_chat(key, conversation_id))
        sessions.disown(key, "conversation", conversation_id)

    async def conversation(request: Request) -> JSONResponse:
        conversation_id = request.path_params["conversation_id"]
        if request.method == "GET":
            key = await run_in_threadpool(visitor, request)
            data = await run_in_threadpool(
                conversation_call, read_chat, key, conversation_id
            )
            return JSONResponse(data, headers={"Cache-Control": "no-store"})
        if request.method == "DELETE":
            _same_origin(request)
            key = await run_in_threadpool(visitor, request)
            await run_in_threadpool(
                conversation_call, delete_chat, key, conversation_id
            )
            return JSONResponse({"status": "deleted"})
        body = await _read_body(request, ConversationUpdate)
        key = await run_in_threadpool(visitor, request)
        data = await run_in_threadpool(
            conversation_call, update_conversation, key, conversation_id, body
        )
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    async def conversation_message(request: Request) -> JSONResponse:
        body = await _read_body(request, ConversationMessage)
        key = await run_in_threadpool(visitor, request)
        throttle(request, "explore" if body.action == "question" else "lookup")
        data = await run_in_threadpool(
            conversation_call,
            conversation_turn,
            key,
            request.path_params["conversation_id"],
            body,
        )
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    def continue_run(key: str, run_id: str) -> dict[str, object]:
        if not _RUN_ID.fullmatch(run_id):
            raise HTTPException(404, "The research run is unavailable.")
        require_owner(key, "run", run_id, "The research run is unavailable.")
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
        report_id = None
        try:
            room_for(key, "report", abuse.reports_per_session, "saved reports")
            report_id = save_report(report_database, report)
            adopt(key, "report", report_id)
            data.update(report_id=report_id, saved=True)
        except SessionEnded as exc:
            if report_id:
                discard(key, report_id)
            _run_store(report_database).delete(run_id)
            raise HTTPException(401, str(exc)) from exc
        except (ReportHistoryError, SessionStoreError, SessionFull) as exc:
            data["save_error"] = str(exc)
        return data

    async def start_run_resume(request: Request) -> JSONResponse:
        await _read_body(request, EmptyRequest)
        key = await run_in_threadpool(visitor, request)
        throttle(request, "research")
        if reason := active_research.start(key):
            raise HTTPException(429, reason)
        try:
            data = await run_in_threadpool(
                continue_run, key, request.path_params["run_id"]
            )
        finally:
            active_research.finish(key)
        return JSONResponse(
            data,
            headers={"Cache-Control": "no-store"},
        )

    def run_trace(request: Request) -> JSONResponse:
        key = visitor(request)
        run_id = request.path_params["run_id"]
        if not _RUN_ID.fullmatch(run_id):
            raise HTTPException(404, "The research run is unavailable.")
        require_owner(key, "run", run_id, "The research run is unavailable.")
        try:
            exported = export_run(_run_store(report_database), run_id)
        except RunNotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        except RunStoreError as exc:
            raise HTTPException(503, str(exc)) from exc
        return JSONResponse(
            exported.model_dump(mode="json"), headers={"Cache-Control": "no-store"}
        )

    def usage(request: Request) -> JSONResponse:
        # App-wide statistics are for the operator, not for guest visitors.
        supplied = request.headers.get("authorization", "").removeprefix("Bearer ")
        if not operator_token or not hmac.compare_digest(
            supplied.encode(), operator_token.encode()
        ):
            raise HTTPException(404, "Not found.")
        try:
            tokens = ledger.summary()
        except UsageError as exc:
            raise HTTPException(503, str(exc)) from exc
        return JSONResponse(
            {**budget.snapshot(), "tokens": tokens},
            headers={"Cache-Control": "no-store"},
        )

    def persist_report(key: str, payload: SaveRequest) -> str:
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
            room_for(key, "report", abuse.reports_per_session, "saved reports")
        except SessionFull as exc:
            raise HTTPException(429, str(exc)) from exc
        try:
            report_id = save_report(report_database, report)
            adopt(key, "report", report_id)
        except SessionEnded as exc:
            discard(key, report_id)
            raise HTTPException(401, str(exc)) from exc
        except (ReportHistoryError, SessionStoreError) as exc:
            raise HTTPException(503, str(exc)) from exc
        return report_id

    async def save(request: Request) -> JSONResponse:
        payload = await _read_body(request, SaveRequest)
        key = await run_in_threadpool(visitor, request)
        report_id = await asyncio.to_thread(persist_report, key, payload)
        return JSONResponse({"status": "saved", "report_id": report_id})

    def session_info(key: str) -> dict[str, object]:
        expiry = sessions.expires_at(key)
        idle, latest = expiry if expiry else (0.0, 0.0)
        return {
            "idle_minutes": round(session_policy.idle_seconds / 60),
            "expires_at": datetime.fromtimestamp(min(idle, latest), UTC).isoformat(),
            "ends_at": datetime.fromtimestamp(latest, UTC).isoformat(),
        }

    def new_session(request: Request) -> dict[str, object]:
        throttle(request, "session")
        try:
            sweep()
            if sessions.active_count() >= session_policy.max_active:
                raise HTTPException(
                    503, "MALAMO has too many visitors right now. Try again shortly."
                )
            token = sessions.create()
            key = sessions.resolve(token)
        except SessionStoreError as exc:
            raise HTTPException(503, str(exc)) from exc
        return {"token": token, **session_info(key or "")}

    async def session(request: Request) -> JSONResponse:
        if request.method == "POST":
            await _read_body(request, EmptyRequest)
            data = await run_in_threadpool(new_session, request)
            return JSONResponse(
                data, status_code=201, headers={"Cache-Control": "no-store"}
            )
        if request.method == "DELETE":
            _same_origin(request)
            key = await run_in_threadpool(visitor, request)

            def end() -> None:
                sessions.end(key)  # Access stops before the records go.
                try:
                    purge(key)
                except (
                    ConversationError,
                    ReportHistoryError,
                    RunStoreError,
                    SessionStoreError,
                ):
                    # The sweep retries; the session is already unusable.
                    LOGGER.warning("Could not delete an ended session's records.")

            await run_in_threadpool(end)
            return JSONResponse(
                {"status": "ended"}, headers={"Cache-Control": "no-store"}
            )
        key = await run_in_threadpool(visitor, request)
        data = await run_in_threadpool(session_info, key)
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    async def error(_request: Request, exc: HTTPException) -> JSONResponse:
        body: dict[str, object] = {"message": exc.detail}
        if exc.status_code == 401:
            body["code"] = "session_ended"
        return JSONResponse(body, status_code=exc.status_code)

    return Starlette(
        routes=[
            Route("/api/config", config),
            Route("/api/session", session, methods=["GET", "POST", "DELETE"]),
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
            Route("/api/compare", start_comparison, methods=["POST"]),
            Route("/api/runs/{run_id}", run_trace),
            Route("/api/runs/{run_id}/resume", start_run_resume, methods=["POST"]),
            Route("/api/reports", report_index),
            Route("/api/reports", save, methods=["POST"]),
            Route("/api/reports/{report_id}", report_detail),
            Mount("/", StaticFiles(directory=STATIC_DIR, html=True, check_dir=False)),
        ],
        middleware=[
            Middleware(SecurityHeaders),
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


def _env_session_policy() -> SessionPolicy:
    """Guest session lifetime from the environment; unset values keep defaults."""
    values = {}
    for field, name, unit in (
        ("idle_seconds", "MALAMO_SESSION_IDLE_MINUTES", 60),
        ("max_seconds", "MALAMO_SESSION_MAX_HOURS", 3600),
    ):
        raw = os.environ.get(name, "").strip()
        if raw:
            try:
                amount = float(raw)
            except ValueError as exc:
                raise ValueError(f"{name} must be a number.") from exc
            if amount <= 0:
                raise ValueError(f"{name} must be greater than zero.")
            values[field] = amount * unit
    return SessionPolicy(**values)


def main(argv: list[str] | None = None) -> None:
    import uvicorn

    data_dir = os.environ.get("MALAMO_DATA_DIR", "").strip()
    parser = argparse.ArgumentParser(description="Start the MALAMO workspace.")
    parser.add_argument(
        "--host",
        default=os.environ.get("MALAMO_HOST", "").strip() or "127.0.0.1",
        help=(
            "Interface to bind. A non-loopback host requires MALAMO_ACCESS_PASSWORD "
            "or MALAMO_PUBLIC_ACCESS=1."
        ),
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
    parser.add_argument(
        "--daily-gemini-requests",
        type=int,
        default=int(os.environ.get("MALAMO_DAILY_GEMINI_REQUESTS", "").strip() or 500),
        help=(
            "Gemini requests allowed per UTC day across restarts (default 500). "
            "Counted from the persistent usage ledger."
        ),
    )
    args = parser.parse_args(argv)
    if args.max_gemini_requests is not None and args.max_gemini_requests < 0:
        parser.error("--max-gemini-requests must be zero or greater")
    if args.daily_gemini_requests < 1:
        parser.error("--daily-gemini-requests must be at least 1")
    try:
        limits = _env_limits()
    except ValueError as exc:
        parser.error(str(exc))
    password = os.environ.get("MALAMO_ACCESS_PASSWORD", "").strip()
    public = os.environ.get("MALAMO_PUBLIC_ACCESS", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    if args.host not in LOOPBACK_HOSTS and not (password or public):
        parser.error(
            "Set MALAMO_ACCESS_PASSWORD, or MALAMO_PUBLIC_ACCESS=1 for anonymous "
            "guest sessions, before binding to a non-loopback host."
        )
    try:
        policy = _env_session_policy()
    except ValueError as exc:
        parser.error(str(exc))
    uvicorn.run(
        create_app(
            fixture_dir=args.fixture_dir,
            report_database=args.report_database,
            max_gemini_requests=args.max_gemini_requests,
            allowed_hosts=_env_list("MALAMO_ALLOWED_HOSTS"),
            access_password=password,
            limits=limits,
            session_policy=policy,
            client_ip_header=os.environ.get("MALAMO_CLIENT_IP_HEADER", ""),
            daily_gemini_requests=args.daily_gemini_requests,
            operator_token=os.environ.get("MALAMO_OPERATOR_TOKEN", "").strip(),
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
