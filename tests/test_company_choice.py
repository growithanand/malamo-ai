"""Explore tells searching, listing, selecting and choosing companies apart.

Gemini (scripted here) only states the user's intent and criterion. Python
looks companies up in the SEC directory, picks one when the user leaves the
choice to MALAMO, and validates the issuer, so no company identity comes from
the model.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from malamo import explore
from malamo.agent_requirements import issuers_named, read_directory
from malamo.evidence import ModelUsage, SourceRecord
from malamo.gemini import GeminiReply
from malamo.sec import Document, SecError, browse_issuers, find_company

TestClient = pytest.importorskip("starlette.testclient").TestClient
VisitorClient = pytest.importorskip("visitor").VisitorClient
web = pytest.importorskip("malamo.web")
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sec"
# Companies in the offline SEC snapshot whose names start with "C".
STARTING_WITH_C = {"COST", "CAT"}


def directory(*entries: tuple[str, int, str]) -> Document:
    record = SourceRecord(
        url=web.TICKERS_URL, retrieved_at=datetime.now(UTC), sha256="e" * 64
    )
    data = {
        str(i): {"ticker": ticker, "cik_str": cik, "title": title}
        for i, (ticker, cik, title) in enumerate(entries)
    }
    return Document(record, data)


SEC_DIRECTORY = directory(
    ("F", 37996, "FORD MOTOR CO"),
    ("FE", 1031296, "FIRSTENERGY CORP"),
    ("AAPL", 320193, "Apple Inc."),
    ("BNPQY", 1000001, "BANK OF FRANCE HOLDINGS"),
    ("FN", 1408710, "Fabrinet"),
    ("ACFN", 1000002, "ACORN ENERGY"),
)


def test_a_display_label_resolves_when_its_name_matches_the_ticker():
    # The saved conversation's failure: Gemini named "Ford Motor Co (F)".
    assert find_company(SEC_DIRECTORY, "Ford Motor Co (F)") == ("F", 37996)
    assert find_company(SEC_DIRECTORY, "Ford (F)") == ("F", 37996)
    # A plain name or ticker keeps working as before.
    assert find_company(SEC_DIRECTORY, "Ford Motor") == ("F", 37996)
    assert find_company(SEC_DIRECTORY, "f") == ("F", 37996)


def test_a_label_whose_name_and_ticker_disagree_is_refused():
    with pytest.raises(SecError, match="different company"):
        find_company(SEC_DIRECTORY, "Apple Inc. (F)")
    # An unknown ticker in the label falls back to the name alone.
    assert find_company(SEC_DIRECTORY, "Ford Motor Co (FORDX)") == ("F", 37996)
    with pytest.raises(SecError, match="not found"):
        find_company(SEC_DIRECTORY, "Nonexistent Motors (NOPE)")


def test_starts_with_browsing_matches_name_beginnings_only():
    tickers = [i.ticker for i in browse_issuers(SEC_DIRECTORY, "F", starts_with=True)]
    # Names starting with F, in SEC order; not a later word ("Bank of
    # France") or a ticker that merely contains F ("ACFN").
    assert tickers == ["F", "FE", "FN"]
    ranked = [i.ticker for i in browse_issuers(SEC_DIRECTORY, "F")]
    assert "BNPQY" in ranked  # The ranked search is unchanged.


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-0123456789abcdef")
    monkeypatch.delenv("MALAMO_SEC_USER_AGENT", raising=False)
    monkeypatch.setattr(web, "_gemini_configured", lambda: True)

    def unexpected(*_args, **_kwargs):
        pytest.fail("Choosing a company must not start paid research.")

    monkeypatch.setattr(web, "_run_research", unexpected)
    with VisitorClient(
        web.create_app(FIXTURES, tmp_path / "history.sqlite"),
        base_url="http://127.0.0.1",
    ) as client:
        yield client


def script(monkeypatch, *decisions):
    calls = []

    def decide(_key, model, **options):
        calls.append(options)
        return GeminiReply(
            text=json.dumps(decisions[len(calls) - 1]),
            usage=ModelUsage(
                model=model,
                prompt_version=options["prompt_version"],
                max_output_tokens=options["max_output_tokens"],
                thinking_level="low",
            ),
        )

    monkeypatch.setattr(explore, "request_json", decide)
    return calls


def chat_turn(client, chat, question):
    response = client.post(
        f"/api/conversations/{chat}/messages", json={"question": question}
    )
    assert response.status_code == 200, response.text
    turn = response.json()
    assert turn["stored"] is True
    return {**turn, "reply": turn["messages"][-1]["answer"]}


def test_a_labelled_company_from_gemini_is_selected(client, monkeypatch):
    script(monkeypatch, {"action": "select_company", "company": "Apple Inc. (AAPL)"})
    chat = client.post("/api/conversations", json={}).json()["conversation"]["id"]
    turn = chat_turn(client, chat, "Let's look at Apple")
    assert turn["reply"]["outcome"] == "company_selected"
    assert turn["state"]["context"]["ticker"] == "AAPL"


def test_a_delegated_choice_picks_an_eligible_directory_company(client, monkeypatch):
    calls = script(
        monkeypatch,
        {
            "action": "choose_company",
            "browse_query": "c",
            "browse_match": "starts_with",
            "pick": "random",
        },
    )
    chat = client.post("/api/conversations", json={}).json()["conversation"]["id"]
    turn = chat_turn(client, chat, "choose any random company that starts with c")
    reply = turn["reply"]

    assert len(calls) == 1
    assert reply["outcome"] == "company_selected"
    assert reply["proposal"] is None
    ticker = reply["context"]["issuer"]["ticker"]
    assert ticker in STARTING_WITH_C
    assert "at random" in reply["message"]
    assert "start with “c”" in reply["message"]
    # The pick becomes the conversation's company for later turns.
    assert turn["state"]["context"]["ticker"] == ticker
    # The intent reached Gemini without any company named by the model.
    assert "choose_company" in calls[0]["instructions"]


def test_every_pick_comes_from_the_directory(client, monkeypatch):
    decision = {
        "action": "choose_company",
        "browse_query": "C",
        "browse_match": "starts_with",
    }
    script(monkeypatch, *[decision] * 12)
    picked = {
        client.post(
            "/api/assistant", json={"question": "pick one starting with C"}
        ).json()["context"]["issuer"]["ticker"]
        for _ in range(12)
    }
    assert picked <= STARTING_WITH_C


def test_a_best_match_choice_takes_the_closest_eligible_match(client, monkeypatch):
    script(
        monkeypatch,
        {"action": "choose_company", "browse_query": "Micro", "pick": "best_match"},
    )
    answer = client.post(
        "/api/assistant", json={"question": "choose the company closest to Micro"}
    ).json()
    assert answer["context"]["issuer"]["ticker"] == "MSFT"
    assert "closest" in answer["message"]


def test_choosing_and_investigating_still_needs_confirmation(client, monkeypatch):
    script(
        monkeypatch,
        {
            "action": "choose_company",
            "browse_query": "C",
            "browse_match": "starts_with",
            "then_research": True,
            "question": "How did revenue change over the two latest fiscal years?",
        },
    )
    answer = client.post(
        "/api/assistant",
        json={"question": "pick a company starting with C and investigate revenue"},
    ).json()
    proposal = answer["proposal"]
    assert proposal["workflow"] == "investigate"
    assert proposal["issuer"]["ticker"] in STARTING_WITH_C
    assert "Review this question in Research" in answer["message"]


def test_no_company_is_invented_when_none_matches(client, monkeypatch):
    script(
        monkeypatch,
        {
            "action": "choose_company",
            "browse_query": "Q",
            "browse_match": "starts_with",
        },
    )
    answer = client.post(
        "/api/assistant", json={"question": "pick a company starting with Q"}
    ).json()
    assert answer["outcome"] == "clarification"
    assert answer["context"]["kind"] == "unscoped"
    assert "starts with “Q”" in answer["message"]


def test_listing_by_first_letter_shows_only_those_names(client, monkeypatch):
    decision = {
        "action": "list_companies",
        "browse_query": "C",
        "browse_match": "starts_with",
    }
    script(monkeypatch, decision, {"action": "list_companies"})
    page = client.post(
        "/api/assistant", json={"question": "list companies starting with C"}
    ).json()
    assert page["outcome"] == "company_list"
    assert {c["ticker"] for c in page["companies"]} == STARTING_WITH_C
    assert "start with “C”" in page["message"]
    assert page["browse"]["starts_with"] is True
    # A typed search afterwards is a ranked search again.
    search = client.post(
        "/api/assistant",
        json={
            "question": "Apple",
            "action": "company_search",
            "browse": page["browse"],
        },
    ).json()
    assert search["browse"]["starts_with"] is False
    assert search["companies"][0]["ticker"] == "AAPL"


APOSTROPHES = directory(
    ("LOW", 60667, "LOWES COMPANIES INC"),
    ("MCD", 63908, "MCDONALDS CORP"),
    ("M", 794367, "Macy's, Inc."),
    ("ORLY", 898173, "O REILLY AUTOMOTIVE INC"),
    ("V", 1403161, "VISA INC."),
    ("VSS", 1, "VISAS CORP"),
)


@pytest.mark.parametrize(
    ("name", "ticker"),
    [
        ("Lowe's", "LOW"),
        ("Lowe\u2019s", "LOW"),
        ("Lowes", "LOW"),
        ("McDonald's", "MCD"),
        ("Macys", "M"),
        ("Macy\u2019s", "M"),
        ("O'Reilly Automotive", "ORLY"),
    ],
)
def test_names_match_with_or_without_their_apostrophe(name, ticker):
    assert find_company(APOSTROPHES, name)[0] == ticker


@pytest.mark.parametrize(
    ("text", "tickers"),
    [
        ("How did McDonald's margin change?", ["MCD"]),
        ("How did Macy\u2019s sales change?", ["M"]),
        ("What was Visa's net income?", ["V"]),
    ],
)
def test_questions_name_companies_with_or_without_their_apostrophe(text, tickers):
    named = issuers_named(text, read_directory(APOSTROPHES.data))
    assert [entry.ticker for entry in named] == tickers
