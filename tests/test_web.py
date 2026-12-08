import json
from contextlib import nullcontext
from pathlib import Path

import httpx
import pytest

from malamo import assistant
from malamo.evidence import ModelUsage
from malamo.gemini import GeminiReply, GeminiRequestError
from malamo.review import ReportReview

TestClient = pytest.importorskip("starlette.testclient").TestClient
web = pytest.importorskip("malamo.web")
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sec"
UPS_REPORT = (
    Path(__file__).resolve().parents[1] / "examples" / "ups-operating-cash-flow.json"
)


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
        "review_configured": False,
        "review_request_limit": 2,
        "live_configured": False,
        "offline_only": False,
    }


@pytest.fixture
def ups_context(client):
    response = client.post(
        "/api/reports",
        json={
            "kind": "investigate",
            "report": json.loads(UPS_REPORT.read_text(encoding="utf-8")),
        },
    )
    assert response.status_code == 200
    return {"kind": "report", "report_id": response.json()["report_id"]}


def test_unscoped_assistant_guides_without_research_or_gemini(client, monkeypatch):
    def unexpected_call(*args, **kwargs):
        pytest.fail("The unscoped Assistant must not access external services.")

    monkeypatch.setattr(assistant, "request_json", unexpected_call)
    monkeypatch.setattr(web, "open_source", unexpected_call)
    response = client.post(
        "/api/assistant", json={"question": "What is revenue?", "use_gemini": True}
    )
    assert response.status_code == 200
    assert response.json() == {
        "context": {"kind": "unscoped"},
        "outcome": "needs_report",
        "message": "Open a saved report or try a research example to ask about its findings.",
        "evidence": [],
        "claims": [],
        "model_requests": 0,
    }


def test_assistant_reuses_stored_figures_and_filing_evidence(
    client, ups_context, monkeypatch
):
    def unexpected_call(*args, **kwargs):
        pytest.fail("Opening saved evidence must not start a search or provider call.")

    monkeypatch.setattr(assistant, "request_json", unexpected_call)
    monkeypatch.setattr(web, "open_source", unexpected_call)
    report_url = f"/api/reports/{ups_context['report_id']}"
    original = client.get(report_url).json()
    overview = client.post(
        "/api/assistant",
        json={
            "context": ups_context,
            "question": "Summarize the findings",
            "action": "overview",
            "use_gemini": True,
        },
    ).json()
    assert overview["context"]["issuer"]["ticker"] == "UPS"
    assert overview["context"]["as_of"] == "2025-11-01"
    assert overview["context"]["mode"] == "offline"
    assert overview["claims"][0]["evidence_id"] == "filing:P331"
    assert overview["model_requests"] == 0
    assert overview["evidence"][0]["kind"] == "figure"
    assert "-$116,000,000" in overview["evidence"][0]["text"]
    assert all(
        source["url"].startswith("https://www.sec.gov/")
        for item in overview["evidence"]
        for source in item["sources"]
    )
    follow_up = client.post(
        "/api/assistant",
        json={
            "context": ups_context,
            "question": "Why did it fall?",
            "prior_questions": ["What changed in operating cash flow in 2024?"],
        },
    ).json()
    assert follow_up["outcome"] == "saved_evidence"
    assert follow_up["evidence"][0]["id"].startswith("change:operating_cash_flow:")
    single_year = client.post(
        "/api/assistant",
        json={
            "context": ups_context,
            "question": "What was operating cash flow in 2024?",
        },
    ).json()
    assert [
        item["id"] for item in single_year["evidence"] if item["kind"] == "figure"
    ] == ["figure:operating_cash_flow:2024-12-31"]
    assert client.get(report_url).json() == original
    assert len(client.get("/api/reports").json()) == 1


def test_assistant_validates_report_context_and_history(client, ups_context):
    url = "/api/assistant"
    assert (
        client.post(
            url,
            json={
                "context": {**ups_context, "issuer": "AAPL"},
                "question": "What changed?",
            },
        ).status_code
        == 422
    )
    assert (
        client.post(url, json={"context": ups_context, "question": "   "}).status_code
        == 422
    )
    assert (
        client.post(
            url,
            json={
                "context": ups_context,
                "question": "What changed?",
                "prior_questions": ["A?"] * 4,
            },
        ).status_code
        == 422
    )
    assert (
        client.post(
            url,
            json={
                "context": {**ups_context, "report_id": "0" * 64},
                "question": "What changed?",
            },
        ).status_code
        == 404
    )


@pytest.mark.parametrize(
    "model_result",
    ["supported", "invented_number", "bad_quote", "unknown_id", "timeout"],
)
def test_report_assistant_checks_claims_and_uses_one_request(
    client, ups_context, monkeypatch, model_result
):
    calls = []

    def explain(_key, model, **options):
        calls.append(options)
        if model_result == "timeout":
            raise GeminiRequestError("Gemini request timed out.")
        payload = options["payload"]
        figure = next(
            item for item in payload["evidence"] if item["id"].startswith("change:")
        )
        quote = "The change was -$116,000,000."
        claim = "Operating cash flow changed by -$116,000,000."
        return GeminiReply(
            text=json.dumps(
                {
                    "claims": [
                        {
                            "text": claim
                            if model_result != "invented_number"
                            else "The change was $5.",
                            "quote": quote
                            if model_result != "bad_quote"
                            else "The change was five dollars.",
                            "evidence_id": figure["id"]
                            if model_result != "unknown_id"
                            else "unknown",
                        }
                    ],
                    "unanswered": [],
                }
            ),
            usage=ModelUsage(
                model=model,
                prompt_version=options["prompt_version"],
                max_output_tokens=options["max_output_tokens"],
                thinking_level="low",
            ),
        )

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(web, "_gemini_configured", lambda: True)
    monkeypatch.setattr(assistant, "request_json", explain)
    question = {
        "context": ups_context,
        "question": "How did operating cash flow change in 2024?",
    }
    assert client.post("/api/assistant", json=question).json()["model_requests"] == 0
    result = client.post("/api/assistant", json={**question, "use_gemini": True}).json()
    assert result["model_requests"] == 1
    assert len(calls) == 1
    assert not calls[0].get("retry_on_503", False)
    assert len(calls[0]["payload"]["evidence"]) <= 8
    assert "report_id" not in calls[0]["payload"]["context"]
    if model_result == "supported":
        assert result["outcome"] == "explained"
        assert len(result["claims"]) == 1
        assert len(result["evidence"]) == 1
    else:
        assert result["outcome"] == "saved_evidence"
        assert result["claims"] == []
        assert "-$116,000,000" in result["evidence"][0]["text"]


def test_offline_demo_assistant_keeps_external_calls_disabled(tmp_path, monkeypatch):
    def unexpected_call(*args, **kwargs):
        pytest.fail("The offline demo must never call Gemini.")

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(web, "_gemini_configured", lambda: True)
    monkeypatch.setattr(assistant, "request_json", unexpected_call)
    app = web.create_app(FIXTURES, tmp_path / "offline.sqlite", offline_only=True)
    with TestClient(app, base_url="http://127.0.0.1") as offline:
        save = offline.post(
            "/api/reports",
            json={
                "kind": "investigate",
                "report": json.loads(UPS_REPORT.read_text(encoding="utf-8")),
            },
        ).json()
        context = {"kind": "report", "report_id": save["report_id"]}
        response = offline.post(
            "/api/assistant",
            json={
                "context": context,
                "question": "What was operating cash flow?",
                "use_gemini": True,
            },
        ).json()
        assert response["outcome"] == "saved_evidence"
        assert response["model_requests"] == 0
        missing = offline.post(
            "/api/assistant",
            json={
                "context": context,
                "question": "What is UPS's current stock price?",
                "use_gemini": True,
            },
        ).json()
        assert missing["outcome"] == "no_evidence"
        assert missing["evidence"] == []
        assert "market data" in missing["message"]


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
        persisted = client.post("/api/reports", json=save_payload).json()
        assert persisted["status"] == "saved"
    (saved,) = client.get("/api/reports").json()
    assert saved["kind"] == workflow
    assert saved["company"] == "AAPL"
    assert persisted["report_id"] == saved["report_id"]
    if workflow == "investigate":
        assert result["report_id"] == saved["report_id"]
    assert client.get(f"/api/reports/{saved['report_id']}").json() == {
        "kind": workflow,
        "report": result["report"],
        "markdown": result["markdown"],
        "report_id": saved["report_id"],
    }
    overview = client.post(
        "/api/assistant",
        json={
            "context": {"kind": "report", "report_id": saved["report_id"]},
            "question": "Summarize the report.",
        },
    ).json()
    assert overview["context"]["issuer"]["ticker"] == "AAPL"
    assert overview["model_requests"] == 0
    expected_kind = "figure" if workflow == "research" else "filing"
    assert any(item["kind"] == expected_kind for item in overview["evidence"])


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
    assert result.get("review_eligible", False) is valid_citation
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


def test_saved_gemini_review_requires_opt_in_and_preserves_original(
    client, monkeypatch
):
    draft_path = (
        FIXTURES.parents[2]
        / "evals/fixtures/adk-review-holdout-retry/oracle-cloud-infrastructure-offerings.json"
    )
    draft = web.Investigation.model_validate_json(draft_path.read_bytes())
    payload = {"kind": "investigate", "report": draft.model_dump(mode="json")}
    saved = client.post("/api/reports", json=payload).json()
    url = f"/api/reports/{saved['report_id']}"
    calls = []

    def fake_review(report, **settings):
        assert report == draft
        calls.append(settings)
        return ReportReview(
            company=draft.company_query,
            question=draft.question,
            as_of=draft.as_of,
            original_status=draft.status,
            original_claims=draft.synthesis.claims,
            original_notes=draft.notes,
            evidence_ids=[claim.evidence_id for claim in draft.synthesis.claims],
            outcome="accepted" if len(calls) == 1 else "review_failed",
        )

    monkeypatch.setattr(web, "review_report", fake_review)
    original = client.get(url).json()
    assert original["review_eligible"]
    assert client.post(f"{url}/review", json={}).status_code == 503
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_REVIEW_MODEL", raising=False)
    monkeypatch.setattr(web, "find_spec", lambda _: object())
    assert client.get("/api/config").json()["review_configured"]
    assert client.get(f"{url}/review").status_code == 404
    assert client.post(f"{url}/review", data={"review": "yes"}).status_code == 415
    assert client.post(f"{url}/review", json={"model": "override"}).status_code == 422
    assert client.get(url).json() == original
    assert not calls

    response = client.post(f"{url}/review", json={})
    assert response.status_code == 200
    review = response.json()["review"]
    assert review["outcome"] == "accepted"
    assert client.get(url).json() == {**original, "review": review}
    assert calls == [
        {
            "api_key": "test-key",
            "review_model": "gemini-3.8-flash",
            "revision_model": web.DEFAULT_MODEL,
        }
    ]

    monkeypatch.setenv("GEMINI_REVIEW_MODEL", "review-override")
    monkeypatch.setenv("GEMINI_MODEL", "revision-override")
    latest = client.post(f"{url}/review", json={}).json()["review"]
    assert latest["outcome"] == "review_failed"
    assert calls[-1]["review_model"] == "review-override"
    assert calls[-1]["revision_model"] == "revision-override"
    assert client.get(url).json() == {**original, "review": latest}


def test_review_rejects_missing_reports_and_local_answers(client, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(web, "find_spec", lambda _: object())
    monkeypatch.setattr(
        web, "review_report", lambda *_, **__: pytest.fail("Called Gemini")
    )
    assert client.post(f"/api/reports/{'a' * 64}/review", json={}).status_code == 404
    response = client.post(
        "/api/research",
        json={
            "workflow": "investigate",
            "company": "AAPL",
            "question": "What does Apple sell?",
        },
    )
    report_id = json.loads(list(response.iter_lines())[-1])["report_id"]
    response = client.post(f"/api/reports/{report_id}/review", json={})
    assert response.status_code == 422
    assert "Gemini summary" in response.json()["message"]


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
        assert not config["review_configured"]
        assert (
            client.post(f"/api/reports/{'a' * 64}/review", json={}).status_code == 422
        )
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
