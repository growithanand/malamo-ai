import json
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from malamo import explore
from malamo.evidence import ModelUsage
from malamo.gemini import GeminiReply, GeminiRequestError

TestClient = pytest.importorskip("starlette.testclient").TestClient
VisitorClient = pytest.importorskip("visitor").VisitorClient
web = pytest.importorskip("malamo.web")
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sec"
UPS_REPORT = (
    Path(__file__).resolve().parents[1] / "examples" / "ups-operating-cash-flow.json"
)


@pytest.fixture
def make_client(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("MALAMO_SEC_USER_AGENT", raising=False)

    def create():
        app = web.create_app(FIXTURES, tmp_path / "history.sqlite")
        return VisitorClient(app, base_url="http://127.0.0.1")

    return create


@pytest.fixture
def client(make_client):
    with make_client() as client:
        yield client


def test_config_shows_the_local_snapshot(client):
    assert client.get("/api/config").json() == {
        "snapshot_date": "2025-11-01",
        "snapshot_tickers": ["AAPL", "CAT", "COST", "MSFT"],
        "gemini_configured": False,
        "live_configured": False,
        "comparison_configured": web._comparison_installed(),
        "session": {"idle_minutes": 30, "max_hours": 8.0},
    }


@pytest.fixture
def ups_context(client):
    return save_ups_report(client)


def save_ups_report(client):
    response = client.post(
        "/api/reports",
        json={
            "kind": "investigate",
            "report": json.loads(UPS_REPORT.read_text(encoding="utf-8")),
        },
    )
    assert response.status_code == 200
    return {"kind": "report", "report_id": response.json()["report_id"]}


def test_missing_gemini_refuses_live_explore_without_a_scripted_reply(
    client, monkeypatch
):
    def unexpected_call(*args, **kwargs):
        pytest.fail("A failed live turn must not use a scripted answer.")

    monkeypatch.setattr(web, "answer_assistant", unexpected_call)
    monkeypatch.setattr(explore, "request_json", unexpected_call)
    response = client.post("/api/assistant", json={"question": "What is revenue?"})
    assert response.status_code == 503
    assert "Gemini is unavailable" in response.json()["message"]


def test_explore_default_answers_beyond_the_learning_library(client, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(web, "_gemini_configured", lambda: True)

    def explain(_key, model, **options):
        assert options["payload"]["evidence"] == []
        assert (
            "eligible" in options["payload"]["workspace"]["research"]["scope"].lower()
        )
        return gemini_reply(
            model,
            options,
            action="answer",
            general_explanation=(
                "Delta hedging adjusts exposure to small changes in the price of an underlying asset."
            ),
        )

    monkeypatch.setattr(explore, "request_json", explain)
    answer = client.post(
        "/api/assistant",
        json={"question": "Can you explain delta hedging?"},
    ).json()
    assert answer["outcome"] == "explained"
    assert "Delta hedging" in answer["general_explanation"]
    assert answer["response_mode"] == "gemini"
    assert answer["claims"] == answer["evidence"] == []
    assert answer["model_requests"] == 1


def gemini_reply(model, options, **response):
    return GeminiReply(
        text=json.dumps(response),
        usage=ModelUsage(
            model=model,
            prompt_version=options["prompt_version"],
            max_output_tokens=options["max_output_tokens"],
            thinking_level="low",
        ),
    )


def test_gemini_lists_companies_and_uses_history_to_clarify_performance(
    client, monkeypatch
):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(web, "_gemini_configured", lambda: True)
    calls = []

    def decide(_key, model, **options):
        body = options["payload"]
        calls.append(body)
        if len(calls) == 1:
            return gemini_reply(model, options, action="list_companies")
        assert body["recent_turns"][0]["question"] == "Which companies can I explore?"
        return gemini_reply(
            model,
            options,
            action="clarify",
            message="Which sales, profit or stock-return measure, period, and set of companies should we use? We can start with one company's annual sales growth.",
        )

    monkeypatch.setattr(explore, "request_json", decide)
    listed = client.post(
        "/api/assistant", json={"question": "Which companies can I explore?"}
    ).json()
    assert listed["response_mode"] == "gemini"
    assert listed["model_requests"] == 1
    assert {company["ticker"] for company in listed["companies"]} == {
        "AAPL",
        "CAT",
        "COST",
        "MSFT",
    }
    answer = client.post(
        "/api/assistant",
        json={
            "question": "Find me the companies that are performing the best",
            "history": [
                {
                    "question": "Which companies can I explore?",
                    "answer": listed["message"],
                }
            ],
        },
    ).json()
    assert answer["response_mode"] == "gemini"
    assert answer["outcome"] == "company_discovery"
    assert answer["model_requests"] == 1
    assert "period" in answer["message"] and "annual sales growth" in answer["message"]
    assert answer["companies"] == []


@pytest.mark.parametrize("needs_question", [False, True])
def test_explore_browses_new_issuers_and_prepares_research(
    client, monkeypatch, needs_question
):
    root = Path(__file__).resolve().parents[1]
    sources = [
        web.FixtureSecSource(path)
        for path in [
            FIXTURES,
            root / "evals/fixtures/investor-filings",
            root / "evals/fixtures/full-filings",
        ]
    ]
    original_index = sources[0].get(web.TICKERS_URL)
    entries = [
        entry
        for source in sources
        for entry in source.get(web.TICKERS_URL).data.values()
    ]

    class FrozenSEC:
        def get(self, url):
            if url == web.TICKERS_URL:
                return replace(
                    original_index,
                    # A different directory has a different content hash.
                    source=original_index.source.model_copy(
                        update={"sha256": "f" * 64}
                    ),
                    data={str(i): entry for i, entry in enumerate(entries)},
                )
            return next(
                source for source in sources if url in source.manifest.documents
            ).get(url)

    @contextmanager
    def open_index(mode, fixture_dir):
        yield FrozenSEC() if mode == "live" else sources[0]

    monkeypatch.setattr(web, "open_source", open_index)
    monkeypatch.setattr(web, "_live_sec_configured", lambda: True)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(web, "_gemini_configured", lambda: True)
    questions = [
        "What companies can I explore?",
        "Can you give me a broader list?",
        "Show me another set of companies.",
        "Select the first company in that list and prepare an investigation.",
    ]
    calls = []

    def decide(_key, model, **options):
        body = options["payload"]
        calls.append(body)
        turn = len(calls) - 1
        if turn == 4:
            assert needs_question
            assert body["verified_company"] == shown[0]
            return gemini_reply(
                model,
                options,
                question="How did operating cash flow change across the last two fiscal years?",
            )
        assert body["question"] == questions[turn]
        assert [item["question"] for item in body["recent_turns"]] == questions[:turn]
        if turn == 3:
            assert (
                body["company_browse"]["recent_tickers"]
                == [company["ticker"] for company in shown][:6]
            )
            return gemini_reply(
                model,
                options,
                action="select_company" if needs_question else "prepare_research",
                recent_company_number=1,
                question=""
                if needs_question
                else "How did operating cash flow change across the last two fiscal years?",
            )
        return gemini_reply(model, options, action="list_companies")

    monkeypatch.setattr(explore, "request_json", decide)
    history = []
    browse = None
    seen = set()
    shown = []
    for question in questions[:3]:
        turn = client.post(
            "/api/assistant",
            json={
                "question": question,
                "history": history,
                "browse": browse,
            },
        )
        assert turn.status_code == 200
        last = turn.json()
        assert last["context"] == {"kind": "unscoped"}
        assert last["outcome"] == "company_list"
        assert last["model_requests"] == 1
        batch = {company["cik"] for company in last["companies"]}
        assert len(batch) <= web.BROWSE_PAGE
        assert not batch & seen
        assert batch <= {entry["cik_str"] for entry in entries}
        seen |= batch
        shown = last["companies"] or shown
        browse = last["browse"]
        history.append({"question": question, "answer": last["message"]})
    # The 13 directory companies fill two pages; only then is the end reported.
    assert seen == {entry["cik_str"] for entry in entries}
    assert last["companies"] == [] and not last["has_more_companies"]
    assert "no more companies" in last["message"]
    proposal = client.post(
        "/api/assistant",
        json={
            "question": questions[-1],
            "history": history,
            "browse": browse,
        },
    ).json()
    assert proposal["proposal"]["issuer"] == shown[0]
    assert proposal["proposal"]["mode"] == "live"
    assert proposal["model_requests"] == (2 if needs_question else 1)
    assert len(calls) == (5 if needs_question else 4)
    assert client.get("/api/reports").json() == []


@pytest.mark.parametrize(
    ("query", "ticker"), [("apple", "AAPL"), ("msft", "MSFT"), ("unlisted", None)]
)
def test_explicit_company_search_works_without_gemini(client, query, ticker):
    answer = client.post(
        "/api/assistant",
        json={
            "question": query,
            "action": "company_search",
        },
    ).json()
    assert [issuer["ticker"] for issuer in answer["companies"]] == (
        [ticker] if ticker else []
    )
    assert answer["model_requests"] == 0
    assert answer["has_more_companies"] is False


def test_ai_handoff_validates_proposal_without_running_research(client, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("MALAMO_SEC_USER_AGENT", "Test contact")
    monkeypatch.setattr(web, "_gemini_configured", lambda: True)
    monkeypatch.setattr(
        web, "open_source", lambda _mode, path: nullcontext(web.FixtureSecSource(path))
    )

    def unexpected_call(*args, **kwargs):
        pytest.fail("A proposal must wait for the user to confirm research.")

    monkeypatch.setattr(web, "_run_research", unexpected_call)
    monkeypatch.setattr(
        explore,
        "request_json",
        lambda _key, model, **options: gemini_reply(
            model,
            options,
            action="prepare_research",
            company="Microsoft",
            question="How did operating cash flow change across the last two fiscal years?",
        ),
    )
    proposed = client.post(
        "/api/assistant",
        json={"question": "Help me research Microsoft's cash generation"},
    ).json()
    assert proposed["response_mode"] == "gemini"
    assert proposed["model_requests"] == 1
    # Explore hands off only to the adaptive investigation.
    assert proposed["proposal"]["workflow"] == "investigate"
    assert proposed["proposal"]["optional"] is False
    assert proposed["proposal"]["issuer"]["ticker"] == "MSFT"
    assert proposed["proposal"]["mode"] == "live"
    assert proposed["proposal"]["as_of"] == "2025-11-01"
    assert client.get("/api/reports").json() == []


def test_workspace_budget_blocks_transport_after_the_configured_cap(
    tmp_path, monkeypatch
):
    pytest.importorskip("google.genai")
    from malamo.gemini import request_json

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    wire_calls = []

    def response(request):
        wire_calls.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "id": "test-explore",
                "object": "interaction",
                "status": "completed",
                "model": "gemini-3.8-flash",
                "steps": [
                    {
                        "type": "model_output",
                        "content": [
                            {
                                "type": "text",
                                "text": '{"action":"answer","general_explanation":"Profit and cash can move differently."}',
                            }
                        ],
                    }
                ],
            },
        )

    monkeypatch.setattr(
        explore,
        "request_json",
        lambda *args, **kwargs: request_json(
            *args,
            **kwargs,
            transport=httpx.MockTransport(response),
        ),
    )
    app = web.create_app(
        FIXTURES, tmp_path / "capped.sqlite", max_gemini_requests=1, operator_token="op"
    )
    with VisitorClient(app, base_url="http://127.0.0.1") as session:
        rejected = session.post(
            "/api/assistant",
            json={"question": "What is profit?"},
            headers={"Origin": "https://example.com"},
        )
        assert rejected.status_code == 403
        first = session.post(
            "/api/assistant", json={"question": "What is profit?"}
        ).json()
        second = session.post(
            "/api/assistant", json={"question": "What is revenue?"}
        ).json()
        usage = session.get("/api/usage", headers={"Authorization": "Bearer op"}).json()
    assert first["response_mode"] == "gemini"
    assert second["response_mode"] == "error"
    assert second["failure_kind"] == "provider"
    assert second["model_requests"] == 0
    assert "budget is exhausted" in second["message"]
    assert second["claims"] == second["evidence"] == []
    assert usage["attempted"] == usage["limit"] == len(wire_calls) == 1


def test_the_daily_gemini_cap_holds_across_restarts(tmp_path, monkeypatch):
    pytest.importorskip("google.genai")
    from malamo.gemini import request_json

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    wire_calls = []

    def response(request):
        wire_calls.append(request.url.path)
        reply = '{"action":"answer","general_explanation":"An explanation."}'
        return httpx.Response(
            200,
            json={
                "id": "daily",
                "object": "interaction",
                "status": "completed",
                "model": "gemini-3.8-flash",
                "steps": [
                    {
                        "type": "model_output",
                        "content": [{"type": "text", "text": reply}],
                    }
                ],
            },
        )

    monkeypatch.setattr(
        explore,
        "request_json",
        lambda *args, **kwargs: request_json(
            *args, **kwargs, transport=httpx.MockTransport(response)
        ),
    )
    database = tmp_path / "history.sqlite"
    answers = []
    for _ in range(2):  # a restart does not reset the day's count
        app = web.create_app(FIXTURES, database, daily_gemini_requests=2)
        with VisitorClient(app, base_url="http://127.0.0.1") as session:
            for question in ("What is profit?", "What is revenue?"):
                answers.append(
                    session.post("/api/assistant", json={"question": question}).json()
                )
    assert [a["response_mode"] for a in answers] == ["gemini"] * 2 + ["error"] * 2
    assert "today's Gemini request limit" in answers[-1]["message"]
    assert len(wire_calls) == 2


@pytest.mark.parametrize(
    "behavior",
    ["supported", "wrong_kind", "invented_number", "timeout", "invalid_json"],
)
def test_explore_uses_configured_flash_and_reports_provider_or_verification_errors(
    client, monkeypatch, behavior
):
    calls = []

    def synthesize(_key, model, **options):
        calls.append((model, options))
        if behavior == "timeout":
            raise GeminiRequestError("Gemini request timed out.")
        note = options["payload"]["evidence"][0]
        claim = {
            "text": "Cash and profit can differ."
            if behavior != "invented_number"
            else "Cash can be $300 lower.",
            "evidence_id": note["id"],
            "quote": "Timing differences and non-cash expenses can make the two move in different directions.",
        }
        return GeminiReply(
            text="{"
            if behavior == "invalid_json"
            else json.dumps(
                {
                    "action": "answer",
                    "claims": [{**claim, "evidence_id": "unprovided"}]
                    if behavior == "wrong_kind"
                    else [claim],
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
    monkeypatch.setenv("GEMINI_EXPLORE_MODEL", "test-flash")
    monkeypatch.setattr(web, "_gemini_configured", lambda: True)
    monkeypatch.setattr(explore, "request_json", synthesize)
    answer = client.post(
        "/api/assistant",
        json={"question": "Is profit the same as cash?", "use_gemini": True},
    ).json()
    assert answer["model_requests"] == 1
    assert len(calls) == 1
    model, options = calls[0]
    assert model == "test-flash"
    assert options["max_output_tokens"] == 1600
    assert not options.get("retry_on_503")
    assert len(options["payload"]["evidence"]) <= 3
    assert "$100" not in json.dumps(options["payload"]["evidence"])
    if behavior == "supported":
        assert "$100" in answer["hypothetical_example"]
        assert answer["outcome"] == "explained"
        assert answer["claims"][0]["text"] == "Cash and profit can differ."
        assert answer["usage"]["model"] == "test-flash"
    else:
        assert answer["outcome"] == answer["response_mode"] == "error"
        assert answer["failure_kind"] == (
            "provider" if behavior == "timeout" else "verification"
        )
        assert answer["claims"] == answer["evidence"] == []
        assert answer["hypothetical_example"] is None


def test_gemini_can_read_saved_management_evidence_from_a_short_follow_up(
    client, ups_context, monkeypatch
):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(web, "_gemini_configured", lambda: True)
    calls = []

    def explain(_key, model, **options):
        body = options["payload"]
        calls.append(body)
        if not body.get("tool_result"):
            return gemini_reply(model, options, action="read_report")
        passage = next(item for item in body["evidence"] if item["id"] == "filing:P331")
        assert "401(k)" in passage["text"]
        return gemini_reply(
            model,
            options,
            action="answer",
            claims=[
                {
                    "text": passage["text"][:150],
                    "quote": passage["text"][:150],
                    "evidence_id": passage["id"],
                }
            ],
        )

    monkeypatch.setattr(explore, "request_json", explain)
    answer = client.post(
        "/api/assistant",
        json={
            "context": ups_context,
            "question": "Using this saved report, what did management say drove the change?",
        },
    ).json()
    assert answer["response_mode"] == "gemini"
    assert answer["model_requests"] == len(calls) == 2
    assert answer["claims"][0]["evidence_id"] == "filing:P331"
    assert answer["evidence"][0]["sources"][0]["url"].startswith("https://www.sec.gov/")


@pytest.mark.parametrize("names_company", [False, True])
def test_explore_models_mixed_questions_with_separate_evidence_kinds(
    client, ups_context, monkeypatch, names_company
):
    calls = []

    def explain(_key, model, **options):
        calls.append(options)
        if len(calls) == 1:
            assert all(
                item["kind"] == "education" for item in options["payload"]["evidence"]
            )
            return gemini_reply(model, options, action="read_report")
        education = next(
            item
            for item in options["payload"]["evidence"]
            if item["kind"] == "education"
        )
        figure = next(
            item for item in options["payload"]["evidence"] if item["kind"] == "figure"
        )
        return GeminiReply(
            text=json.dumps(
                {
                    "action": "answer",
                    "general_explanation": "UPS generated cash from its main business."
                    if names_company
                    else None,
                    "claims": [
                        {
                            "text": "It tracks cash from the main business.",
                            "evidence_id": education["id"],
                            "quote": "Operating cash flow measures cash generated or used by a company’s main business during a period.",
                        },
                        {
                            "text": "Operating cash flow was $10,122,000,000.",
                            "evidence_id": figure["id"],
                            "quote": figure["text"],
                        },
                    ],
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
    monkeypatch.setattr(explore, "request_json", explain)
    answer = client.post(
        "/api/assistant",
        json={
            "context": ups_context,
            "question": "What does operating cash flow mean, and what was operating cash flow in 2024?",
            "use_gemini": True,
        },
    ).json()
    assert answer["model_requests"] == len(calls) == 2
    # General knowledge may name the company; it is kept apart from cited claims.
    assert answer["outcome"] == "explained"
    assert (answer["general_explanation"] is not None) == names_company
    assert {item["kind"] for item in answer["evidence"]} == {"education", "figure"}
    assert {claim["evidence_id"].split(":")[0] for claim in answer["claims"]} == {
        "education",
        "figure",
    }


@pytest.mark.parametrize(
    "switch", ["Switch to Apple", "What about Apple’s operating cash flow in 2024?"]
)
def test_explore_company_switch_does_not_reuse_prior_company_evidence(
    client, ups_context, monkeypatch, switch
):
    def unexpected_call(*args, **kwargs):
        pytest.fail("Selecting a company must not start research.")

    def select(_key, model, **options):
        assert not any(
            item["kind"] in {"figure", "filing"}
            for item in options["payload"]["evidence"]
        )
        return gemini_reply(model, options, action="select_company", company="Apple")

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(web, "_gemini_configured", lambda: True)
    monkeypatch.setattr(explore, "request_json", select)
    monkeypatch.setattr(web, "_run_research", unexpected_call)
    answer = client.post(
        "/api/assistant",
        json={
            "context": ups_context,
            "question": switch,
            "prior_questions": ["What was UPS’s operating cash flow in 2024?"],
            "prior_topics": ["operating-cash-flow"],
            "use_gemini": True,
        },
    ).json()
    assert answer["outcome"] == "company_selected"
    assert answer["context"]["issuer"]["ticker"] == "AAPL"
    assert answer["context"]["as_of"] == "2025-11-01"
    assert answer["claims"] == answer["evidence"] == []
    assert answer["model_requests"] == 1
    assert answer["proposal"] is None
    assert len(client.get("/api/reports").json()) == 1


def test_assistant_reuses_stored_figures_and_filing_evidence(
    client, ups_context, monkeypatch
):

    def unexpected_call(*args, **kwargs):
        pytest.fail("Opening saved evidence must not start a search or provider call.")

    monkeypatch.setattr(explore, "request_json", unexpected_call)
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
    assert overview["response_mode"] == "local"
    assert overview["claims"][0]["evidence_id"] == "filing:P331"
    assert overview["model_requests"] == 0
    assert overview["evidence"][0]["kind"] == "figure"
    assert "-$116,000,000" in overview["evidence"][0]["text"]
    assert all(
        source["url"].startswith("https://www.sec.gov/")
        for item in overview["evidence"]
        for source in item["sources"]
    )
    assert client.get(report_url).json() == original
    assert len(client.get("/api/reports").json()) == 1


def test_assistant_validates_report_context_and_history(client):
    client = client
    ups_context = save_ups_report(client)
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
                "question": "Summarize the findings",
                "action": "overview",
            },
        ).status_code
        == 404
    )


@pytest.mark.parametrize(
    "model_result",
    ["supported", "invented_number", "bad_quote", "unknown_id", "timeout"],
)
def test_report_assistant_checks_claims_and_uses_at_most_two_requests(
    client, ups_context, monkeypatch, model_result
):
    calls = []

    def explain(_key, model, **options):
        calls.append(options)
        if model_result == "timeout":
            raise GeminiRequestError("Gemini request timed out.")
        if len(calls) == 1:
            return gemini_reply(model, options, action="read_report")
        payload = options["payload"]
        figure = next(
            item for item in payload["evidence"] if item["id"].startswith("change:")
        )
        quote = "The change was -$116,000,000."
        claim = "Operating cash flow changed by -$116,000,000."
        return GeminiReply(
            text=json.dumps(
                {
                    "action": "answer",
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
    monkeypatch.setattr(explore, "request_json", explain)
    question = {
        "context": ups_context,
        "question": "How did operating cash flow change in 2024?",
    }
    assert (
        client.post(
            "/api/assistant", json={**question, "use_gemini": False}
        ).status_code
        == 422
    )
    result = client.post("/api/assistant", json={**question, "use_gemini": True}).json()
    assert (
        result["model_requests"]
        == len(calls)
        == (1 if model_result == "timeout" else 2)
    )
    assert not calls[0].get("retry_on_503", False)
    assert len(calls[0]["payload"]["evidence"]) <= 8
    assert "report_id" not in calls[0]["payload"]["context"]
    if model_result == "supported":
        assert result["outcome"] == "explained"
        assert len(result["claims"]) == 1
        assert len(result["evidence"]) == 1
    else:
        assert result["outcome"] == result["response_mode"] == "error"
        assert result["failure_kind"] == (
            "provider" if model_result == "timeout" else "verification"
        )
        assert result["claims"] == result["evidence"] == []


@pytest.mark.parametrize(
    ("workflow", "question"),
    [
        ("research", ""),
        ("ask", "What does Apple sell?"),
        ("compare", "How did component supply risks change?"),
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
            "action": "overview",
        },
    ).json()
    assert overview["context"]["issuer"]["ticker"] == "AAPL"
    assert overview["model_requests"] == 0
    expected_kind = "figure" if workflow == "research" else "filing"
    assert any(item["kind"] == expected_kind for item in overview["evidence"])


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


def test_live_research_defaults_to_gemini_and_keeps_explicit_fallback(
    client, monkeypatch
):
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
        "cik": 789019,
        "question": "How does Microsoft make money?",
        "mode": "live",
    }
    assert client.post("/api/research", json=request).status_code == 200
    assert calls == [True]
    assert (
        client.post("/api/research", json={**request, "use_gemini": False}).status_code
        == 200
    )
    assert calls == [True]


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
