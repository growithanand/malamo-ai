import json
import socket
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from malamo.cli import main
from malamo.evidence import PlanStep, ResearchPlan, SourceRecord
from malamo.filings import extract_passages
from malamo.investigation import investigate
from malamo.questions import answer_question
from malamo.sec import FixtureSecSource, RawDocument, SecError, find_company

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "sec"
CASES = json.loads((ROOT / "evals/cases/filing-questions.json").read_bytes())


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda case: case["id"])
def test_filing_question_retrieves_reviewed_evidence(case):
    source = FixtureSecSource(FIXTURES)
    answer = answer_question(
        case["company"], case["question"], source, source.manifest.as_of, "offline"
    )
    assert answer.status == case["status"]
    assert answer.issuer.ticker == case["ticker"]
    assert answer.filing.accession == case["accession"]
    assert answer.sources[-1].url == answer.filing.url
    if "section" not in case:
        assert answer.passages == []
        assert "did not provide a close match" in answer.notes[0]
        return
    passage = answer.passages[0]
    assert passage.section == case["section"]
    assert passage.url == f"{answer.filing.url}#{case['anchor']}"
    assert case["passage_contains"] in passage.text


def test_offline_ask_cli_works_without_network(monkeypatch, capsys):
    def unexpected_connection(*args, **kwargs):
        pytest.fail("The offline command tried to connect to the network.")

    monkeypatch.setattr(socket.socket, "connect", unexpected_connection)
    args = [
        "ask",
        "Microsoft",
        "How does Microsoft make money?",
        "--fixture-dir",
        str(FIXTURES),
    ]
    assert main(args + ["--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["synthesis"] == "excerpts"
    assert report["passages"][0]["url"].endswith("#item_1_business")
    assert main(args) == 0
    assert "[P1]: <https://www.sec.gov/" in capsys.readouterr().out


def test_offline_cutoff_never_uses_a_later_10k():
    answer = answer_question(
        "Apple",
        "What does Apple sell?",
        FixtureSecSource(FIXTURES),
        date(2025, 10, 30),
        "offline",
    )
    assert answer.filing.filed_on == date(2024, 11, 1)
    assert answer.status == "complete"
    assert answer.passages[0].section == "business"


@pytest.mark.parametrize(
    "price",
    [
        None,
        "Electric water heater installation is $199 per unit.",
        "We offer free installation for each electric water heater purchased in our stores.",
    ],
)
def test_price_evidence_must_apply_to_the_service_requested(monkeypatch, price):
    source = FixtureSecSource(FIXTURES)
    original = source.get_raw
    paragraphs = [
        "Our electric water heater installation service is available at select stores.",
        "Electric water heaters cost $500, and installation is available in select stores.",
        "We offer free delivery for electric water heaters and provide installation on request.",
        "We offer free estimates for electric water heater installation at select stores.",
        "For electric water heater installation, estimates are free at select stores.",
        "Gas water heater installation is $99 per unit.",
    ]
    if price is not None:
        paragraphs.append(price)

    def get_raw(url):
        document = original(url)
        if not url.endswith("msft-20250630.htm"):
            return document
        markup = "".join(f"<p>{text}</p>" for text in paragraphs).encode()
        return replace(
            document,
            content=document.content.replace(
                b'<h2 id="item_1_business">Item 1. Business</h2>',
                b'<h2 id="item_1_business">Item 1. Business</h2>' + markup,
            ),
        )

    monkeypatch.setattr(source, "get_raw", get_raw)
    question = "How much does Microsoft charge to install an electric water heater?"
    direct = answer_question("MSFT", question, source, source.manifest.as_of, "offline")
    rewritten = investigate(
        "MSFT",
        question,
        source,
        source.manifest.as_of,
        "offline",
        plan_override=ResearchPlan(
            steps=[
                PlanStep(
                    tool="ask",
                    focus="What installation services are available for water heaters?",
                )
            ]
        ),
    )
    expected_status = "complete" if price else "partial"
    assert rewritten.status == direct.status == expected_status
    for answer in (direct, rewritten.results[0].result):
        assert [passage.text for passage in answer.passages] == (
            [price] if price else []
        )
        if not price:
            assert any(
                "did not establish the requested price" in note for note in answer.notes
            )


def test_financial_brief_alone_does_not_establish_a_service_price():
    source = FixtureSecSource(FIXTURES)
    question = (
        "What does Microsoft charge for installation of an electric water heater?"
    )
    report = investigate(
        "MSFT",
        question,
        source,
        source.manifest.as_of,
        "offline",
        plan_override=ResearchPlan(steps=[PlanStep(tool="research", focus=question)]),
    )
    assert report.results[0].result.status == "complete"
    assert report.status == "partial"
    assert "The financial brief did not establish the requested price." in report.notes


@pytest.mark.parametrize(
    "question",
    [
        "What is the exact current stock price of UPS?",
        "What is the current price of UPS stock?",
        "What's the UPS share price?",
        "What's UPS trading at today?",
    ],
)
def test_market_quote_requests_stay_partial_in_filing_search_and_investigation(
    question,
):
    source = FixtureSecSource(ROOT / "evals/fixtures/unseen-filings")
    cutoff = source.manifest.as_of
    answer = answer_question("UPS", question, source, cutoff, "offline")
    rewritten = investigate(
        "UPS",
        question,
        source,
        cutoff,
        "offline",
        plan_override=ResearchPlan(
            steps=[PlanStep(tool="ask", focus="What risks does UPS report?")]
        ),
    )

    assert answer.status == rewritten.status == "partial"
    assert answer.passages == rewritten.results[0].result.passages == []
    assert "market data source" in answer.notes[0]
    assert "market data source" in rewritten.notes[0]


def test_offline_ask_preserves_missing_filing_error():
    answer = answer_question(
        "Apple",
        "What does Apple sell?",
        FixtureSecSource(FIXTURES),
        date(2024, 10, 30),
        "offline",
    )
    assert answer.filing.filed_on == date(2023, 11, 3)
    assert answer.status == "failed"
    assert answer.passages == []
    assert "offline snapshot has no document" in answer.notes[0]


def test_costco_management_heading_with_denomination_note_is_retrievable():
    url = (
        "https://www.sec.gov/Archives/edgar/data/909832/"
        "000090983224000049/cost-20240901.htm"
    )
    document = FixtureSecSource(FIXTURES).get_raw(url)
    [passage] = [
        item
        for item in extract_passages(document)
        if item.section == "management_discussion"
    ]
    assert passage.url == f"{url}#ied98cc882e5d481daeb0d876006a17ac_46"
    assert "from net sales and membership fees" in passage.text


@pytest.mark.parametrize(
    "business_heading",
    [
        "Item 1. Business",
        "Item 1—Business",
        "Item 1. Business.",
        "<table><tr><td>&nbsp;</td></tr><tr><td>Item&nbsp;1.</td><td>Business</td></tr></table>",
    ],
)
def test_extraction_uses_body_headings_and_ignores_hidden_and_tabular_text(
    business_heading,
):
    html = f"""
    <html><body>
      <table><tr><td><a href="#business">Business</a></td></tr></table>
      <div id="business"></div>
      <div>{business_heading}</div>
      <ix:header><div>An invisible XBRL header should never be presented as evidence.</div></ix:header>
      <div style="visibility: hidden"><p>Hidden narrative should never be presented as evidence.</p></div>
      <p>The company sells <span>bearings</span> and pumps to industrial customers.</p>
      <table><tr><td><p>A table footnote should never be presented as a narrative passage.</p></td></tr></table>
      <p>Item 1A. Risk Factors</p>
      <p>The company depends on a single supplier for specialized components.</p>
      <p>Item 1B. Unresolved Staff Comments</p>
      <p>This paragraph should not be assigned to the Risk Factors section.</p>
    </body></html>
    """.encode()
    raw = RawDocument(
        SourceRecord(
            url="https://www.sec.gov/sample",
            retrieved_at=datetime.now(UTC),
            sha256="test",
        ),
        html,
    )
    passages = extract_passages(raw)
    assert [passage.section for passage in passages] == ["business", "risk_factors"]
    assert passages[0].url == "https://www.sec.gov/sample#business"
    assert "sells bearings and pumps" in passages[0].text
    assert passages[1].url == "https://www.sec.gov/sample"


def test_prefix_for_multiple_company_names_requires_ticker():
    index = FixtureSecSource(FIXTURES).get(
        "https://www.sec.gov/files/company_tickers.json"
    )
    index.data["2"] = {"ticker": "EXM", "cik_str": 1, "title": "Sample Supply Corp"}
    index.data["3"] = {
        "ticker": "EXN",
        "cik_str": 2,
        "title": "Sample Manufacturing LLC",
    }
    with pytest.raises(SecError, match="matches multiple issuers"):
        find_company(index, "Sample")
