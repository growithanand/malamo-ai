import argparse
import asyncio
import binascii
import hmac
import json
import logging
import os
import re
from base64 import b64decode
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import nullcontext
from datetime import date
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path
from secrets import token_hex
from threading import Lock
from time import monotonic
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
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
from malamo.assistant import (
    DEFAULT_EXPLORE_MODEL,
    AssistantAnswer,
    AssistantRequest,
    CompanyBrowse,
    CompanyContext,
    CompanyContextRef,
    ReportContext,
    ReportContextRef,
    UnscopedContext,
    answer_assistant,
    company_mention,
)
from malamo.checkpoint import Checkpoint, CheckpointError
from malamo.comparison import compare_filings
from malamo.evidence import (
    FilingAnswer,
    FilingComparison,
    FinancialReport,
    Investigation,
    InvestigationProgress,
    Issuer,
    Mode,
    Report,
)
from malamo.explore import ExploreFailure, explore
from malamo.gemini import DEFAULT_MODEL, GeminiBudget, gemini_budget
from malamo.investigation import investigate, resume_investigation, summary_evidence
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
    load_latest_review,
    load_report,
    save_report,
    save_review,
)
from malamo.research import research
from malamo.review import (
    MAX_REVIEW_REQUESTS,
    ReportReview,
    ReviewError,
    gemini_draft,
    review_report,
)
from malamo.sec import (
    TICKERS_URL,
    FixtureSecSource,
    SecError,
    find_company,
    open_source,
    read_submissions,
    search_company_index,
    submissions_url,
)
from malamo.synthesis import add_gemini_synthesis

type Workflow = Literal["research", "ask", "compare", "investigate"]
type Event = dict[str, object]

STATIC_DIR = Path(__file__).with_name("static")
FIXTURE_DIR = Path("tests/fixtures/sec")
REPORT_DATABASE = Path("reports/history.sqlite")
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
DEFAULT_REVIEW_MODEL = "gemini-3.8-flash"
DEFAULT_WEB_GEMINI_BUDGET = 60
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
    # Live investigations default to the adaptive run; "plan" keeps the
    # Milestone 0 one-or-two-step plan for explicit comparison.
    orchestration: Literal["adaptive", "plan"] | None = None

    @model_validator(mode="after")
    def check_workflow(self) -> Self:
        if self.workflow != "research" and not self.question:
            raise ValueError("Enter a research question.")
        if self.cik is not None and self.workflow != "ask":
            raise ValueError(
                "An explicit SEC issuer ID is available for filing questions."
            )
        if self.use_gemini and (
            self.mode != "live" or self.workflow not in {"ask", "investigate"}
        ):
            raise ValueError("Gemini requires a live investigation or filing question.")
        if (
            self.workflow == "investigate"
            and self.mode == "live"
            and self.use_gemini is False
        ):
            raise ValueError("Live investigations require Gemini.")
        if self.orchestration and (
            self.workflow != "investigate" or self.mode != "live"
        ):
            raise ValueError("Orchestration applies to live investigations.")
        return self


class SaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Workflow
    report: dict[str, object]


class EmptyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _gemini_configured() -> bool:
    return bool(
        os.environ.get("GEMINI_API_KEY", "").strip()
        and find_spec("google") is not None
        and find_spec("google.genai") is not None
    )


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
        if gemini_draft(report) is not None:
            data["review_eligible"] = True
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


def _activity(progress: InvestigationProgress) -> Event:
    steps = []
    report = progress.report
    if progress.plan is not None:
        for index, step in enumerate(progress.plan.steps):
            if index < len(report.results):
                status = report.results[index].result.status
            elif index == len(report.results):
                status = "running"
            else:
                status = "queued"
            steps.append({"tool": step.tool, "focus": step.focus, "status": status})
    return {
        "type": "activity",
        "status": "running",
        "execution_status": report.execution_status,
        "planner": report.planner,
        "steps": steps,
    }


def _run_store(report_database: Path) -> RunStore:
    return RunStore(report_database.with_name(f"{report_database.name}.runs.sqlite"))


_RUN_ID = re.compile(r"[a-f0-9]{64}")


class _AgentActivity:
    """Turn committed run events into the workspace's activity stream."""

    def __init__(self, run_id: str, emit: Callable[[Event], None]) -> None:
        self.run_id = run_id
        self.emit = emit
        self.steps: dict[str, dict[str, object]] = {}

    def __call__(self, event: RunEvent) -> None:
        data, status = event.data, "running"
        if event.type == "tool_started":
            self.steps[data["action_id"]] = {
                "tool": "research" if data["tool"] == "annual_financials" else "ask",
                "focus": data["purpose"],
                "status": "running",
            }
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
        elif event.type == "decision_requested" and data["finalize_only"]:
            status = "summarizing"
        elif event.type not in {"decision_requested", "run_resumed", "scope_resolved"}:
            return
        self.emit(
            {
                "type": "activity",
                "status": status,
                "planner": "agent",
                "run_id": self.run_id,
                "event": {"seq": event.seq, "type": event.type},
                "steps": list(self.steps.values()),
            }
        )


def _checkpoint_path(report_database: Path, recovery_id: str) -> Path:
    directory = report_database.with_name(f"{report_database.name}.checkpoints")
    return directory / f"{recovery_id}.sqlite"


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
                    "Live investigations require Gemini. Install the Gemini extra, "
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

        if (
            request.workflow == "investigate"
            and mode == "live"
            and request.orchestration != "plan"
        ):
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
                run_id=run_id,
                on_event=_AgentActivity(run_id, emit),
                semantic=semantic_search(api_key, runs.path),
            )
        if request.workflow == "investigate":
            recovery_id = token_hex(32) if mode == "live" else None
            store = (
                Checkpoint.create(_checkpoint_path(report_database, recovery_id))
                if recovery_id
                else nullcontext()
            )
            with store as checkpoint:
                report = investigate(
                    company,
                    question,
                    source,
                    as_of,
                    mode,
                    model=model,
                    api_key=api_key,
                    checkpoint=checkpoint,
                    on_progress=lambda progress: emit(_activity(progress)),
                    on_synthesis=lambda: emit(
                        {
                            "type": "activity",
                            "status": "summarizing",
                            "planner": "gemini",
                            "recovery_id": recovery_id,
                        }
                    ),
                )
            if report.interruption and report.interruption.stage == "synthesis":
                report.interruption.recovery_id = recovery_id
            return report
        if request.workflow == "compare":
            return compare_filings(company, question, source, as_of, mode)
        if request.workflow == "research":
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


async def _research_events(
    request: ResearchRequest,
    fixture_dir: Path,
    report_database: Path,
    budget: GeminiBudget,
    auto_review: Callable[[Investigation, str | None], dict[str, object]],
) -> AsyncIterator[str]:
    queue: asyncio.Queue[Event] = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def emit(event: Event) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, event)

    def run() -> None:
        try:
            with gemini_budget(budget):
                report = _run_research(request, fixture_dir, report_database, emit)
            event: Event = {"type": "result", **_report_data(report)}
            if isinstance(report, Investigation):
                try:
                    event["report_id"] = save_report(report_database, report)
                    event["saved"] = True
                except ReportHistoryError as exc:
                    event["save_error"] = str(exc)
                # Automatic review stays outside the adaptive run's response.
                if (
                    request.use_gemini
                    and request.mode == "live"
                    and report.agent is None
                ):
                    if gemini_draft(report) is not None:
                        emit({"type": "activity", "status": "reviewing"})
                    report_id = event.get("report_id")
                    with gemini_budget(budget):
                        event.update(
                            auto_review(
                                report,
                                report_id if isinstance(report_id, str) else None,
                            )
                        )
            emit(event)
        except SecError as exc:
            emit({"type": "error", "message": str(exc)})
        except CheckpointError:
            emit(
                {
                    "type": "error",
                    "message": "Could not access the investigation checkpoint.",
                }
            )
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


async def _read_body[Model: BaseModel](request: Request, model: type[Model]) -> Model:
    origin = request.headers.get("origin")
    if request.headers.get("sec-fetch-site") == "cross-site" or (
        origin and origin != f"{request.url.scheme}://{request.headers.get('host')}"
    ):
        raise HTTPException(403, "Use the same MALAMO workspace origin.")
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
    offline_only: bool = False,
    max_gemini_requests: int = DEFAULT_WEB_GEMINI_BUDGET,
    allowed_hosts: Sequence[str] = (),
    access_password: str = "",
) -> Starlette:
    reviews_in_progress: set[str] = set()
    review_lock = Lock()
    budget = GeminiBudget(0 if offline_only else max_gemini_requests)

    @lru_cache(maxsize=3)
    def company_index(mode: Mode, cache_hour: int):
        with open_source(mode, fixture_dir) as source:
            latest = (
                source.manifest.as_of
                if isinstance(source, FixtureSecSource)
                else date.today()
            )
            return source.get(TICKERS_URL), latest

    def resolve_explore_company(query: str, mode: Mode, cutoff: date | None):
        if offline_only and mode == "live":
            raise HTTPException(422, "This workspace only uses the offline snapshot.")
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

    def example_companies() -> list[Issuer]:
        try:
            index, _ = company_index("offline", int(monotonic() // 3600))
            return [
                Issuer(
                    ticker=entry["ticker"], cik=entry["cik_str"], name=entry["title"]
                )
                for entry in list(index.data.values())[:6]
            ]
        except (SecError, ValidationError, KeyError, TypeError):
            return []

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
        gemini = not offline_only and _gemini_configured()
        return JSONResponse(
            {
                "snapshot_date": snapshot.manifest.as_of.isoformat(),
                "snapshot_tickers": tickers,
                "gemini_configured": gemini,
                "review_configured": gemini and find_spec("google.adk") is not None,
                "review_request_limit": MAX_REVIEW_REQUESTS,
                "live_configured": not offline_only and _live_sec_configured(),
                "offline_only": offline_only,
            }
        )

    async def start_research(request: Request) -> StreamingResponse:
        payload = await _read_body(request, ResearchRequest)
        if offline_only and payload.mode == "live":
            raise HTTPException(422, "This workspace only uses the offline snapshot.")
        if payload.use_gemini is None:
            # A live investigation always requests Gemini; if it is not
            # configured the request stops with an explicit error instead of
            # running the local rules.
            live_investigation = (
                payload.mode == "live" and payload.workflow == "investigate"
            )
            payload = payload.model_copy(
                update={
                    "use_gemini": live_investigation
                    or bool(
                        payload.mode == "live"
                        and payload.workflow == "ask"
                        and _gemini_configured()
                    )
                }
            )
        return StreamingResponse(
            _research_events(
                payload, fixture_dir, report_database, budget, automatic_review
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
        if isinstance(report, Investigation):
            try:
                review = load_latest_review(report_database, report_id)
            except ReportHistoryError as exc:
                data["review_load_error"] = str(exc)
            else:
                if review is not None:
                    data["review"] = review.model_dump(mode="json")
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    def explore_turn(payload: AssistantRequest):
        if payload.action in {"company_search", "company_more"}:
            answer = live_explore_turn(payload)
            answer.response_mode = "offline" if offline_only else "local"
            return answer
        if payload.action == "question" and not offline_only:
            if not _gemini_configured():
                raise HTTPException(
                    503,
                    "Gemini is unavailable. Configure GEMINI_API_KEY and the Gemini extra, or open the offline demo.",
                )
            if payload.use_gemini is False:
                raise HTTPException(
                    422,
                    "Live Explore requires Gemini. Use the offline demo for local answers.",
                )
            with gemini_budget(budget):
                return live_explore_turn(payload)
        answer = local_explore_turn(payload)
        answer.response_mode = "offline" if offline_only else "local"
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
                else "offline"
            )
            # An archived report can reference an issuer absent from this demo bundle.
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
        if payload.action == "question" and re.search(
            r"\b(?:which|what) companies (?:can|could)\b|\blist (?:the )?companies\b",
            payload.question,
            re.I,
        ):
            answer.outcome = "company_list"
            answer.companies = example_companies()
            answer.message = "Here are companies in the local SEC snapshot."
            answer.evidence = []
            answer.claims = []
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
        live_sec = not offline_only and _live_sec_configured()
        mode = payload.lookup_mode or (
            scope.mode
            if isinstance(scope, CompanyContext | ReportContext)
            else "live"
            if live_sec
            else "offline"
        )

        def browse(query: str | None) -> AssistantAnswer:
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
            if previous is None or query.casefold() != previous.query.casefold():
                previous = CompanyBrowse(mode=mode, query=query)
            try:
                index, latest = company_index(mode, int(monotonic() // 3600))
                candidates = search_company_index(index, query)
                companies = []
                seen = set(previous.seen)
                offset = previous.offset
                cutoff = (
                    getattr(scope, "as_of", latest)
                    if getattr(scope, "mode", None) == mode
                    else latest
                )
                # Bound SEC requests even when many index entries are outside research scope.
                with open_source(mode, fixture_dir) as source:
                    for candidate in candidates[offset : offset + 12]:
                        offset += 1
                        if candidate.cik in seen:
                            continue
                        submissions = source.get(submissions_url(candidate.cik))
                        try:
                            issuer, filings = read_submissions(
                                submissions,
                                candidate.ticker,
                                candidate.cik,
                                cutoff,
                                source=source,
                                sources=[],
                            )
                        except (SecError, ValidationError):
                            continue
                        if any(filing.form == "10-K" for filing in filings.values()):
                            companies.append(issuer)
                        if len(companies) == 6:
                            break
            except SecError as exc:
                raise HTTPException(
                    503, "Company browsing could not load SEC data. Try again."
                ) from exc
            has_more = offset < len(candidates)
            if companies:
                message = (
                    f"SEC matches for “{query}”. Choose a company to explore its annual filings."
                    if query
                    else "Choose a company to explore its annual filings."
                )
            elif has_more:
                message = "This batch had no eligible companies. Continue browsing to check the next batch."
            else:
                message = (
                    f"No further eligible companies match “{query}”. Try another name or ticker."
                    if query
                    else "You’ve reached the end of the available companies."
                )
            return AssistantAnswer(
                context=scope,
                outcome="company_list",
                message=message,
                companies=companies,
                browse=CompanyBrowse(
                    mode=mode,
                    query=query,
                    offset=offset,
                    seen=([*previous.seen, *(issuer.cik for issuer in companies)])[
                        -120:
                    ],
                    recent=[issuer.ticker for issuer in companies] or previous.recent,
                ),
                has_more_companies=has_more,
            )

        if payload.action in {"company_search", "company_more"}:
            return browse(
                payload.question if payload.action == "company_search" else None
            )

        scoped_issuer = getattr(scope, "issuer", None)
        examples = example_companies()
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
                examples=examples,
                saved=saved,
                resolve=resolve,
                browse=browse,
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

    def perform_review(report: Investigation, report_id: str | None) -> ReportReview:
        with review_lock:
            if report_id and report_id in reviews_in_progress:
                raise ReviewError("A review is already running for this report.")
            if report_id:
                reviews_in_progress.add(report_id)
        try:
            return review_report(
                report,
                api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
                review_model=os.environ.get("GEMINI_REVIEW_MODEL", "").strip()
                or DEFAULT_REVIEW_MODEL,
                revision_model=os.environ.get("GEMINI_MODEL", "").strip()
                or DEFAULT_MODEL,
            )
        finally:
            if report_id:
                with review_lock:
                    reviews_in_progress.discard(report_id)

    def publish_review(
        review: ReportReview, report_id: str | None
    ) -> dict[str, object]:
        data: dict[str, object] = {"review": review.model_dump(mode="json")}
        if report_id:
            try:
                save_review(report_database, report_id, review)
            except ReportHistoryError:
                LOGGER.warning("Could not save result of review for %s", report_id)
                data["review_save_error"] = (
                    "Could not save this review to report history."
                )
        return data

    def automatic_review(
        report: Investigation, report_id: str | None
    ) -> dict[str, object]:
        draft = gemini_draft(report)
        outcome: Literal["skipped", "review_failed"] = "skipped"
        detail = (
            "Review requires an eligible Gemini draft with validated filing citations."
        )
        if draft is not None:
            outcome = "review_failed"
            try:
                return publish_review(perform_review(report, report_id), report_id)
            except ReviewError as exc:
                detail = str(exc)
            except Exception:
                LOGGER.exception("Automatic answer review failed")
                detail = "The reviewer encountered an unexpected error. The original research remains available."
        review = ReportReview(
            company=report.issuer.name if report.issuer else report.company_query,
            question=report.question,
            as_of=report.as_of,
            original_status=report.status,
            original_claims=draft.claims if draft else [],
            original_notes=report.notes,
            evidence_ids=[],
            outcome=outcome,
            notes=[detail],
        )
        return publish_review(review, report_id)

    def run_saved_review(report_id: str) -> dict[str, object]:
        report = saved_report(report_id)
        if not isinstance(report, Investigation) or gemini_draft(report) is None:
            raise HTTPException(
                422, "Review requires a saved investigation with a Gemini summary."
            )
        try:
            with gemini_budget(budget):
                return publish_review(perform_review(report, report_id), report_id)
        except ReviewError as exc:
            raise HTTPException(422, str(exc)) from exc

    async def start_review(request: Request) -> JSONResponse:
        await _read_body(request, EmptyRequest)
        if offline_only:
            raise HTTPException(
                422, "Reviews are unavailable in the offline workspace."
            )
        if not _gemini_configured() or find_spec("google.adk") is None:
            raise HTTPException(
                503, "Install the ADK extra and configure GEMINI_API_KEY."
            )
        report_id = request.path_params["report_id"]
        return JSONResponse(await run_in_threadpool(run_saved_review, report_id))

    def retry_synthesis(recovery_id: str) -> dict[str, object]:
        if offline_only or not re.fullmatch(r"[a-f0-9]{64}", recovery_id):
            raise HTTPException(404, "The investigation checkpoint is unavailable.")
        path = _checkpoint_path(report_database, recovery_id)
        if not path.is_file():
            raise HTTPException(404, "The investigation checkpoint is unavailable.")
        try:
            with Checkpoint.open(path) as checkpoint:
                progress = checkpoint.read()
                if (
                    not progress.tools_finished
                    or not summary_evidence(progress.report)[0]
                ):
                    raise HTTPException(422, "There is no saved evidence to summarize.")
                model = os.environ.get("GEMINI_MODEL", "").strip() or None
                api_key = os.environ.get("GEMINI_API_KEY", "").strip()
                with gemini_budget(budget):
                    report = resume_investigation(
                        checkpoint, model=model, api_key=api_key
                    )
        except CheckpointError as exc:
            raise HTTPException(409, str(exc)) from exc
        if report.interruption and report.interruption.stage == "synthesis":
            report.interruption.recovery_id = recovery_id
        data = _report_data(report)
        try:
            data.update(report_id=save_report(report_database, report), saved=True)
        except ReportHistoryError as exc:
            data["save_error"] = str(exc)
        return data

    def continue_run(run_id: str) -> dict[str, object]:
        if offline_only or not _RUN_ID.fullmatch(run_id):
            raise HTTPException(404, "The research run is unavailable.")
        try:
            store = _run_store(report_database)
            state = store.state(run_id)

            def source():
                return open_source(state["mode"], fixture_dir)

            api_key = os.environ.get("GEMINI_API_KEY", "").strip()
            with gemini_budget(budget):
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
        data = _report_data(report)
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

    async def start_synthesis_retry(request: Request) -> JSONResponse:
        await _read_body(request, EmptyRequest)
        recovery_id = request.path_params["recovery_id"]
        return JSONResponse(
            await run_in_threadpool(retry_synthesis, recovery_id),
            headers={"Cache-Control": "no-store"},
        )

    def usage(_request: Request) -> JSONResponse:
        return JSONResponse(budget.snapshot(), headers={"Cache-Control": "no-store"})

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
            Route("/api/research", start_research, methods=["POST"]),
            Route(
                "/api/investigations/{recovery_id}/synthesis",
                start_synthesis_retry,
                methods=["POST"],
            ),
            Route("/api/runs/{run_id}", run_trace),
            Route("/api/runs/{run_id}/resume", start_run_resume, methods=["POST"]),
            Route("/api/reports", report_index),
            Route("/api/reports", save, methods=["POST"]),
            Route("/api/reports/{report_id}", report_detail),
            Route("/api/reports/{report_id}/review", start_review, methods=["POST"]),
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
        default=int(
            os.environ.get("MALAMO_MAX_GEMINI_REQUESTS", "")
            or DEFAULT_WEB_GEMINI_BUDGET
        ),
        help="Cap paid Gemini requests for this workspace process.",
    )
    parser.add_argument(
        "--offline-only",
        action="store_true",
        help="Disable live SEC and Gemini in this workspace.",
    )
    args = parser.parse_args(argv)
    if args.max_gemini_requests < 0:
        parser.error("--max-gemini-requests must be zero or greater")
    password = os.environ.get("MALAMO_ACCESS_PASSWORD", "").strip()
    if args.host not in LOOPBACK_HOSTS and not password:
        parser.error(
            "Set MALAMO_ACCESS_PASSWORD before binding to a non-loopback host."
        )
    uvicorn.run(
        create_app(
            fixture_dir=args.fixture_dir,
            report_database=args.report_database,
            offline_only=args.offline_only,
            max_gemini_requests=args.max_gemini_requests,
            allowed_hosts=_env_list("MALAMO_ALLOWED_HOSTS"),
            access_password=password,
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
