import json
from contextlib import nullcontext
from pathlib import Path

import httpx
import pytest

TestClient = pytest.importorskip("starlette.testclient").TestClient
web = pytest.importorskip("malamo.web")
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sec"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("MALAMO_SEC_USER_AGENT", raising=False)
    app = web.create_app(FIXTURES, tmp_path / "history.sqlite")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def test_config_shows_the_local_snapshot(client):
    assert client.get("/api/config").json() == {
        "snapshot_date": "2025-11-01",
        "snapshot_tickers": ["AAPL", "CAT", "COST", "MSFT"],
        "gemini_configured": False,
        "live_configured": False,
        "offline_only": False,
    }


@pytest.mark.parametrize(
    ("workflow", "question"),
    [
        ("research", ""),
        ("ask", "What does Apple sell?"),
        ("compare", "How did component supply risks change?"),
        ("investigate", "What does Apple sell?"),
    ],
)
def test_research_uses_existing_reports_and_can_be_saved(client, workflow, question):
    response = client.post(
        "/api/research",
        json={"workflow": workflow, "company": "Apple", "question": question},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    messages = [json.loads(line) for line in response.iter_lines()]
    assert messages[0]["type"] == "activity"
    result = messages[-1]
    assert result["type"] == "result"
    assert result["kind"] == workflow
    assert result["report"]["issuer"]["ticker"] == "AAPL"
    assert result["report"]["status"] == "complete"
    assert result["report"]["sources"]
    assert result["markdown"].startswith("# ")

    save_payload = {"kind": result["kind"], "report": result["report"]}
    if workflow == "investigate":
        assert result["saved"] is True
        assert len(client.get("/api/reports").json()) == 1
    else:
        assert client.get("/api/reports").json() == []
    for _ in range(2):
        assert client.post("/api/reports", json=save_payload).json() == {
            "status": "saved"
        }
    (saved,) = client.get("/api/reports").json()
    assert saved["kind"] == workflow
    assert saved["company"] == "AAPL"
    assert client.get(f"/api/reports/{saved['report_id']}").json() == {
        "kind": workflow,
        "report": result["report"],
        "markdown": result["markdown"],
    }


def test_investigation_stream_tracks_both_steps(client):
    response = client.post(
        "/api/research",
        json={
            "workflow": "investigate",
            "company": "MSFT",
            "question": (
                "How did Microsoft's operating cash flow change, "
                "and what did management report about it?"
            ),
        },
    )
    events = [json.loads(line) for line in response.iter_lines()]
    assert events[0] == {"type": "activity", "status": "planning"}
    assert [
        tuple(step["status"] for step in event["steps"]) for event in events[1:-1]
    ] == [
        ("running", "queued"),
        ("complete", "running"),
        ("complete", "complete"),
    ]
    assert (
        events[-1]["report"]["metric_changes"][0]["absolute_change"] == 17_614_000_000
    )


def test_follow_up_uses_the_existing_issuer_and_cutoff(client):
    response = client.post(
        "/api/research",
        json={
            "workflow": "ask",
            "company": "AAPL",
            "question": "What does Apple sell?",
            "cik": 320193,
            "as_of": "2025-10-30",
        },
    )
    result = json.loads(list(response.iter_lines())[-1])
    assert result["type"] == "result"
    assert result["report"]["filing"]["period_end"] == "2024-09-28"


def test_validation_rejects_unavailable_cutoffs_and_paid_offline_requests(client):
    payload = {
        "workflow": "ask",
        "company": "MSFT",
        "question": "How does it make money?",
    }
    response = client.post("/api/research", json={**payload, "as_of": "2025-11-02"})
    assert json.loads(list(response.iter_lines())[-1]) == {
        "type": "error",
        "message": "The filing cutoff must be on or before 2025-11-01.",
    }
    response = client.post("/api/research", json={**payload, "use_gemini": True})
    assert response.status_code == 422
    assert (
        "requires a live investigation or filing question" in response.json()["message"]
    )


def test_paid_request_requires_its_explicit_opt_in(client, monkeypatch):
    calls = []
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(web, "_gemini_configured", lambda: True)
    # Replace the live source with a fixture to test the opt-in without network access.
    monkeypatch.setattr(
        web, "open_source", lambda _mode, path: nullcontext(web.FixtureSecSource(path))
    )
    monkeypatch.setattr(web, "add_gemini_synthesis", lambda *_: calls.append(True))
    request = {
        "workflow": "ask",
        "company": "MSFT",
        "question": "How does Microsoft make money?",
        "mode": "live",
    }
    assert client.post("/api/research", json=request).status_code == 200
    assert not calls
    assert (
        client.post("/api/research", json={**request, "use_gemini": True}).status_code
        == 200
    )
    assert calls == [True]


@pytest.mark.parametrize(
    ("valid_citation", "transient_503"),
    [(True, False), (False, False), (True, True)],
)
def test_gemini_investigation_saves_the_plan_and_cited_summary(
    client, monkeypatch, valid_citation, transient_503
):
    pytest.importorskip("google.genai")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(
        web, "open_source", lambda _mode, path: nullcontext(web.FixtureSecSource(path))
    )
    requests = []
    delays = []
    monkeypatch.setattr("malamo.gemini.sleep", delays.append)
    question = "What does Apple sell?"
    quote = "smartphones, personal computers, tablets, wearables and accessories"

    def reply(request):
        assert request.url.path == "/v1/interactions"
        body = json.loads(request.content)
        assert body["store"] is False
        prompt = json.loads(body["input"])
        requests.append(prompt)
        if "excerpts" in prompt:
            if transient_503 and len(requests) == 2:
                return httpx.Response(
                    503, json={"error": {"message": "Unavailable", "code": 503}}
                )
            assert prompt["question"] == question
            excerpt = next(item for item in prompt["excerpts"] if quote in item["text"])
            payload = {
                "unanswered": [],
                "claims": [
                    {
                        "text": "Apple sells smartphones, personal computers, tablets, wearables and accessories.",
                        "evidence_id": excerpt["id"]
                        if valid_citation
                        else "made-up-id",
                        "quote": quote,
                    }
                ],
            }
        else:
            assert set(prompt) == {"company", "question"}
            payload = {
                "steps": [
                    {
                        "tool": "ask",
                        "focus": "What smartphones, personal computers and tablets does Apple sell?",
                    }
                ]
            }
        return httpx.Response(
            200,
            json={
                "id": "test-response",
                "object": "interaction",
                "status": "completed",
                "model": web.DEFAULT_MODEL,
                "steps": [
                    {
                        "type": "model_output",
                        "content": [{"type": "text", "text": json.dumps(payload)}],
                    }
                ],
                "usage": {
                    "total_input_tokens": 90,
                    "total_output_tokens": 25,
                    "total_tokens": 115,
                },
            },
        )

    investigate = web.investigate
    monkeypatch.setattr(
        web,
        "investigate",
        lambda *args, **kwargs: investigate(
            *args, **kwargs, transport=httpx.MockTransport(reply)
        ),
    )
    response = client.post(
        "/api/research",
        json={
            "workflow": "investigate",
            "company": "Apple",
            "question": question,
            "mode": "live",
            "use_gemini": True,
        },
    )
    events = [json.loads(line) for line in response.iter_lines()]
    expected_requests = 3 if transient_503 else 2
    assert len(requests) == expected_requests
    if transient_503:
        assert requests[1] == requests[2]
    assert delays == ([1.0] if transient_503 else [])
    assert events[-2]["status"] == "summarizing"
    result = events[-1]
    assert result["saved"] is True
    report = result["report"]
    assert report["status"] == ("complete" if valid_citation else "partial")
    assert report["planner"] == "gemini"
    [step] = report["results"]
    assert (
        step["focus"]
        == "What smartphones, personal computers and tablets does Apple sell?"
    )
    synthesis = report["synthesis"]
    assert synthesis["request_attempts"] == (2 if transient_503 else 1)
    assert synthesis["usage"]["total_tokens"] == 115
    assert synthesis["outcome"] == (
        "written" if valid_citation else "invalid_citations"
    )
    if valid_citation:
        [claim] = synthesis["claims"]
        assert claim["quote"] == quote
        assert claim["url"] == next(
            passage["url"]
            for passage in step["result"]["passages"]
            if passage["id"] == claim["evidence_id"]
        )
        assert "## Gemini summary" in result["markdown"]
    else:
        assert synthesis["claims"] == []
        assert quote in result["markdown"]
    [saved] = client.get("/api/reports").json()
    assert client.get(f"/api/reports/{saved['report_id']}").json()["report"] == report
    assert len(requests) == expected_requests


def test_offline_demo_has_no_live_research_even_with_configured_keys(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("MALAMO_SEC_USER_AGENT", "MALAMO contact@example.com")
    app = web.create_app(FIXTURES, tmp_path / "demo.sqlite", offline_only=True)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        config = client.get("/api/config").json()
        assert config["offline_only"]
        assert not config["live_configured"] and not config["gemini_configured"]
        response = client.post(
            "/api/research",
            json={
                "workflow": "investigate",
                "company": "Apple",
                "question": "What does Apple sell?",
                "mode": "live",
                "use_gemini": True,
            },
        )
        assert response.status_code == 422


def test_write_endpoints_accept_only_json_and_validate_report_kind(client):
    response = client.post(
        "/api/research", content="{}", headers={"Content-Type": "text/plain"}
    )
    assert response.status_code == 415
    response = client.post(
        "/api/reports", json={"kind": "ask", "report": {"ticker": "MSFT"}}
    )
    assert response.status_code == 422
    assert client.get("/api/reports").json() == []
