import argparse
import asyncio
import json
import logging
import os
import re
from collections.abc import AsyncIterator, Callable
from datetime import date
from importlib.util import find_spec
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from malamo.assistant import AssistantRequest, ReportContextRef, answer_assistant
from malamo.comparison import compare_filings
from malamo.evidence import (
    FilingAnswer,
    FilingComparison,
    FinancialReport,
    Investigation,
    InvestigationProgress,
    Mode,
    Report,
)
from malamo.gemini import DEFAULT_MODEL
from malamo.investigation import investigate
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
from malamo.review import MAX_REVIEW_REQUESTS, ReviewError, gemini_draft, review_report
from malamo.sec import (
    TICKERS_URL,
    FixtureSecSource,
    SecError,
    find_company,
    open_source,
)
from malamo.synthesis import add_gemini_synthesis

type Workflow = Literal["research", "ask", "compare", "investigate"]
type Event = dict[str, object]

STATIC_DIR = Path(__file__).with_name("static")
FIXTURE_DIR = Path("tests/fixtures/sec")
REPORT_DATABASE = Path("reports/history.sqlite")
DEFAULT_REVIEW_MODEL = "gemini-3.8-flash"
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
    use_gemini: Annotated[bool, Field(strict=True)] = False
    cik: Annotated[int, Field(strict=True, gt=0, le=9_999_999_999)] | None = None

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
        return self


class SaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Workflow
    report: dict[str, object]


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _gemini_configured() -> bool:
    return bool(
        os.environ.get("GEMINI_API_KEY", "").strip()
        and find_spec("google") is not None
        and find_spec("google.genai") is not None
    )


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
    if isinstance(report, Investigation) and gemini_draft(report) is not None:
        data["review_eligible"] = True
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
        "status": report.status if progress.finished else "running",
        "planner": report.planner,
        "steps": steps,
    }


def _run_research(
    request: ResearchRequest, fixture_dir: Path, emit: Callable[[Event], None]
) -> Report:
    model, api_key = None, ""
    if request.use_gemini:
        if not _gemini_configured():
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

        if request.workflow == "investigate":
            return investigate(
                company,
                question,
                source,
                as_of,
                mode,
                model=model,
                api_key=api_key,
                on_progress=lambda progress: emit(_activity(progress)),
                synthesize=request.use_gemini,
                on_synthesis=lambda: emit(
                    {"type": "activity", "status": "summarizing", "planner": "gemini"}
                ),
            )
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
    request: ResearchRequest, fixture_dir: Path, report_database: Path
) -> AsyncIterator[str]:
    queue: asyncio.Queue[Event] = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def emit(event: Event) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, event)

    def run() -> None:
        try:
            report = _run_research(request, fixture_dir, emit)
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


def create_app(
    fixture_dir: Path = FIXTURE_DIR,
    report_database: Path = REPORT_DATABASE,
    *,
    offline_only: bool = False,
) -> Starlette:
    reviews_in_progress: set[str] = set()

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
        user_agent = os.environ.get("MALAMO_SEC_USER_AGENT", "").strip()
        gemini = not offline_only and _gemini_configured()
        return JSONResponse(
            {
                "snapshot_date": snapshot.manifest.as_of.isoformat(),
                "snapshot_tickers": tickers,
                "gemini_configured": gemini,
                "review_configured": gemini and find_spec("google.adk") is not None,
                "review_request_limit": MAX_REVIEW_REQUESTS,
                "live_configured": bool(
                    not offline_only
                    and user_agent
                    and user_agent.isascii()
                    and user_agent.isprintable()
                ),
                "offline_only": offline_only,
            }
        )

    async def start_research(request: Request) -> StreamingResponse:
        payload = await _read_body(request, ResearchRequest)
        if offline_only and payload.mode == "live":
            raise HTTPException(422, "This workspace only uses the offline snapshot.")
        return StreamingResponse(
            _research_events(payload, fixture_dir, report_database),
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
        if data.get("review_eligible"):
            try:
                review = load_latest_review(report_database, report_id)
            except ReportHistoryError as exc:
                data["review_load_error"] = str(exc)
            else:
                if review is not None:
                    data["review"] = review.model_dump(mode="json")
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    async def assistant_turn(request: Request) -> JSONResponse:
        payload = await _read_body(request, AssistantRequest)
        report = (
            await run_in_threadpool(saved_report, payload.context.report_id)
            if isinstance(payload.context, ReportContextRef)
            else None
        )
        api_key = ""
        if (
            report is not None
            and payload.use_gemini
            and payload.action == "question"
            and not offline_only
            and _gemini_configured()
        ):
            api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        answer = await run_in_threadpool(
            answer_assistant,
            payload,
            report,
            api_key=api_key,
            model=os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_MODEL,
        )
        return JSONResponse(
            answer.model_dump(mode="json"), headers={"Cache-Control": "no-store"}
        )

    def run_saved_review(report_id: str) -> dict[str, object]:
        report = saved_report(report_id)
        if not isinstance(report, Investigation) or gemini_draft(report) is None:
            raise HTTPException(
                422, "Review requires a saved investigation with a Gemini summary."
            )
        try:
            review = review_report(
                report,
                api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
                review_model=os.environ.get("GEMINI_REVIEW_MODEL", "").strip()
                or DEFAULT_REVIEW_MODEL,
                revision_model=os.environ.get("GEMINI_MODEL", "").strip()
                or DEFAULT_MODEL,
            )
        except ReviewError as exc:
            raise HTTPException(422, str(exc)) from exc
        data: dict[str, object] = {"review": review.model_dump(mode="json")}
        try:
            save_review(report_database, report_id, review)
        except ReportHistoryError:
            LOGGER.warning("Could not save result of review for %s", report_id)
            data["review_save_error"] = "Could not save this review to report history."
        return data

    async def start_review(request: Request) -> JSONResponse:
        await _read_body(request, ReviewRequest)
        if offline_only:
            raise HTTPException(
                422, "Reviews are unavailable in the offline workspace."
            )
        if not _gemini_configured() or find_spec("google.adk") is None:
            raise HTTPException(
                503, "Install the ADK extra and configure GEMINI_API_KEY."
            )
        report_id = request.path_params["report_id"]
        if report_id in reviews_in_progress:
            raise HTTPException(409, "A review is already running for this report.")
        reviews_in_progress.add(report_id)
        try:
            return JSONResponse(await run_in_threadpool(run_saved_review, report_id))
        finally:
            reviews_in_progress.discard(report_id)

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
            Route("/api/assistant", assistant_turn, methods=["POST"]),
            Route("/api/research", start_research, methods=["POST"]),
            Route("/api/reports", report_index),
            Route("/api/reports", save, methods=["POST"]),
            Route("/api/reports/{report_id}", report_detail),
            Route("/api/reports/{report_id}/review", start_review, methods=["POST"]),
            Mount("/", StaticFiles(directory=STATIC_DIR, html=True, check_dir=False)),
        ],
        middleware=[
            Middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
        ],
        exception_handlers={HTTPException: error},
    )


def main(argv: list[str] | None = None) -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="Start the local MALAMO workspace.")
    parser.add_argument("--port", type=int, default=8512)
    parser.add_argument("--fixture-dir", type=Path, default=FIXTURE_DIR)
    parser.add_argument("--report-database", type=Path, default=REPORT_DATABASE)
    parser.add_argument(
        "--offline-only",
        action="store_true",
        help="Disable live SEC and Gemini in this workspace.",
    )
    args = parser.parse_args(argv)
    uvicorn.run(
        create_app(
            fixture_dir=args.fixture_dir,
            report_database=args.report_database,
            offline_only=args.offline_only,
        ),
        host="127.0.0.1",
        port=args.port,
    )


if __name__ == "__main__":
    main()
