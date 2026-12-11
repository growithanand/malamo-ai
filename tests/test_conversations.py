"""Saved Explore conversations, their bounded model context and usage tracking.

Gemini is served from a local mock transport, so every request runs through
the real send path, including usage recording with the tokens the
"provider" reports. No request leaves the machine.
"""

import json
import threading
from pathlib import Path

import httpx
import pytest

from malamo import explore
from malamo.assistant import ConversationTurn
from malamo.conversations import derive_title, recent_context
from malamo.usage import Limits, UsageError, UsageLedger

TestClient = pytest.importorskip("starlette.testclient").TestClient
VisitorClient = pytest.importorskip("visitor").VisitorClient
web = pytest.importorskip("malamo.web")
pytest.importorskip("google.genai")
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sec"


class Gemini:
    """A mock Gemini endpoint: one scripted reply per request, usage included."""

    def __init__(self, monkeypatch):
        from malamo.gemini import request_json

        self.payloads: list[dict] = []
        self.replies: list[object] = []
        self.usage = {
            "total_input_tokens": 900,
            "total_output_tokens": 150,
            "total_thought_tokens": 250,
            "total_tokens": 1300,
        }

        def respond(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            self.payloads.append(json.loads(body["input"]))
            reply = self.replies.pop(0) if self.replies else None
            if isinstance(reply, Exception):
                raise reply
            if isinstance(reply, int):
                return httpx.Response(reply, json={"error": {"message": "no"}})
            text = reply or {
                "action": "answer",
                "general_explanation": f"Answer {len(self.payloads)}.",
            }
            data = {
                "id": f"reply-{len(self.payloads)}",
                "object": "interaction",
                "status": "completed",
                "model": "gemini-3.8-flash",
                "steps": [
                    {
                        "type": "model_output",
                        "content": [{"type": "text", "text": json.dumps(text)}],
                    }
                ],
            }
            if self.usage is not None:
                data["usage"] = self.usage
            return httpx.Response(200, json=data)

        monkeypatch.setenv("GEMINI_API_KEY", "test-key-0123456789")
        monkeypatch.delenv("MALAMO_SEC_USER_AGENT", raising=False)
        monkeypatch.setattr(web, "_gemini_configured", lambda: True)
        monkeypatch.setattr(
            explore,
            "request_json",
            lambda *args, **kwargs: request_json(
                *args, **kwargs, transport=httpx.MockTransport(respond)
            ),
        )


@pytest.fixture
def gemini(monkeypatch):
    return Gemini(monkeypatch)


OPERATOR = "operator-test-token"
AS_OPERATOR = {"Authorization": f"Bearer {OPERATOR}"}


def workspace(path: Path, **limits) -> TestClient:
    app = web.create_app(
        FIXTURES, path, limits=Limits(**limits), operator_token=OPERATOR
    )
    return VisitorClient(app, base_url="http://127.0.0.1")


def new_chat(client, **body):
    response = client.post("/api/conversations", json=body)
    assert response.status_code == 201
    return response.json()["conversation"]["id"]


def say(client, conversation_id, question, status=200, **extra):
    response = client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={"question": question, **extra},
    )
    assert response.status_code == status, response.text
    return response.json()


def test_conversations_persist_and_are_managed_across_restarts(tmp_path, gemini):
    database = tmp_path / "history.sqlite"
    with workspace(database) as client:
        first = new_chat(client)
        assert client.get("/api/conversations").json()[0]["title"] == "New chat"
        say(client, first, "What is free cash flow? And why does it matter?")
        second = new_chat(client)
        say(client, second, "how do interest rates affect bank profits")
        listed = client.get("/api/conversations").json()
        # Most recent activity first; titles come from the first question.
        assert [item["id"] for item in listed] == [second, first]
        assert listed[0]["title"] == "How do interest rates affect bank profits"
        assert listed[1]["title"] == "What is free cash flow"
        say(client, first, "Give me an example")
        assert client.get("/api/conversations").json()[0]["id"] == first
        token = client.headers["x-malamo-session"]

    # A new process reads the same session's conversations, messages and state.
    with workspace(database) as client:
        client.headers["x-malamo-session"] = token
        detail = client.get(f"/api/conversations/{first}").json()
        assert [m["role"] for m in detail["messages"]] == ["user", "assistant"] * 2
        assert detail["messages"][2]["text"] == "Give me an example"
        assert detail["messages"][1]["answer"]["general_explanation"] == "Answer 1."
        renamed = client.patch(
            f"/api/conversations/{first}", json={"title": "  Cash   flow basics "}
        )
        assert renamed.json()["conversation"]["title"] == "Cash flow basics"
        # A renamed chat keeps its title after later turns.
        say(client, first, "And for a bank?")
        assert client.get(f"/api/conversations/{first}").json()["conversation"][
            "title"
        ] == ("Cash flow basics")
        assert client.delete(f"/api/conversations/{first}").status_code == 200
        assert client.get(f"/api/conversations/{first}").status_code == 404
        assert [item["id"] for item in client.get("/api/conversations").json()] == [
            second
        ]


def test_each_conversation_sends_only_its_own_recent_turns(tmp_path, gemini):
    with workspace(tmp_path / "history.sqlite") as client:
        apples = new_chat(client)
        rates = new_chat(client)
        say(client, apples, "Who are Apple's competitors?")
        say(client, rates, "What is the yield curve?")
        say(client, apples, "Which of them is biggest?")
        say(client, rates, "Why does inversion matter?")

    sent = gemini.payloads
    assert sent[2]["recent_turns"] == [
        {"question": "Who are Apple's competitors?", "answer": "Answer 1."}
    ]
    assert sent[3]["recent_turns"] == [
        {"question": "What is the yield curve?", "answer": "Answer 2."}
    ]
    assert sent[3]["question"] == "Why does inversion matter?"
    assert "Apple" not in json.dumps(sent[3])


def test_long_conversations_keep_full_history_but_bound_the_model_context(
    tmp_path, gemini
):
    with workspace(tmp_path / "history.sqlite", context_tokens=60) as client:
        chat = new_chat(client)
        for number in range(1, 9):
            say(client, chat, f"Question number {number} about margins?")
        detail = client.get(f"/api/conversations/{chat}").json()

    assert len(detail["messages"]) == 16
    window = gemini.payloads[-1]["recent_turns"]
    # The newest turns that fit the budget, oldest first, with no gaps.
    assert 1 <= len(window) < 7
    numbers = [int(turn["question"].split()[2]) for turn in window]
    assert numbers == list(range(8 - len(window), 8))
    # The latest request itself is always sent.
    assert gemini.payloads[-1]["question"] == "Question number 8 about margins?"


def test_recent_context_keeps_whole_turns_within_budget():
    turns = [ConversationTurn(question=f"Q{i}?", answer="x" * 30) for i in range(1, 6)]
    kept = recent_context(turns, token_budget=25, max_turns=12)
    assert [turn.question for turn in kept] == ["Q4?", "Q5?"]
    assert recent_context(turns, token_budget=10_000, max_turns=3) == turns[-3:]
    assert recent_context(turns, token_budget=5, max_turns=12) == []


def test_titles_are_short_and_readable():
    assert derive_title("  what is EBITDA?  ") == "What is EBITDA"
    long = derive_title("explain " + "the difference between gross and net " * 4)
    assert long.endswith("…") and len(long) <= 61
    assert derive_title("?") == "New chat"


def usage_rows(client):
    return {
        row["status"]: row
        for row in client.get("/api/usage", headers=AS_OPERATOR).json()["tokens"][
            "breakdown"
        ]
    }


def test_provider_reported_tokens_are_recorded_including_thinking(tmp_path, gemini):
    with workspace(tmp_path / "history.sqlite") as client:
        chat = new_chat(client)
        say(client, chat, "What is working capital?")
        gemini.usage = None  # The provider omits usage metadata.
        say(client, chat, "And negative working capital?")
        rows = usage_rows(client)
        tokens = client.get("/api/usage", headers=AS_OPERATOR).json()["tokens"]

    assert rows["settled"]["tokens"] == 1300
    assert rows["settled"]["thinking"] == 250
    # Unknown usage is recorded at the worst-case estimate, never as zero.
    assert rows["unknown"]["requests"] == 1
    assert rows["unknown"]["tokens"] > Limits().explore_output_tokens
    assert tokens["tokens"] == 1300 + rows["unknown"]["tokens"]


def test_failed_turns_are_not_stored_and_record_only_what_may_have_run(
    tmp_path, gemini
):
    gemini.replies = [500, httpx.ReadTimeout("slow")]
    with workspace(tmp_path / "history.sqlite") as client:
        chat = new_chat(client)
        rejected = say(client, chat, "What is a dividend?")
        assert rejected["stored"] is False
        assert rejected["reply"]["response_mode"] == "error"
        assert "temporarily unavailable" in rejected["reply"]["message"]
        timed_out = say(client, chat, "What is a dividend?")
        assert timed_out["stored"] is False
        assert client.get(f"/api/conversations/{chat}").json()["messages"] == []
        rows = usage_rows(client)
    # An HTTP rejection generated nothing; a timeout may have been billed.
    assert rows["rejected"]["tokens"] == 0
    assert rows["unknown"]["tokens"] > 0


def test_long_conversations_are_never_blocked_by_token_usage(tmp_path, gemini):
    # Far more than any former per-chat budget: provider spending controls,
    # not MALAMO, decide when generation stops.
    gemini.usage = {**gemini.usage, "total_tokens": 250_000}
    with workspace(tmp_path / "history.sqlite") as client:
        chat = new_chat(client)
        for number in range(1, 7):
            reply = say(client, chat, f"Follow-up question {number}?")
            assert reply["stored"] is True
        detail = client.get(f"/api/conversations/{chat}").json()
    assert len(detail["messages"]) == 12
    assert "usage" not in detail and "usage" not in reply


def test_quota_exhaustion_is_explained_and_keeps_the_conversation(tmp_path, gemini):
    with workspace(tmp_path / "history.sqlite") as client:
        chat = new_chat(client)
        say(client, chat, "What is a bond?")
        gemini.replies = [429]
        paused = say(client, chat, "What is a coupon?")
        assert paused["stored"] is False
        assert paused["reply"]["failure_kind"] == "provider"
        assert "quota or spending limit" in paused["reply"]["message"]
        # The earlier history is intact, and the chat continues once Gemini
        # is available again.
        resumed = say(client, chat, "What is a coupon?")
        assert resumed["stored"] is True
        messages = client.get(f"/api/conversations/{chat}").json()["messages"]
    assert [m["text"] for m in messages if m["role"] == "user"] == [
        "What is a bond?",
        "What is a coupon?",
    ]


def test_request_limit_refuses_oversized_requests(tmp_path, gemini):
    with workspace(tmp_path / "history.sqlite", request_tokens=500) as client:
        chat = new_chat(client)
        refused = say(client, chat, "What is EBITDA?", status=413)
    assert "one request" in refused["message"]
    assert gemini.payloads == []


def test_usage_tracking_failures_never_fail_a_request(tmp_path, gemini, monkeypatch):
    def broken(*_args, **_kwargs):
        raise UsageError("Cannot access the Gemini usage ledger.")

    monkeypatch.setattr(UsageLedger, "record", broken)
    with workspace(tmp_path / "history.sqlite") as client:
        chat = new_chat(client)
        assert say(client, chat, "What is a margin?")["stored"] is True


def test_one_turn_at_a_time_per_conversation(tmp_path, gemini, monkeypatch):
    with workspace(tmp_path / "history.sqlite") as client:
        chat = new_chat(client)
        entered, release = threading.Event(), threading.Event()
        original = explore.request_json

        def slow(*args, **kwargs):
            entered.set()
            release.wait(5)
            return original(*args, **kwargs)

        monkeypatch.setattr(explore, "request_json", slow)
        results = []
        worker = threading.Thread(
            target=lambda: results.append(say(client, chat, "What is beta?"))
        )
        worker.start()
        assert entered.wait(5)
        busy = client.post(
            f"/api/conversations/{chat}/messages", json={"question": "Hello?"}
        )
        release.set()
        worker.join()
    assert busy.status_code == 409
    assert results[0]["stored"] is True


def test_conversation_ids_and_inputs_are_validated(tmp_path, gemini):
    with workspace(tmp_path / "history.sqlite") as client:
        assert client.get("/api/conversations/not-an-id").status_code == 404
        assert client.get(f"/api/conversations/{'a' * 32}").status_code == 404
        chat = new_chat(client)
        assert (
            client.patch(f"/api/conversations/{chat}", json={"title": "  "}).status_code
            == 422
        )
        assert (
            client.post(
                f"/api/conversations/{chat}/messages",
                json={"question": "Hi", "history": [{"question": "x", "answer": "y"}]},
            ).status_code
            == 422
        )
        cross_site = client.delete(
            f"/api/conversations/{chat}", headers={"Origin": "https://example.com"}
        )
        assert cross_site.status_code == 403


def test_company_browsing_state_belongs_to_its_conversation(tmp_path, gemini):
    with workspace(tmp_path / "history.sqlite") as client:
        browsing = new_chat(client)
        listed = say(
            client,
            browsing,
            "Microsoft",
            action="company_search",
            lookup_mode="offline",
        )
        assert listed["state"]["browse"]["query"] == "Microsoft"
        other = new_chat(client)
        assert (
            client.get(f"/api/conversations/{other}").json()["state"]["browse"] is None
        )
        # Gemini sees the list only in the conversation that browsed it.
        say(client, browsing, "Tell me about the first one")
        say(client, other, "Tell me about the first one")
    assert gemini.payloads[0]["company_browse"]["recent_tickers"] == ["MSFT"]
    assert gemini.payloads[1]["company_browse"] is None


def test_saved_reports_attach_to_chats_and_scope_their_questions(tmp_path, gemini):
    report = json.loads(
        (FIXTURES.parents[2] / "examples" / "ups-operating-cash-flow.json").read_text(
            encoding="utf-8"
        )
    )
    with workspace(tmp_path / "history.sqlite") as client:
        saved = client.post(
            "/api/reports", json={"kind": "investigate", "report": report}
        )
        context = {"kind": "report", "report_id": saved.json()["report_id"]}
        created = client.post("/api/conversations", json={"context": context}).json()
        assert created["state"]["context"] == context
        assert created["conversation"]["title"].startswith("About ")
        chat = created["conversation"]["id"]
        local = say(client, chat, "Summarize the findings", action="overview")
        assert local["stored"] is True and gemini.payloads == []
        # Research started from another chat attaches its report there.
        other = new_chat(client)
        attached = client.patch(
            f"/api/conversations/{other}", json={"context": context}
        ).json()
        assert attached["state"]["context"] == context
        assert attached["state"]["context_label"] is not None
        missing = client.patch(
            f"/api/conversations/{other}",
            json={"context": {"kind": "report", "report_id": "0" * 64}},
        )
        assert missing.status_code == 404


def test_the_workspace_has_no_request_cap_unless_configured(tmp_path, gemini):
    with workspace(tmp_path / "history.sqlite") as client:
        chat = new_chat(client)
        for number in range(1, 4):
            assert say(client, chat, f"Question {number}?")["stored"] is True
        counter = client.get("/api/usage", headers=AS_OPERATOR).json()
    assert counter["limit"] is None and counter["attempted"] == 3
