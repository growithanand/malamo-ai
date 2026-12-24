import asyncio
import os
import socket
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager, nullcontext

import httpx
import pytest
from agent_demos import DEMOS
from agent_mocks import (
    INVESTOR_FILINGS,
    MSFT_QUESTION,
    PG_QUESTION,
    ROOT,
    SEC_FIXTURES,
    CountingSource,
    Policy,
    msft_policy,
    pg_policy,
    reply,
)

pytest.importorskip("a2a")
pytest.importorskip("google.genai")

from a2a.client import (
    A2ACardResolver,
    AuthInterceptor,
    ClientConfig,
    ClientFactory,
    InMemoryContextCredentialStore,
)
from a2a.client.client import ClientCallContext
from a2a.helpers import get_data_parts, get_message_text, new_data_part, new_text_part
from a2a.types.a2a_pb2 import (
    CancelTaskRequest,
    GetTaskRequest,
    Message,
    Role,
    SendMessageRequest,
    TaskState,
)

from malamo.a2a_server import FilingResearch, create_app, main
from malamo.agent_store import RunStore
from malamo.evidence import Investigation
from malamo.gemini import GeminiBudget
from malamo.sec import SecUnavailable

TOKEN = "test-token"
URL = "http://127.0.0.1:8513"
SESSION = ClientCallContext(state={"sessionId": "test"})


@asynccontextmanager
async def connect(research, streaming=True):
    """A real A2A client that finds the server through its Agent Card."""
    app = create_app(research, TOKEN, 8513)
    credentials = InMemoryContextCredentialStore()
    await credentials.set_credentials("test", "bearer", TOKEN)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url=URL
    ) as http:
        card = await A2ACardResolver(http, URL).get_agent_card()
        yield ClientFactory(
            ClientConfig(httpx_client=http, streaming=streaming)
        ).create(card, [AuthInterceptor(credentials)])


async def send(client, *parts, task_id="", message_id="m1"):
    """Send one message; return the final task and every status seen."""
    request = SendMessageRequest(
        message=Message(
            role=Role.ROLE_USER, message_id=message_id, task_id=task_id, parts=parts
        )
    )
    statuses = []
    async for event in client.send_message(request, context=SESSION):
        if event.HasField("task"):
            task_id = event.task.id
        elif event.HasField("status_update"):
            statuses.append(event.status_update.status)
    task = await client.get_task(GetTaskRequest(id=task_id), context=SESSION)
    return task, statuses


def text(value):
    return new_text_part(value)


def said(status):
    return get_message_text(status.message)


def live(tmp_path, policy, fixtures=SEC_FIXTURES, **options):
    source = CountingSource(fixtures)
    return FilingResearch(
        mode="live",
        run_store=tmp_path / "runs.sqlite",
        api_key="scripted",
        transport=policy.transport(),
        sources=lambda mode, fixture_dir: nullcontext(source),
        **options,
    )


def test_a_client_discovers_the_agent_and_gets_a_cited_answer(tmp_path):
    policy = Policy(pg_policy)

    async def run():
        async with connect(live(tmp_path, policy, INVESTOR_FILINGS)) as client:
            return await send(client, text(PG_QUESTION))

    task, statuses = asyncio.run(run())
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    assert said(task.status) == "Complete answer."
    progress = [said(s) for s in statuses if s.state == TaskState.TASK_STATE_WORKING]
    assert "Find the passage that lists the reportable segments." in progress

    [artifact] = task.artifacts
    assert artifact.metadata["status"] == "complete"
    assert "Grooming" in artifact.parts[0].text
    [data] = get_data_parts(artifact.parts)
    report = Investigation.model_validate(data)
    [finding] = report.agent.findings
    evidence = {record.id: record for record in report.agent.evidence}
    cited = evidence[finding.evidence_ids[0]]
    assert finding.quote in cited.text
    assert cited.source_url.startswith("https://www.sec.gov/Archives/")
    # The run is saved with the others, so the CLI can export its trace.
    assert RunStore(tmp_path / "runs.sqlite").exists(report.agent.run_id)


def test_figures_survive_the_protocol_exactly(tmp_path):
    async def run():
        async with connect(live(tmp_path, Policy(msft_policy))) as client:
            return await send(client, text(MSFT_QUESTION))

    task, _ = asyncio.run(run())
    [data] = get_data_parts(task.artifacts[0].parts)
    received = Investigation.model_validate(data)
    stored = RunStore(tmp_path / "runs.sqlite").report(received.agent.run_id)
    assert received == stored


def test_a_partial_answer_says_so_and_names_the_gap(tmp_path):
    demo = DEMOS["honest-unresolved"]
    research = live(tmp_path, Policy(demo.decide), demo.fixtures)

    async def run():
        async with connect(research) as client:
            return await send(
                client,
                new_data_part({"company": demo.company, "question": demo.question}),
            )

    task, _ = asyncio.run(run())
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    [artifact] = task.artifacts
    assert artifact.metadata["status"] == "partial"
    [gap] = artifact.metadata["unanswered"]
    assert said(task.status) == f"Partial answer. Not answered: {gap}"


@pytest.mark.parametrize(
    ("first", "asks"),
    [
        ("How did net income change?", "Which company"),
        ("Compare the net income of Microsoft and Apple.", "one company per task"),
    ],
)
def test_an_unclear_company_is_asked_for_before_any_model_call(tmp_path, first, asks):
    policy = Policy(msft_policy)

    async def run():
        async with connect(live(tmp_path, policy)) as client:
            waiting, _ = await send(client, text(first))
            turns_before_reply = len(policy.turns)
            done, _ = await send(
                client, text("Microsoft"), task_id=waiting.id, message_id="m2"
            )
            return waiting, turns_before_reply, done

    waiting, turns_before_reply, done = asyncio.run(run())
    assert waiting.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
    assert asks in said(waiting.status)
    assert turns_before_reply == 0
    assert done.id == waiting.id
    assert done.status.state == TaskState.TASK_STATE_COMPLETED
    [data] = get_data_parts(done.artifacts[0].parts)
    assert data["issuer"]["ticker"] == "MSFT"
    assert data["question"] == first


def test_a_misspelled_company_gets_suggestions_not_a_guess():
    async def run():
        async with connect(FilingResearch(fixture_dir=SEC_FIXTURES)) as client:
            return await send(
                client,
                new_data_part(
                    {"company": "Microsft", "question": "What does it sell?"}
                ),
            )

    task, _ = asyncio.run(run())
    assert task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
    assert "(MSFT)" in said(task.status)


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        ({"as_of": "2025-11-02"}, "on or before 2025-11-01"),
        ({"as_of": "soon"}, "as_of"),
        ({"ticker": "AAPL"}, "ticker"),
        ({"question": "x" * 601}, "question"),
    ],
)
def test_an_invalid_request_is_rejected_with_the_reason(data, reason):
    request = {"company": "AAPL", "question": "What does Apple sell?"} | data

    async def run():
        async with connect(FilingResearch(fixture_dir=SEC_FIXTURES)) as client:
            return await send(client, new_data_part(request))

    task, _ = asyncio.run(run())
    assert task.status.state == TaskState.TASK_STATE_REJECTED
    assert reason in said(task.status)


def test_offline_research_uses_the_snapshot_without_gemini():
    async def run():
        async with connect(FilingResearch(fixture_dir=SEC_FIXTURES)) as client:
            return await send(client, text("What does Apple sell?"))

    task, _ = asyncio.run(run())
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    [data] = get_data_parts(task.artifacts[0].parts)
    assert data["mode"] == "offline" and data["planner"] == "rules"


def test_a_model_failure_fails_the_task_but_keeps_the_evidence(tmp_path):
    def fail_after_one_tool(payload, turn):
        return msft_policy(payload, turn) if turn == 1 else reply({}, status=400)

    async def run():
        async with connect(live(tmp_path, Policy(fail_after_one_tool))) as client:
            return await send(client, text(MSFT_QUESTION))

    task, _ = asyncio.run(run())
    assert task.status.state == TaskState.TASK_STATE_FAILED
    assert "evidence is preserved" in said(task.status)
    [artifact] = task.artifacts
    assert artifact.metadata["status"] == "partial"


def test_the_request_budget_stops_paid_calls(tmp_path):
    policy = Policy(msft_policy)
    research = live(tmp_path, policy, budget=GeminiBudget(0))

    async def run():
        async with connect(research) as client:
            return await send(client, text(MSFT_QUESTION))

    task, _ = asyncio.run(run())
    assert task.status.state == TaskState.TASK_STATE_FAILED
    assert "budget is exhausted" in said(task.status)
    assert policy.requests == []


def test_an_sec_outage_fails_the_task():
    class Unavailable:
        def get(self, url):
            raise SecUnavailable("The SEC could not be reached.")

    research = FilingResearch(sources=lambda mode, path: nullcontext(Unavailable()))

    async def run():
        async with connect(research) as client:
            return await send(client, text("What does Apple sell?"))

    task, _ = asyncio.run(run())
    assert task.status.state == TaskState.TASK_STATE_FAILED
    assert said(task.status) == "The SEC could not be reached."


def test_cancelling_prevents_the_next_model_call(tmp_path):
    asked, answer = threading.Event(), threading.Event()

    def slow(payload, turn):
        asked.set()
        assert answer.wait(10)
        return msft_policy(payload, turn)

    policy = Policy(slow)

    async def run():
        # The in-memory transport buffers streams, so start without one.
        async with connect(live(tmp_path, policy), streaming=False) as client:
            request = SendMessageRequest(
                message=Message(
                    role=Role.ROLE_USER, message_id="m1", parts=[text(MSFT_QUESTION)]
                )
            )
            request.configuration.return_immediately = True
            async for event in client.send_message(request, context=SESSION):
                task_id = event.task.id
            assert await asyncio.to_thread(asked.wait, 10)
            cancelled = await client.cancel_task(
                CancelTaskRequest(id=task_id), context=SESSION
            )
            answer.set()
            return cancelled

    # asyncio.run waits for the research thread, so the count below is final.
    cancelled = asyncio.run(run())
    assert cancelled.status.state == TaskState.TASK_STATE_CANCELED
    assert len(policy.requests) == 1


def test_only_the_agent_card_is_public():
    app = create_app(FilingResearch(fixture_dir=SEC_FIXTURES), TOKEN, 8513)

    async def run():
        transport = httpx.ASGITransport(app)
        async with httpx.AsyncClient(transport=transport, base_url=URL) as http:
            card = await http.get("/.well-known/agent-card.json")
            missing = await http.post("/a2a", json={})
            wrong = await http.post(
                "/a2a", json={}, headers={"Authorization": "Bearer other"}
            )
            other_host = await http.get(
                "/.well-known/agent-card.json", headers={"Host": "example.com"}
            )
            return card, missing, wrong, other_host

    card, missing, wrong, other_host = asyncio.run(run())
    assert card.status_code == 200
    assert TOKEN not in card.text
    assert missing.status_code == wrong.status_code == 401
    assert other_host.status_code == 400


def test_the_server_does_not_start_without_its_credentials(monkeypatch, capsys):
    monkeypatch.delenv("MALAMO_A2A_TOKEN", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(SystemExit):
        main([])
    assert "MALAMO_A2A_TOKEN" in capsys.readouterr().err

    monkeypatch.setenv("MALAMO_A2A_TOKEN", TOKEN)
    with pytest.raises(SystemExit):
        main(["--live"])
    assert "GEMINI_API_KEY" in capsys.readouterr().err


def test_the_example_client_follows_a_running_server():
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    env = os.environ | {"MALAMO_A2A_TOKEN": TOKEN}
    server = subprocess.Popen(
        [sys.executable, "-m", "malamo.a2a_server", "--port", str(port)],
        cwd=ROOT,
        env=env,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(100):
            try:
                httpx.get(f"http://127.0.0.1:{port}/.well-known/agent-card.json")
                break
            except httpx.TransportError:
                time.sleep(0.1)
        result = subprocess.run(
            [
                sys.executable,
                "scripts/a2a_client.py",
                "What does the company sell?",
                "--url",
                f"http://127.0.0.1:{port}",
            ],
            cwd=ROOT,
            env=env,
            input="Apple\n",
            capture_output=True,
            encoding="utf-8",
            timeout=30,
        )
    finally:
        server.terminate()
        server.wait(10)
    assert result.returncode == 0, result.stderr
    assert "Which company is the question about?" in result.stdout
    assert "# Apple Inc. investigation" in result.stdout
