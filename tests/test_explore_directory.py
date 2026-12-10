"""Explore's company browsing pages through the SEC directory without Gemini."""

from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest

from malamo import explore
from malamo.evidence import SourceRecord
from malamo.sec import Document, SecError, SecUnavailable

TestClient = pytest.importorskip("starlette.testclient").TestClient
VisitorClient = pytest.importorskip("visitor").VisitorClient
web = pytest.importorskip("malamo.web")
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sec"

# 30 registrants; every third one is outside MALAMO's research scope.
DIRECTORY = {
    str(i): {"cik_str": 1000 + i, "ticker": f"CO{i}", "title": f"Company {i} Corp"}
    for i in range(30)
}
OUTSIDE = {1000 + i for i in range(0, 30, 3)}


class Directory:
    def get(self, url):
        assert url == web.TICKERS_URL, "browsing must not fetch filings directly"
        record = SourceRecord(url=url, retrieved_at=datetime.now(UTC), sha256="d" * 64)
        return Document(record, DIRECTORY)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MALAMO_SEC_USER_AGENT", "Test contact")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    @contextmanager
    def open_source(mode, _fixture_dir):
        assert mode == "live"
        yield Directory()

    def resolve_scope(_ticker, _source, _as_of, _mode, *, cik):
        if cik in OUTSIDE:
            raise SecError("SEC SIC 6021 is outside the initial non-financial scope.")
        return None, []

    def no_gemini(*_args, **_kwargs):
        pytest.fail("Directory browsing must not call Gemini.")

    monkeypatch.setattr(web, "open_source", open_source)
    monkeypatch.setattr(web, "resolve_scope", resolve_scope)
    monkeypatch.setattr(explore, "request_json", no_gemini)
    app = web.create_app(FIXTURES, tmp_path / "history.sqlite")
    with VisitorClient(app, base_url="http://127.0.0.1") as client:
        yield client


def turn(client, question, action, browse=None):
    response = client.post(
        "/api/assistant",
        json={"question": question, "action": action, "browse": browse},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_browsing_pages_the_whole_directory_without_repeats(client):
    page = turn(client, "Browse companies", "company_more")
    shown, pages = [], 0
    while True:
        pages += 1
        assert page["outcome"] == "company_list"
        assert page["model_requests"] == 0
        assert page["company_total"] == 30
        assert page["browse"]["mode"] == "live"
        ciks = [c["cik"] for c in page["companies"]] + [
            item["issuer"]["cik"] for item in page["ineligible_companies"]
        ]
        assert 0 < len(ciks) <= web.BROWSE_PAGE
        assert not set(ciks) & set(shown)
        shown += ciks
        assert "of 30 companies" in page["message"]
        assert {c["cik"] for c in page["companies"]}.isdisjoint(OUTSIDE)
        assert all(
            item["issuer"]["cik"] in OUTSIDE and "outside" in item["reason"]
            for item in page["ineligible_companies"]
        )
        if not page["has_more_companies"]:
            break
        page = turn(client, "Show more companies", "company_more", page["browse"])
    assert sorted(shown) == sorted(e["cik_str"] for e in DIRECTORY.values())
    assert pages == 4
    end = turn(client, "Show more companies", "company_more", page["browse"])
    assert end["companies"] == [] and not end["has_more_companies"]
    assert "no more companies" in end["message"]


def test_a_search_pages_its_matches_and_a_new_search_starts_over(client):
    first = turn(client, "CO2", "company_search")
    tickers = [c["ticker"] for c in first["companies"]] + [
        i["issuer"]["ticker"] for i in first["ineligible_companies"]
    ]
    # The exact ticker ranks first, then the CO20–CO29 ticker prefixes.
    assert first["company_total"] == 11
    assert tickers[0] == "CO2"
    assert first["has_more_companies"]
    second = turn(client, "more", "company_more", first["browse"])
    assert second["browse"]["query"] == "CO2"
    more = [c["ticker"] for c in second["companies"]] + [
        i["issuer"]["ticker"] for i in second["ineligible_companies"]
    ]
    assert not set(more) & set(tickers) and len(tickers) + len(more) == 11
    assert "That is every match." in second["message"]
    restarted = turn(client, "CO1", "company_search", second["browse"])
    assert restarted["message"].startswith("Showing 1–")


def test_sec_outage_during_eligibility_is_reported(client, monkeypatch):
    def unavailable(*_args, **_kwargs):
        raise SecUnavailable("Request timed out after 3 attempts.")

    monkeypatch.setattr(web, "resolve_scope", unavailable)
    response = client.post(
        "/api/assistant", json={"question": "Browse", "action": "company_more"}
    )
    assert response.status_code == 503


def test_offline_workspace_says_it_is_browsing_the_snapshot(tmp_path, monkeypatch):
    monkeypatch.delenv("MALAMO_SEC_USER_AGENT", raising=False)
    app = web.create_app(FIXTURES, tmp_path / "history.sqlite")
    with VisitorClient(app, base_url="http://127.0.0.1") as client:
        page = turn(client, "Browse companies", "company_more")
    assert page["browse"]["mode"] == "offline"
    assert page["company_total"] == 4
    assert "offline SEC snapshot" in page["message"]
    assert {c["ticker"] for c in page["companies"]} == {"AAPL", "MSFT", "COST", "CAT"}
