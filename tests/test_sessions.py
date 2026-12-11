"""Anonymous guest sessions keep every visitor's work private and temporary.

Each test acts as one or more independent browser tabs. Isolation is checked
through the API itself, with direct requests for another visitor's IDs.
"""

import hashlib
import json
import sqlite3
from contextlib import nullcontext
from functools import partial
from pathlib import Path

import httpx
import pytest
from agent_mocks import MSFT_QUESTION, SEC_FIXTURES, CountingSource, Policy, msft_policy
from visitor import VisitorClient

from malamo import web
from malamo.agent_store import RunStore
from malamo.evidence import Investigation
from malamo.gemini import request_json
from malamo.report_history import list_reports, save_report
from malamo.sessions import SESSION_HEADER, RateLimiter, SessionPolicy, SessionStore

UPS_REPORT = (
    Path(__file__).resolve().parents[1] / "examples" / "ups-operating-cash-flow.json"
)


def tab(app) -> VisitorClient:
    return VisitorClient(app, base_url="http://127.0.0.1")


def save_ups(client) -> str:
    response = client.post(
        "/api/reports",
        json={
            "kind": "investigate",
            "report": json.loads(UPS_REPORT.read_text(encoding="utf-8")),
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["report_id"]


def new_chat(client, context=None) -> httpx.Response:
    return client.post(
        "/api/conversations", json={"context": context or {"kind": "unscoped"}}
    )


def rows(database: Path, sql: str) -> list:
    with sqlite3.connect(database) as connection:
        return connection.execute(sql).fetchall()


@pytest.fixture
def app(tmp_path):
    return web.create_app(SEC_FIXTURES, tmp_path / "history.sqlite")


def test_visitors_get_independent_empty_workspaces_and_cannot_reach_each_other(app):
    with tab(app) as alice, tab(app) as bob:
        assert alice.get("/api/conversations").json() == []
        assert bob.get("/api/reports").json() == []
        assert alice.headers[SESSION_HEADER] != bob.headers[SESSION_HEADER]

        chat = new_chat(alice).json()["conversation"]["id"]
        report_id = save_ups(alice)
        report_chat = new_chat(alice, {"kind": "report", "report_id": report_id})
        assert report_chat.status_code == 201

        # Alice sees her own work.
        assert {c["id"] for c in alice.get("/api/conversations").json()} >= {chat}
        assert [r["report_id"] for r in alice.get("/api/reports").json()] == [report_id]
        assert alice.get(f"/api/reports/{report_id}").status_code == 200

        # Bob sees nothing, and every direct request for Alice's IDs fails.
        assert bob.get("/api/conversations").json() == []
        assert bob.get("/api/reports").json() == []
        chat_url = f"/api/conversations/{chat}"
        assert bob.get(chat_url).status_code == 404
        assert bob.patch(chat_url, json={"title": "Mine now"}).status_code == 404
        assert bob.delete(chat_url).status_code == 404
        turn = bob.post(f"{chat_url}/messages", json={"question": "Hello"})
        assert turn.status_code == 404
        assert bob.get(f"/api/reports/{report_id}").status_code == 404
        # Nor can Bob discuss Alice's report in Explore.
        assert (
            new_chat(bob, {"kind": "report", "report_id": report_id}).status_code == 404
        )
        mine = new_chat(bob).json()["conversation"]["id"]
        attach = bob.patch(
            f"/api/conversations/{mine}",
            json={"context": {"kind": "report", "report_id": report_id}},
        )
        assert attach.status_code == 404
        assist = bob.post(
            "/api/assistant",
            json={
                "question": "Summarize the findings",
                "action": "overview",
                "context": {"kind": "report", "report_id": report_id},
            },
        )
        assert assist.status_code == 404

        # Alice's chat is untouched by Bob's attempts.
        assert alice.get(chat_url).json()["conversation"]["title"] == "New chat"


def test_requests_without_a_live_session_are_refused(app):
    with tab(app) as anonymous:
        anonymous._opening = True  # never open a session
        for method, url in [
            ("GET", "/api/conversations"),
            ("GET", "/api/reports"),
            ("GET", f"/api/reports/{'a' * 64}"),
            ("GET", f"/api/runs/{'a' * 64}"),
            ("GET", "/api/issuers?q=apple&mode=offline"),
        ]:
            response = anonymous.request(method, url)
            assert response.status_code == 401, url
            assert response.json()["code"] == "session_ended"
        forged = anonymous.get(
            "/api/conversations", headers={SESSION_HEADER: "not-a-real-session"}
        )
        assert forged.status_code == 401
        # The public configuration needs no session.
        assert anonymous.get("/api/config").json()["session"] == {
            "idle_minutes": 30,
            "max_hours": 8.0,
        }


def test_refreshing_keeps_the_session_and_reset_deletes_everything(app, tmp_path):
    database = tmp_path / "history.sqlite"
    with tab(app) as visitor:
        chat = new_chat(visitor).json()["conversation"]["id"]
        report_id = save_ups(visitor)
        token = visitor.headers[SESSION_HEADER]

    # A refresh is the same tab sending the same token.
    with tab(app) as refreshed:
        refreshed.headers[SESSION_HEADER] = token
        assert refreshed.get(f"/api/conversations/{chat}").status_code == 200
        assert refreshed.get("/api/session").status_code == 200

        assert refreshed.delete("/api/session").json() == {"status": "ended"}
        # The old token no longer works, even with the IDs.
        assert refreshed.get(f"/api/conversations/{chat}").status_code == 401
        assert refreshed.get(f"/api/reports/{report_id}").status_code == 401

    # The records are gone from the database, not just hidden.
    assert rows(database, "SELECT id FROM conversations") == []
    assert list_reports(database) == []
    assert rows(database, "SELECT * FROM session_items") == []

    with tab(app) as fresh:
        assert fresh.get("/api/conversations").json() == []


def test_expired_sessions_lose_access_and_are_swept(tmp_path, monkeypatch):
    database = tmp_path / "history.sqlite"
    # The test moves this clock, so a slow machine cannot expire the session early.
    clock = {"now": 1000.0}
    monkeypatch.setattr(
        web, "SessionStore", partial(SessionStore, clock=lambda: clock["now"])
    )
    policy = SessionPolicy(idle_seconds=60, max_seconds=600, sweep_seconds=0)
    app = web.create_app(SEC_FIXTURES, database, session_policy=policy)
    with tab(app) as visitor:
        chat = new_chat(visitor).json()["conversation"]["id"]
        save_ups(visitor)
        clock["now"] += 61  # idle past the limit, well within the maximum age
        assert visitor.get(f"/api/conversations/{chat}").status_code == 401
    # The next visitor's request runs the sweep.
    with tab(app) as other:
        assert other.get("/api/reports").json() == []
    assert rows(database, "SELECT id FROM conversations") == []
    assert list_reports(database) == []
    assert rows(database, "SELECT * FROM visitor_sessions WHERE last_seen < 0") == []


def test_maximum_lifetime_ends_an_active_session(tmp_path):
    clock = {"now": 1000.0}
    store = SessionStore(
        tmp_path / "s.sqlite",
        SessionPolicy(idle_seconds=60, max_seconds=100),
        clock=lambda: clock["now"],
    )
    token = store.create()
    for _ in range(4):
        clock["now"] += 40  # active every 40 seconds, never idle
        if clock["now"] - 1000 <= 100:
            assert store.resolve(token)
    assert store.resolve(token) is None


def test_development_data_from_before_sessions_is_never_served(app, tmp_path):
    database = tmp_path / "history.sqlite"
    legacy = Investigation.model_validate_json(UPS_REPORT.read_text(encoding="utf-8"))
    legacy_id = save_report(database, legacy)
    with tab(app) as visitor:
        assert visitor.get("/api/reports").json() == []
        assert visitor.get(f"/api/reports/{legacy_id}").status_code == 404


def test_an_identical_report_held_by_two_visitors_survives_one_reset(app):
    with tab(app) as alice, tab(app) as bob:
        shared = save_ups(alice)
        assert save_ups(bob) == shared  # report IDs are content hashes
        alice.delete("/api/session")
        assert bob.get(f"/api/reports/{shared}").status_code == 200


def test_investigations_and_their_runs_are_private(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(web, "_gemini_configured", lambda: True)
    source = CountingSource(SEC_FIXTURES)
    monkeypatch.setattr(web, "open_source", lambda mode, path: nullcontext(source))
    transport = Policy(msft_policy).transport()
    monkeypatch.setattr(
        "malamo.agent.request_json",
        lambda *a, **k: request_json(*a, **{**k, "transport": transport}),
    )
    request = {
        "workflow": "investigate",
        "company": "MSFT",
        "cik": 789019,
        "question": MSFT_QUESTION,
        "mode": "live",
    }
    app = web.create_app(SEC_FIXTURES, tmp_path / "history.sqlite")
    with tab(app) as alice, tab(app) as bob:
        events = [
            json.loads(line)
            for line in alice.post("/api/research", json=request).iter_lines()
        ]
        run_id = next(e["run_id"] for e in events if e.get("run_id"))
        result = events[-1]
        assert result["type"] == "result" and result["saved"]
        assert alice.get(f"/api/runs/{run_id}").status_code == 200
        assert bob.get(f"/api/runs/{run_id}").status_code == 404
        assert bob.post(f"/api/runs/{run_id}/resume", json={}).status_code == 404
        assert bob.get(f"/api/reports/{result['report_id']}").status_code == 404

        alice.delete("/api/session")
    store = RunStore(tmp_path / "history.sqlite.runs.sqlite")
    assert not store.exists(run_id)


def test_a_session_that_ends_during_research_keeps_nothing(tmp_path, monkeypatch):
    database = tmp_path / "history.sqlite"
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(web, "_gemini_configured", lambda: True)
    source = CountingSource(SEC_FIXTURES)
    monkeypatch.setattr(web, "open_source", lambda mode, path: nullcontext(source))
    holder = {}

    def end_midway(payload, turn):
        if turn == 1:
            # The visitor resets their workspace while Gemini is working.
            SessionStore(database).end(holder["key"])
        return msft_policy(payload, turn)

    transport = Policy(end_midway).transport()
    monkeypatch.setattr(
        "malamo.agent.request_json",
        lambda *a, **k: request_json(*a, **{**k, "transport": transport}),
    )
    app = web.create_app(SEC_FIXTURES, database)
    with tab(app) as visitor:
        token = visitor.open_session()
        holder["key"] = hashlib.sha256(token.encode()).hexdigest()
        events = [
            json.loads(line)
            for line in visitor.post(
                "/api/research",
                json={
                    "workflow": "investigate",
                    "company": "MSFT",
                    "cik": 789019,
                    "question": MSFT_QUESTION,
                    "mode": "live",
                },
            ).iter_lines()
        ]
    assert events[-1]["type"] == "error"
    assert list_reports(database) == []
    runs = database.with_name("history.sqlite.runs.sqlite")
    assert rows(runs, "SELECT run_id FROM runs") == []


def test_new_sessions_do_not_bypass_the_request_limits(tmp_path):
    app = web.create_app(
        SEC_FIXTURES,
        tmp_path / "history.sqlite",
        abuse=web.AbuseLimits(sessions_per_hour=2, lookups_per_hour=3),
    )
    with tab(app) as first:
        assert first.open_session() and first.open_session()
        assert first.post("/api/session", json={}).status_code == 429
    # Lookups are limited per address, whichever session asks.
    with tab(app) as one:
        one.headers[SESSION_HEADER] = first.headers[SESSION_HEADER]
        codes = [
            one.get("/api/issuers?q=apple&mode=offline").status_code for _ in range(4)
        ]
    assert codes == [200, 200, 200, 429]


def test_one_research_request_per_session_and_a_few_overall():
    active = web.ActiveResearch(2)
    assert active.start("a") is None
    assert "still running" in active.start("a")
    assert active.start("b") is None
    assert "busy" in active.start("c")
    active.finish("a")
    assert active.start("c") is None


def test_rate_limiter_uses_a_sliding_window():
    clock = {"now": 0.0}
    limiter = RateLimiter(2, 10, clock=lambda: clock["now"])
    assert limiter.allow("x") and limiter.allow("x") and not limiter.allow("x")
    assert limiter.allow("y")
    clock["now"] = 10.5
    assert limiter.allow("x")


def test_shared_caches_outlive_the_runs_that_filled_them(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    store.save_directory("abc", [["MSFT", 789019]])
    store.create("r" * 64, {"phase": "collecting"}, owner="me")
    store.delete("r" * 64)
    assert not store.exists("r" * 64)
    assert store.directory("abc") == [["MSFT", 789019]]


def test_every_response_carries_browser_protections(app):
    with tab(app) as visitor:
        for response in (visitor.get("/"), visitor.get("/api/config")):
            assert "script-src 'self'" in response.headers["content-security-policy"]
            assert response.headers["x-frame-options"] == "DENY"
            assert response.headers["x-content-type-options"] == "nosniff"


def test_oversized_request_bodies_are_refused(app):
    with tab(app) as visitor:
        padding = "x" * (web.MAX_BODY_BYTES + 1)
        response = visitor.post(
            "/api/reports", json={"kind": "investigate", "report": {"p": padding}}
        )
        assert response.status_code == 413


def test_usage_statistics_are_for_the_operator_only(tmp_path):
    database = tmp_path / "history.sqlite"
    with tab(web.create_app(SEC_FIXTURES, database)) as visitor:
        assert visitor.get("/api/usage").status_code == 404  # no token configured
    app = web.create_app(SEC_FIXTURES, database, operator_token="secret-token")
    with tab(app) as visitor:
        assert visitor.get("/api/usage").status_code == 404
        wrong = {"Authorization": "Bearer wrong"}
        assert visitor.get("/api/usage", headers=wrong).status_code == 404
        right = {"Authorization": "Bearer secret-token"}
        assert visitor.get("/api/usage", headers=right).json()["tokens"]["tokens"] == 0


def test_a_session_can_hold_only_so_many_reports_and_chats(tmp_path):
    limits = web.AbuseLimits(reports_per_session=1, chats_per_session=2)
    app = web.create_app(SEC_FIXTURES, tmp_path / "history.sqlite", abuse=limits)
    with tab(app) as visitor:
        save_ups(visitor)
        again = visitor.post(
            "/api/reports",
            json={
                "kind": "investigate",
                "report": json.loads(UPS_REPORT.read_text(encoding="utf-8")),
            },
        )
        assert again.status_code == 429
        assert new_chat(visitor).status_code == 201
        assert new_chat(visitor).status_code == 201
        assert new_chat(visitor).status_code == 429
        # Deleting a chat makes room again.
        first = visitor.get("/api/conversations").json()[0]["id"]
        assert visitor.delete(f"/api/conversations/{first}").status_code == 200
        assert new_chat(visitor).status_code == 201
