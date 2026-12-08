"""Regression tests for 10-K section extraction.

The running-header case was found while annotating the independent retrieval
holdout: Delta Air Lines prints "Item 7. MD&A - <subsection>" at the top of each
page, and the parser discarded everything after the first such header.
"""

from datetime import UTC, datetime

from malamo.filings import extract_passages
from malamo.sec import _raw_document

URL = "https://www.sec.gov/Archives/edgar/data/1/acme-20241231.htm"
FILLER = " The discussion continues with enough detail to form a full passage."


def document(*blocks: str):
    body = "".join(blocks)
    html = f"<html><body>{body}</body></html>".encode()
    return _raw_document(URL, datetime(2026, 12, 8, tzinfo=UTC), html)


def p(text: str, anchor: str | None = None) -> str:
    attribute = f' id="{anchor}"' if anchor else ""
    return f"<p{attribute}>{text}</p>"


def sections(passages):
    return [(passage.section, passage.text.split(".")[0]) for passage in passages]


def test_running_mdna_page_headers_keep_the_section():
    passages = extract_passages(
        document(
            p("Item 7. Management's Discussion and Analysis", "mdna"),
            p("Overview of operating results for the year." + FILLER),
            p("Item 7. MD&A - Results of Operations"),
            p("Operating revenue increased on higher capacity." + FILLER),
            p("Item 7. MD&A - Financial Condition and Liquidity"),
            p("Cash from operations funded capital spending." + FILLER),
            p("Item 7A. Quantitative and Qualitative Disclosures About Market Risk"),
            p("Fuel hedges reduce exposure to price changes." + FILLER),
        )
    )
    assert sections(passages) == [
        ("management_discussion", "Overview of operating results for the year"),
        ("management_discussion", "Operating revenue increased on higher capacity"),
        ("management_discussion", "Cash from operations funded capital spending"),
    ]
    # Citations keep pointing at the Item 7 heading, not at a page header.
    assert {passage.url for passage in passages} == {f"{URL}#mdna"}
    assert [passage.id for passage in passages] == ["P1", "P2", "P3"]


def test_running_headers_do_not_open_a_section_or_cross_item_boundaries():
    passages = extract_passages(
        document(
            p("Item 6. [Reserved]"),
            # A page header for an item that has not started is not a heading.
            p("Item 7. MD&A"),
            p("Text between items that belongs to no extracted section." + FILLER),
            p("Item 1A. Risk Factors", "risks"),
            p("Fuel price volatility could hurt results." + FILLER),
            # Another item's running header still ends the current section.
            p("Item 7. MD&A - Results of Operations"),
            p("This text follows an unrecognised Item 7 header." + FILLER),
            p("Item 7. Management's Discussion and Analysis", "mdna"),
            p("Revenue grew in every region." + FILLER),
            p("Item 8. Financial Statements"),
            p("Notes to the financial statements are not extracted." + FILLER),
        )
    )
    assert sections(passages) == [
        ("risk_factors", "Fuel price volatility could hurt results"),
        ("management_discussion", "Revenue grew in every region"),
    ]
