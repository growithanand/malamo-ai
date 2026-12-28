import json
import re
from contextlib import nullcontext

import pytest
from agent_mocks import SEC_FIXTURES, CountingSource, Policy

pytest.importorskip("a2a")
pytest.importorskip("google.genai")
pytest.importorskip("langgraph")

from test_comparison_agent import research_policy, row_of
from visitor import VisitorClient

from malamo import web
from malamo.gemini import request_json
from malamo.usage import UsageLedger
from malamo.web_comparison import short_name

QUESTION = "Which one turned more of its net income into cash in 2025?"
COMPANIES = [{"ticker": "MSFT", "cik": 789019}, {"ticker": "AAPL", "cik": 320193}]


def gemini(payload, turn):
    """Split the question, research each company, then write one statement."""
    if "requirements" in payload:
        return research_policy(payload, turn)
    if "rows" not in payload:
        return {
            "tasks": [
                {
                    "company": name,
                    "question": f"What were {name}'s net income and operating cash "
                    "flow in fiscal 2025?",
                }
                for name in payload["companies"]
            ]
        }
    row = row_of(payload, "operating cash flow as a share of net income")
    return {
        "statements": [
            {
                "text": "Microsoft turned more of its net income into operating cash.",
                "rows": [{"row_id": row["id"], "higher": row["higher"]}],
            }
        ]
    }


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("MALAMO_SEC_USER_AGENT", "MALAMO tests")
    monkeypatch.setenv("MALAMO_RETRIEVAL", "keyword")
    source = CountingSource(SEC_FIXTURES)
    monkeypatch.setattr(web, "open_source", lambda mode, path: nullcontext(source))
    return tmp_path / "history.sqlite"


def mock_gemini(monkeypatch, policy):
    transport = policy.transport()
    for module in ("agent", "comparison_agent"):
        monkeypatch.setattr(
            f"malamo.{module}.request_json",
            lambda *a, **k: request_json(*a, **{**k, "transport": transport}),
        )


def visit(database, **options):
    return VisitorClient(
        web.create_app(SEC_FIXTURES, database, **options), base_url="http://127.0.0.1"
    )


def compare(client, question=QUESTION, companies=COMPANIES):
    response = client.post(
        "/api/compare", json={"question": question, "companies": companies}
    )
    return response, [json.loads(line) for line in response.iter_lines()]


def test_a_visitor_compares_two_selected_companies(database, monkeypatch):
    policy = Policy(gemini)
    mock_gemini(monkeypatch, policy)
    with visit(database) as client:
        response, events = compare(client)
    assert response.status_code == 200
    assert {e["company"] for e in events[:-1]} == {"", "MSFT", "AAPL"}
    result = events[-1]["comparison"]
    assert result["status"] == "complete"
    assert [c["ticker"] for c in result["companies"]] == ["MSFT", "AAPL"]
    [statement] = result["statements"]
    [row] = [r for r in result["rows"] if r["id"] == statement["rows"][0]["row_id"]]
    assert [f["value"] for f in row["figures"]] == ["133.71%", "99.53%"]
    assert "133.71%" in result["markdown"]
    assert "results" not in result
    # Every paid request is counted, and no run or folder is left behind.
    assert UsageLedger(database).requests_today() == len(policy.turns)
    assert not list(database.parent.glob("comparison-*"))


def test_the_daily_gemini_limit_stops_a_comparison(database, monkeypatch):
    policy = Policy(gemini)
    mock_gemini(monkeypatch, policy)
    with visit(database, daily_gemini_requests=0) as client:
        _, events = compare(client)
    assert events[-1]["type"] == "error"
    assert not policy.turns


def test_live_comparisons_have_their_own_daily_limit(database, monkeypatch):
    mock_gemini(monkeypatch, Policy(gemini))
    limits = web.AbuseLimits(comparisons_per_day_total=1)
    with visit(database, abuse=limits) as client:
        assert compare(client)[1][-1]["type"] == "result"
        response, _ = compare(client)
    assert response.status_code == 429
    assert "example comparisons" in response.json()["message"]


def test_a_plan_for_another_company_is_refused(database, monkeypatch):
    def wrong_plan(payload, turn):
        return {
            "tasks": [
                {"company": "Microsoft", "question": "What was Microsoft's income?"},
                {"company": "Tesla", "question": "What was Tesla's income?"},
            ]
        }

    policy = Policy(wrong_plan)
    mock_gemini(monkeypatch, policy)
    with visit(database) as client:
        _, events = compare(client)
    assert events[-1]["type"] == "error"
    assert len(policy.turns) == 1


@pytest.mark.parametrize(
    "question, companies",
    [
        ("Short", COMPANIES),
        (QUESTION, COMPANIES[:1]),
        (QUESTION, [COMPANIES[0], COMPANIES[0]]),
    ],
)
def test_an_unusable_request_is_refused(database, question, companies):
    with visit(database) as client:
        assert compare(client, question, companies)[0].status_code == 422


def test_the_saved_examples_cite_evidence_they_contain():
    examples = json.loads((web.STATIC_DIR / "comparisons.json").read_text("utf-8"))
    assert len(examples) == 4
    for example in examples:
        rows = {row["id"]: row for row in example["rows"]}
        quotes = {quote["id"]: quote for quote in example["quotes"]}
        for statement in example["statements"]:
            assert statement["rows"] or statement["quote_ids"]
            assert {claim["row_id"] for claim in statement["rows"]} <= rows.keys()
            assert set(statement["quote_ids"]) <= quotes.keys()
        urls = [quote["url"] for quote in quotes.values()]
        for row in rows.values():
            urls += [url for figure in row["figures"] for url in figure["source_urls"]]
        assert all(re.match(r"https://(?:www|data)\.sec\.gov/", url) for url in urls)


@pytest.mark.parametrize(
    "name, expected",
    [
        ("DEERE & CO", "Deere"),
        ("WASTE MANAGEMENT INC", "Waste Management"),
        ("Apple Inc.", "Apple"),
        ("AT&T INC.", "AT&T"),
        ("3M CO", "3M"),
        ("BANK OF AMERICA CORP /DE/", "Bank of America"),
    ],
)
def test_company_names_are_shortened_for_a_question(name, expected):
    assert short_name(name) == expected
