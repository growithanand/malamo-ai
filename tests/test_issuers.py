"""SEC issuer search and selection checks for the research form."""

import json
from contextlib import contextmanager
from pathlib import Path

import pytest

from malamo.sec import TICKERS_URL, FixtureSecSource, SecUnavailable, rank_issuers

TestClient = pytest.importorskip("starlette.testclient").TestClient
VisitorClient = pytest.importorskip("visitor").VisitorClient
web = pytest.importorskip("malamo.web")
ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "sec"
DIRECTORY = ROOT / "evals" / "fixtures" / "independent-retrieval-filings"


@pytest.fixture(scope="module")
def directory():
    return FixtureSecSource(DIRECTORY).get(TICKERS_URL)


@pytest.mark.parametrize(
    ("query", "ticker"),
    [
        ("AAPL", "AAPL"),
        ("apple", "AAPL"),
        ("brk.b", "BRK-B"),
        ("home dep", "HD"),
        ("microsft", "MSFT"),
        ("starbuks", "SBUX"),
        ("cocacola", "KO"),
        ("jp morgan", "JPM"),
    ],
)
def test_ranking_puts_the_intended_issuer_first(directory, query, ticker):
    assert rank_issuers(directory, query)[0].ticker == ticker


def test_ranking_returns_unique_issuers_and_nothing_for_nonsense(directory):
    results = rank_issuers(directory, "coca cola")
    assert len({issuer.cik for issuer in results}) == len(results) <= 8
    assert rank_issuers(directory, "xyzzyq") == []
    assert rank_issuers(directory, "  ") == []


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("MALAMO_SEC_USER_AGENT", raising=False)
    app = web.create_app(FIXTURES, tmp_path / "history.sqlite")
    with VisitorClient(app, base_url="http://127.0.0.1") as session:
        yield session


def test_search_returns_canonical_issuers_or_an_empty_list(client):
    found = client.get("/api/issuers", params={"q": "aple", "mode": "offline"})
    assert found.status_code == 200
    assert found.json()["issuers"][0] == {
        "ticker": "AAPL",
        "cik": 320193,
        "name": "Apple Inc.",
    }
    missing = client.get("/api/issuers", params={"q": "zzzz", "mode": "offline"})
    assert missing.status_code == 200 and missing.json()["issuers"] == []


def test_search_separates_an_unavailable_directory_from_no_match(client, monkeypatch):
    assert client.get("/api/issuers", params={"q": "apple"}).status_code == 503

    @contextmanager
    def unreachable(_mode, _path):
        raise SecUnavailable("SEC returned HTTP 503.")
        yield

    monkeypatch.setattr(web, "open_source", unreachable)
    response = client.get("/api/issuers", params={"q": "apple", "mode": "offline"})
    assert response.status_code == 503
    assert "directory is unavailable" in response.json()["message"]


def test_selection_check_confirms_eligibility_or_explains_the_problem(
    client, monkeypatch
):
    params = {"ticker": "AAPL", "mode": "offline"}
    eligible = client.get("/api/issuers/320193", params=params)
    assert eligible.status_code == 200
    assert eligible.json()["issuer"]["cik"] == 320193
    assert eligible.json()["latest_filing"]["form"] == "10-K"

    mismatch = client.get("/api/issuers/789019", params=params)
    assert mismatch.status_code == 422
    assert "do not match" in mismatch.json()["message"]

    def unavailable(*_args, **_kwargs):
        raise SecUnavailable("Request timed out.")

    monkeypatch.setattr(web, "resolve_scope", unavailable)
    assert client.get("/api/issuers/320193", params=params).status_code == 503


def test_live_research_requires_a_selected_issuer(client):
    response = client.post(
        "/api/research",
        json={
            "workflow": "investigate",
            "company": "Apple",
            "question": "What does Apple sell?",
            "mode": "live",
        },
    )
    assert response.status_code == 422
    assert "Select a company" in response.json()["message"]


def test_an_invalid_issuer_stops_before_the_agent_runs(client, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(web, "_gemini_configured", lambda: True)

    def unexpected(*_args, **_kwargs):
        pytest.fail("The agent must not start for an invalid issuer.")

    monkeypatch.setattr(web, "start_run", unexpected)
    response = client.post(
        "/api/research",
        json={
            "workflow": "investigate",
            "company": "AAPL",
            "cik": 789019,
            "question": "What does Apple sell?",
            "mode": "offline",
        },
    )
    events = [json.loads(line) for line in response.iter_lines()]
    assert events[-1]["type"] == "error"
    assert "do not match" in events[-1]["message"]
