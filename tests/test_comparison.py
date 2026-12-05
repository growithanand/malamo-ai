import json
import socket
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from malamo.cli import main
from malamo.comparison import compare_filings, match_wording
from malamo.evidence import FilingPassage
from malamo.sec import FixtureSecSource

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "sec"
UNSEEN_FILINGS = ROOT / "evals" / "fixtures" / "unseen-filings"
CASES = json.loads((ROOT / "evals/cases/filing-comparisons.json").read_bytes())


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda case: case["id"])
def test_comparison_links_the_expected_two_filings(case):
    source = FixtureSecSource(FIXTURES)

    report = compare_filings(
        case["company"], case["question"], source, source.manifest.as_of, "offline"
    )

    assert report.status == "complete"
    assert [review.filing.accession for review in report.filings] == case["accessions"]
    assert [review.filing.period_end.isoformat() for review in report.filings] == case[
        "period_ends"
    ]
    assert len(report.sources) == 4
    assert len(report.matches) == 1
    match = report.matches[0]
    assert match.kind == case["kind"]
    for review, evidence_id, text, expected in zip(
        report.filings,
        (match.earlier_id, match.later_id),
        (match.earlier_text, match.later_text),
        case["excerpts"],
        strict=True,
    ):
        passage = next(item for item in review.passages if item.id == evidence_id)
        assert expected in text
        assert text in passage.text
        assert passage.section == case["section"]
        assert passage.url.startswith(review.filing.url + "#")
    assert match.earlier_id != match.later_id


def test_comparison_keeps_narrative_under_amazon_table_headings():
    source = FixtureSecSource(UNSEEN_FILINGS)
    report = compare_filings(
        "AMZN",
        "Compare the year-end count of full-time and part-time employees in the Business sections of Amazon's fiscal 2023 and 2024 10-Ks.",
        source,
        source.manifest.as_of,
        "offline",
    )

    assert report.status == "complete"
    older, newer = report.filings
    assert older.filing.period_end == date(2023, 12, 31)
    assert newer.filing.period_end == date(2024, 12, 31)
    for review, count in [(older, "1,525,000"), (newer, "1,556,000")]:
        passage = next(passage for passage in review.passages if count in passage.text)
        assert passage.section == "business"
        assert passage.url.startswith(review.filing.url + "#")


def test_comparison_preserves_available_filing_when_another_is_missing():
    cutoff = date(2025, 10, 30)
    report = compare_filings(
        "Apple",
        "What are Apple's supply risks?",
        FixtureSecSource(FIXTURES),
        cutoff,
        "offline",
    )

    assert report.status == "partial"
    earlier, later = report.filings
    assert earlier.status == "failed"
    assert "offline snapshot has no document" in earlier.note
    assert later.filing.period_end == date(2024, 9, 28)
    assert later.passages
    assert report.matches == []
    assert all(review.filing.filed_on <= cutoff for review in report.filings)


def test_comparison_returns_partial_with_no_relevant_passages():
    source = FixtureSecSource(FIXTURES)
    report = compare_filings(
        "Microsoft",
        "Does Microsoft manufacture submarines?",
        source,
        source.manifest.as_of,
        "offline",
    )

    assert report.status == "partial"
    assert [review.passages for review in report.filings] == [[], []]
    assert report.matches == []
    assert report.notes == [
        "A comparison requires relevant evidence from both annual filings."
    ]


def test_comparison_marks_different_text_without_a_close_match_as_unclear(monkeypatch):
    source = FixtureSecSource(FIXTURES)
    get_original = source.get_raw

    def get_changed_excerpt(url):
        raw = get_original(url)
        if url.endswith("aapl-20250927.htm"):
            return replace(
                raw,
                content=raw.content.replace(
                    b"subject to significant supply and pricing risks",
                    b"The Company addresses supply risks through regional procurement agreements.",
                ),
            )
        return raw

    monkeypatch.setattr(source, "get_raw", get_changed_excerpt)
    report = compare_filings(
        "Apple",
        "What are Apple's supply risks?",
        source,
        source.manifest.as_of,
        "offline",
    )

    assert report.status == "complete"
    assert all(review.passages for review in report.filings)
    assert report.matches == []
    assert "change in the underlying disclosure is unclear" in report.notes[0]


def test_match_wording_pairs_each_statement_once_and_respects_sections():
    earlier_text = "Demand for the same equipment fell by more than 12% this year."
    later_text = "Demand for the same equipment rose by more than 12% this year."
    earlier = [
        FilingPassage(
            id="A",
            section="business",
            url="https://www.sec.gov/example-a",
            text=earlier_text,
        ),
        FilingPassage(
            id="B",
            section="business",
            url="https://www.sec.gov/example-a",
            text=earlier_text,
        ),
    ]
    later = [
        FilingPassage(
            id="C",
            section="risk_factors",
            url="https://www.sec.gov/example-b",
            text=earlier_text,
        ),
        FilingPassage(
            id="D",
            section="business",
            url="https://www.sec.gov/example-b",
            text=later_text,
        ),
    ]

    [match] = match_wording(earlier, later)

    assert match.kind == "similar"
    assert (match.earlier_id, match.later_id) == ("A", "D")
    assert (match.earlier_text, match.later_text) == (earlier_text, later_text)


def test_comparison_cli_works_offline_with_markdown_and_json(monkeypatch, capsys):
    def unexpected_connection(*args, **kwargs):
        pytest.fail("An offline comparison tried to connect to the network.")

    monkeypatch.setattr(socket.socket, "connect", unexpected_connection)
    case = CASES["cases"][0]
    args = [
        "compare",
        case["company"],
        case["question"],
        "--fixture-dir",
        str(FIXTURES),
    ]

    assert main(args + ["--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["matches"][0]["kind"] == "repeated"
    assert main(args) == 0
    markdown = capsys.readouterr().out
    assert "Wording found in both filings" in markdown
    assert "[F1-P2] [F2-P2]" in markdown
    assert "[F1-P2]: <https://www.sec.gov/" in markdown
    assert "[F2-P2]: <https://www.sec.gov/" in markdown
