"""Serve MALAMO's filing research to other agents over A2A."""

import argparse
import asyncio
import hmac
import os
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date
from importlib.metadata import version
from pathlib import Path
from threading import Event as StopFlag
from typing import Annotated

import httpx
from a2a.helpers import (
    get_data_parts,
    get_message_text,
    new_data_part,
    new_task_from_user_message,
    new_text_part,
)
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types.a2a_pb2 import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    HTTPAuthSecurityScheme,
    Message,
    Role,
    SecurityRequirement,
    SecurityScheme,
    StringList,
)
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH
from pydantic import (
    BaseModel,
    ConfigDict,
    StringConstraints,
    ValidationError,
)
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.types import Message as ASGIMessage

from malamo.agent import DEFAULT_RUN_STORE, semantic_search, start_run
from malamo.agent_requirements import issuers_named, read_directory
from malamo.agent_store import Event as RunEvent
from malamo.agent_store import RunStore, RunStoreError
from malamo.agent_tools import SemanticSearch
from malamo.evidence import Investigation, Mode
from malamo.gemini import DEFAULT_MODEL, GeminiBudget, gemini_budget
from malamo.investigation import investigate
from malamo.report import render_investigation
from malamo.sec import (
    TICKERS_URL,
    Document,
    FixtureSecSource,
    SecError,
    SecSource,
    find_company,
    open_source,
    rank_issuers,
)

HOST = "127.0.0.1"
RPC_PATH = "/a2a"
TOKEN_SETTING = "MALAMO_A2A_TOKEN"
# A question has at most 600 characters; the rest leaves room for the envelope.
MAX_BODY_BYTES = 64 * 1024


class FilingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    company: Annotated[str, StringConstraints(max_length=160)] = ""
    question: Annotated[str, StringConstraints(max_length=600)] = ""
    as_of: date | None = None


class InputNeeded(Exception):
    """The request cannot start until the calling agent answers this question."""


class InvalidRequest(Exception):
    """The request can never be researched as sent."""


class Cancelled(Exception):
    """The calling agent cancelled the task."""


def read_request(messages: list[Message]) -> FilingRequest:
    """Combine a task's user messages into one request.

    Text is the question. Once the question is known, the text of a later
    message answers MALAMO's request for a company. Data parts set fields by
    name.
    """
    fields: dict[str, object] = {}
    for message in messages:
        asked = bool(fields.get("question"))
        data: dict[str, object] = {}
        for part in get_data_parts(message.parts):
            if not isinstance(part, dict):
                raise InvalidRequest("A data part must be a JSON object.")
            data |= part
        if text := get_message_text(message).strip():
            data.setdefault("company" if asked else "question", text)
        fields |= data
    try:
        return FilingRequest.model_validate(fields)
    except ValidationError as exc:
        error = exc.errors(include_url=False, include_input=False)[0]
        where = ".".join(str(part) for part in error["loc"])
        raise InvalidRequest(f"{where}: {error['msg']}") from exc


def identify_company(index: Document, request: FilingRequest) -> str:
    """The ticker of the one company the request is about."""
    named = issuers_named(
        request.company or request.question, read_directory(index.data)
    )
    if request.company:
        try:
            return find_company(index, request.company)[0]
        except (SecError, ValidationError):
            if len(named) != 1:
                close = rank_issuers(index, request.company, limit=3)
                options = ", ".join(f"{i.name} ({i.ticker})" for i in close)
                raise InputNeeded(
                    f"{request.company!r} does not identify one company in the SEC "
                    "directory. "
                    + (f"Close matches: {options}. " if options else "")
                    + "Which ticker or company name should MALAMO research?"
                ) from None
    if not named:
        raise InputNeeded(
            "Which company is the question about? Reply with a ticker or company name."
        )
    if len(named) > 1:
        raise InputNeeded(
            f"The question names {', '.join(entry.display for entry in named)}. "
            "MALAMO researches one company per task. Which one should it research?"
        )
    return named[0].ticker


def _progress_text(event: RunEvent) -> str | None:
    if event.type == "scope_resolved":
        issuer, filings = event.data["issuer"], event.data["filings"]
        return f"Found {len(filings)} annual filings for {issuer['name'].rstrip('.')}."
    if event.type == "tool_started":
        return event.data["purpose"]
    if event.type == "decision_requested" and event.data["visible_evidence_ids"]:
        if event.data["finalize_only"]:
            return "Writing the final answer."
        return "Reviewing the evidence to continue or answer."
    return None


@dataclass
class FilingResearch:
    """Run one request: the Gemini agent when live, the local plan offline."""

    mode: Mode = "offline"
    fixture_dir: Path = Path("tests/fixtures/sec")
    run_store: Path = DEFAULT_RUN_STORE
    api_key: str = ""
    model: str = DEFAULT_MODEL
    budget: GeminiBudget | None = None
    transport: httpx.BaseTransport | None = None
    sources: Callable[[Mode, Path], AbstractContextManager[SecSource]] = open_source
    # Shared across requests when given, so one embedding budget covers them all.
    semantic: SemanticSearch | None = None

    def __call__(
        self, request: FilingRequest, on_event: Callable[[RunEvent], None]
    ) -> Investigation:
        if not request.question:
            raise InputNeeded("What should MALAMO find out from the company's filings?")
        with self.sources(self.mode, self.fixture_dir) as source:
            latest = (
                source.manifest.as_of
                if isinstance(source, FixtureSecSource)
                else date.today()
            )
            as_of = request.as_of or latest
            if as_of > latest:
                raise InvalidRequest(
                    f"The filing cutoff must be on or before {latest}."
                )
            company = identify_company(source.get(TICKERS_URL), request)
            if self.mode == "offline":
                return investigate(company, request.question, source, as_of, "offline")
            with gemini_budget(self.budget or GeminiBudget(None)):
                return start_run(
                    RunStore(self.run_store),
                    company,
                    request.question,
                    source,
                    as_of,
                    "live",
                    model=self.model,
                    api_key=self.api_key,
                    transport=self.transport,
                    on_event=on_event,
                    semantic=self.semantic
                    or semantic_search(self.api_key, self.run_store),
                )


def _unanswered(report: Investigation) -> list[str]:
    if report.agent is None:
        return []
    return [part.part for part in report.agent.parts if part.status != "answered"]


class ResearchExecutor(AgentExecutor):
    def __init__(self, research: FilingResearch) -> None:
        self.research = research
        self._running: dict[str, StopFlag] = {}

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        messages = [context.message]
        if context.current_task is None:
            await event_queue.enqueue_event(new_task_from_user_message(context.message))
        else:
            earlier = [
                message
                for message in context.current_task.history
                if message.role == Role.ROLE_USER
                and message.message_id != context.message.message_id
            ]
            messages = earlier + messages
        updater = TaskUpdater(event_queue, context.task_id, context.context_id)

        def say(text: str) -> Message:
            return updater.new_agent_message([new_text_part(text)])

        loop = asyncio.get_running_loop()
        stop = self._running[context.task_id] = StopFlag()

        def on_event(event: RunEvent) -> None:
            # Runs in the research thread. A run commits an event before each
            # Gemini request, so raising here also stops the next paid call.
            if stop.is_set():
                raise Cancelled
            if text := _progress_text(event):
                asyncio.run_coroutine_threadsafe(
                    updater.start_work(say(text)), loop
                ).result()

        try:
            request = read_request(messages)
            await updater.start_work(say("Reading the SEC company directory."))
            report = await asyncio.to_thread(self.research, request, on_event)
        except InputNeeded as exc:
            await updater.requires_input(say(str(exc)))
        except InvalidRequest as exc:
            await updater.reject(say(str(exc)))
        except (SecError, RunStoreError) as exc:
            await updater.failed(say(str(exc)))
        else:
            await self._publish(report, updater, say)
        finally:
            stop.set()
            del self._running[context.task_id]

    async def _publish(
        self,
        report: Investigation,
        updater: TaskUpdater,
        say: Callable[[str], Message],
    ) -> None:
        unanswered = _unanswered(report)
        if report.status != "failed":
            await updater.add_artifact(
                [
                    new_text_part(render_investigation(report), "text/markdown"),
                    new_data_part(report.model_dump(mode="json"), "application/json"),
                ],
                name="filing-research",
                metadata={"status": report.status, "unanswered": unanswered},
            )
        if report.interruption:
            await updater.failed(say(report.interruption.reason))
        elif report.status == "failed":
            await updater.failed(say(" ".join(report.notes) or "The research failed."))
        elif report.status == "partial":
            gaps = (
                f"Not answered: {'; '.join(unanswered)}"
                if unanswered
                else "The report lists what is missing."
            )
            await updater.complete(say(f"Partial answer. {gaps}"))
        else:
            await updater.complete(say("Complete answer."))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        if stop := self._running.get(context.task_id):
            stop.set()
        updater = TaskUpdater(event_queue, context.task_id, context.context_id)
        await updater.cancel()


def agent_card(url: str) -> AgentCard:
    return AgentCard(
        name="MALAMO",
        description=(
            "Researches one U.S. public company from its annual SEC filings and "
            "returns figures and quotes with citations."
        ),
        version=version("malamo"),
        supported_interfaces=[
            AgentInterface(url=url, protocol_binding="JSONRPC", protocol_version="1.0")
        ],
        capabilities=AgentCapabilities(streaming=True),
        default_input_modes=["text/plain", "application/json"],
        default_output_modes=["text/markdown", "application/json"],
        security_schemes={
            "bearer": SecurityScheme(
                http_auth_security_scheme=HTTPAuthSecurityScheme(scheme="Bearer")
            )
        },
        security_requirements=[SecurityRequirement(schemes={"bearer": StringList()})],
        skills=[
            AgentSkill(
                id="research-company-filings",
                name="Research a company's SEC filings",
                description=(
                    "Answers a question about one company from its 10-K filings. Send "
                    "the question as text, or a data part with question, company and "
                    "as_of (YYYY-MM-DD). The artifact's status is complete or partial, "
                    "and unanswered lists the open parts of the question."
                ),
                tags=["finance", "sec-filings", "10-k", "citations"],
                examples=[
                    "Why did Coca-Cola's operating cash flow fall in 2024?",
                    '{"company": "AAPL", "question": "What does Apple sell?"}',
                ],
            )
        ],
    )


class BearerToken:
    """Require the access token everywhere except on the public Agent Card."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] != AGENT_CARD_WELL_KNOWN_PATH:
            given = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(given, self.expected):
                response = JSONResponse(
                    {"error": "Send the access token as a bearer token."},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
                await response(scope, receive, send)
                return
            # The A2A SDK logs request headers at debug level.
            headers = [h for h in scope["headers"] if h[0] != b"authorization"]
            scope = scope | {"headers": headers}
        await self.app(scope, receive, send)


class BodyLimit:
    """Refuse a request body far larger than any question."""

    def __init__(self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        body, more = b"", True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) > self.max_bytes:
                response = JSONResponse(
                    {"error": f"Send at most {self.max_bytes} bytes."}, status_code=413
                )
                await response(scope, receive, send)
                return
        unread = [{"type": "http.request", "body": body, "more_body": False}]

        async def replay() -> ASGIMessage:
            return unread.pop() if unread else await receive()

        await self.app(scope, replay, send)


def create_app(research: FilingResearch, token: str, port: int) -> Starlette:
    if not token:
        raise ValueError("The A2A server requires an access token.")
    card = agent_card(f"http://{HOST}:{port}{RPC_PATH}")
    handler = DefaultRequestHandler(
        agent_executor=ResearchExecutor(research),
        task_store=InMemoryTaskStore(),
        agent_card=card,
    )
    return Starlette(
        routes=[
            *create_agent_card_routes(card),
            *create_jsonrpc_routes(handler, RPC_PATH),
        ],
        middleware=[
            Middleware(TrustedHostMiddleware, allowed_hosts=[HOST, "localhost"]),
            Middleware(BearerToken, token=token),
            Middleware(BodyLimit),
        ],
    )


def main(argv: list[str] | None = None) -> None:
    import uvicorn

    parser = argparse.ArgumentParser(
        description="Serve MALAMO filing research to other agents over A2A."
    )
    parser.add_argument("--port", type=int, default=8513)
    parser.add_argument("--fixture-dir", type=Path, default=Path("tests/fixtures/sec"))
    parser.add_argument(
        "--live",
        action="store_true",
        help="Research public SEC data with Gemini instead of a snapshot.",
    )
    parser.add_argument("--run-store", type=Path, default=DEFAULT_RUN_STORE)
    parser.add_argument(
        "--max-gemini-requests",
        type=int,
        default=40,
        help="Gemini requests allowed until the server restarts (default 40).",
    )
    args = parser.parse_args(argv)
    token = os.environ.get(TOKEN_SETTING, "").strip()
    if not token:
        parser.error(f"Set {TOKEN_SETTING} to the token calling agents must send.")
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if args.live and not api_key:
        parser.error("--live requires GEMINI_API_KEY.")
    if args.max_gemini_requests < 0:
        parser.error("--max-gemini-requests must be zero or greater")
    research = FilingResearch(
        mode="live" if args.live else "offline",
        fixture_dir=args.fixture_dir,
        run_store=args.run_store,
        api_key=api_key,
        model=os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_MODEL,
        budget=GeminiBudget(args.max_gemini_requests),
    )
    uvicorn.run(create_app(research, token, args.port), host=HOST, port=args.port)


if __name__ == "__main__":
    main()
