import copy
import json
import shutil
import socket
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from malamo.cli import main
from malamo.financials import REPORTED_CONCEPTS
from malamo.investigation import investigate
from malamo.research import research
from malamo.sec import TICKERS_URL, FixtureSecSource, company_facts_url, submissions_url

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "sec"
EVALUATION = json.loads(
    (ROOT / "evals" / "cases" / "annual-financials.json").read_bytes()
)
CUTOFF = date.fromisoformat(EVALUATION["as_of"])
MSFT_FACTS = company_facts_url(789019)
MSFT_SUBMISSIONS = submissions_url(789019)
REVENUE = REPORTED_CONCEPTS["revenue"][0]


def _fixture_with_changes(changes):
    source = FixtureSecSource(FIXTURES)

    def get(url):
        document = source.get(url)
        if url in changes:
            changes[url](document.data)
        return document

    return SimpleNamespace(get=get)


def _latest_revenue(data):
    facts = data["facts"]["us-gaap"][REVENUE]["units"]["USD"]
    return next(
        fact
        for fact in facts
        if fact["end"] == "2025-06-30" and fact["filed"] == "2025-07-30"
    )


@pytest.mark.parametrize(
    "expected", EVALUATION["cases"], ids=lambda case: case["ticker"]
)
def test_offline_report_matches_reviewed_10k_figures(expected):
    report = research(expected["ticker"], FixtureSecSource(FIXTURES), CUTOFF, "offline")

    assert report.status == "complete"
    assert report.issuer.cik == expected["cik"]
    assert len(report.fiscal_years) == 3
    previous_revenue = None
    for year, period in zip(report.fiscal_years, expected["periods"], strict=True):
        assert year.start.isoformat() == period["start"]
        assert year.end.isoformat() == period["end"]
        metric_values = dict(
            zip(expected["metric_order"], period["usd_millions"], strict=True)
        )
        for key, usd_millions in metric_values.items():
            metric = year.metrics[key]
            assert metric.value == usd_millions * 1_000_000
            assert metric.unit == "USD"
            assert metric.evidence_ids
            for evidence_id in metric.evidence_ids:
                evidence = report.evidence[evidence_id]
                assert evidence.filing.url == expected["filing_url"]
                assert evidence.filing.accession == expected["accession"]
                assert evidence.filing.filed_on <= CUTOFF
                assert evidence.issuer_cik == expected["cik"]
                assert evidence.period_start == year.start
                assert evidence.period_end == year.end
                if key in REPORTED_CONCEPTS:
                    assert evidence.original_value == metric.value
        free_cash_flow = year.metrics["free_cash_flow"]
        assert free_cash_flow.evidence_ids == (
            year.metrics["operating_cash_flow"].evidence_ids
            + year.metrics["capital_expenditure"].evidence_ids
        )
        assert (
            free_cash_flow.formula == "operating cash flow - cash capital expenditure"
        )

        revenue = Decimal(metric_values["revenue"])
        margin = Decimal(metric_values["operating_income"]) * 100 / revenue
        assert year.metrics["operating_margin"].value == round(margin, 4)
        growth = year.metrics["revenue_growth"]
        if previous_revenue is None:
            assert growth.value is None
        else:
            expected_growth = ((revenue / previous_revenue) - 1) * 100
            assert growth.value == round(expected_growth, 4)
            assert len(growth.evidence_ids) == 2
        previous_revenue = revenue


def test_cli_uses_frozen_fixtures_without_network(monkeypatch, capsys):
    def unexpected_connection(*args, **kwargs):
        pytest.fail("An offline run tried to connect to the network.")

    monkeypatch.setattr(socket.socket, "connect", unexpected_connection)
    args = ["research", " aapl ", "--fixture-dir", str(FIXTURES)]

    assert main(args + ["--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "complete"
    assert report["ticker"] == "AAPL"
    assert report["as_of"] == "2025-11-01"
    assert report["fiscal_years"][0]["metrics"]["revenue_growth"]["value"] is None
    assert main(args) == 0
    markdown = capsys.readouterr().out
    assert "416,161.00 [F1]" in markdown
    assert "Fiscal years differ in length" in markdown
    assert EVALUATION["cases"][1]["filing_url"] in markdown


def test_unknown_ticker_produces_failed_report(capsys):
    result = main(
        ["research", "UNKNOWN", "--format", "json", "--fixture-dir", str(FIXTURES)]
    )

    assert result == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "failed"
    assert report["fiscal_years"] == []
    assert "Ticker UNKNOWN was not found" in report["notes"][0]


def test_cutoff_excludes_later_filings():
    cutoff = date(2025, 10, 30)
    report = research("AAPL", FixtureSecSource(FIXTURES), cutoff, "offline")

    assert report.status == "complete"
    assert [year.end.isoformat() for year in report.fiscal_years] == [
        "2022-09-24",
        "2023-09-30",
        "2024-09-28",
    ]
    assert all(item.filing.filed_on <= cutoff for item in report.evidence.values())
    assert report.fiscal_years[-1].metrics["revenue"].value == 391_035_000_000


@pytest.mark.parametrize(
    ("cutoff", "accession", "earlier", "later", "values"),
    [
        (
            date(2026, 3, 12),
            "0000104169-25-000021",
            date(2024, 1, 31),
            date(2025, 1, 31),
            {
                "revenue": (648_125_000_000, 680_985_000_000, 32_860_000_000),
                "net_sales": (642_637_000_000, 674_538_000_000, 31_901_000_000),
            },
        ),
        (
            date(2026, 3, 13),
            "0000104169-26-000055",
            date(2025, 1, 31),
            date(2026, 1, 31),
            {
                "revenue": (680_985_000_000, 713_163_000_000, 32_178_000_000),
                "net_sales": (674_538_000_000, 706_413_000_000, 31_875_000_000),
            },
        ),
    ],
)
def test_walmart_distinguishes_reported_sales_and_total_revenue(
    cutoff, accession, earlier, later, values
):
    source = FixtureSecSource(FIXTURES.with_name("sec-walmart"))
    report = investigate(
        "Walmart",
        "How did Walmart's net sales and total revenue change?",
        source,
        cutoff,
        "offline",
    )
    [step] = report.results
    assert step.tool == "research"
    assert set(values) == {change.metric for change in report.metric_changes}
    for change in report.metric_changes:
        assert (change.earlier_end, change.later_end) == (earlier, later)
        assert (change.earlier_value, change.later_value, change.absolute_change) == (
            values[change.metric]
        )
        anchors = ("f-88", "f-87") if change.metric == "revenue" else ("f-82", "f-81")
        for ids, period_end, anchor in zip(
            (change.earlier_evidence_ids, change.later_evidence_ids),
            (earlier, later),
            anchors,
            strict=True,
        ):
            [evidence_id] = ids
            fact = step.result.evidence[evidence_id]
            assert fact.filing.accession == accession
            assert fact.filing.filed_on <= cutoff
            assert fact.period_end == period_end
            assert fact.concept == (
                "Revenues"
                if change.metric == "revenue"
                else "RevenueFromContractWithCustomerExcludingAssessedTax"
            )
            assert fact.statement_url == f"{fact.filing.url}#{anchor}"


def test_distinct_looking_revenue_tags_need_matching_filing_rows():
    source = FixtureSecSource(FIXTURES.with_name("sec-walmart"))

    def unverified_statement(url):
        document = source.get_raw(url)
        return replace(
            document,
            content=document.content.replace(b">Net sales<", b">Unlabeled sales<"),
        )

    report = research(
        "WMT",
        SimpleNamespace(get=source.get, get_raw=unverified_statement),
        date(2026, 3, 13),
        "offline",
    )
    latest = report.fiscal_years[-1].metrics
    assert report.status == "partial"
    assert "net_sales" not in latest
    assert latest["revenue"].value is None
    assert latest["operating_cash_flow"].value is not None


def test_missing_annual_usd_fact_keeps_the_rest_of_the_report():
    def replace_annual_fact(data):
        units = data["facts"]["us-gaap"][REVENUE]["units"]
        fact = _latest_revenue(data)
        units["EUR"] = [dict(fact)]
        fact["start"] = "2025-04-01"

    source = _fixture_with_changes({MSFT_FACTS: replace_annual_fact})
    report = research("MSFT", source, CUTOFF, "offline")
    latest = report.fiscal_years[-1].metrics

    assert report.status == "partial"
    assert latest["revenue"].value is None
    assert latest["operating_margin"].value is None
    assert latest["free_cash_flow"].value == 71_611_000_000


def test_conflicting_latest_facts_do_not_get_a_value():
    def add_conflicting_fact(data):
        facts = data["facts"]["us-gaap"][REVENUE]["units"]["USD"]
        facts.append(dict(_latest_revenue(data), val=280_000_000_000))

    report = research(
        "MSFT",
        _fixture_with_changes({MSFT_FACTS: add_conflicting_fact}),
        CUTOFF,
        "offline",
    )
    revenue = report.fiscal_years[-1].metrics["revenue"]

    assert report.status == "partial"
    assert revenue.value is None
    assert {
        report.evidence[item].original_value
        for item in revenue.alternative_evidence_ids
    } == {
        280_000_000_000,
        281_724_000_000,
    }


def test_later_amendment_keeps_the_original_as_an_alternative():
    accession = "0000950170-25-123456"

    def add_filing(data):
        recent = data["filings"]["recent"]
        fields = {
            "form": "10-K/A",
            "filingDate": "2025-08-10",
            "reportDate": "2025-06-30",
            "accessionNumber": accession,
            "primaryDocument": "amendment.htm",
        }
        for key, value in fields.items():
            recent[key].append(value)

    def add_amended_fact(data):
        facts = data["facts"]["us-gaap"][REVENUE]["units"]["USD"]
        facts.append(
            dict(
                _latest_revenue(data),
                val=280_000_000_000,
                accn=accession,
                form="10-K/A",
                filed="2025-08-10",
            )
        )

    source = _fixture_with_changes(
        {MSFT_SUBMISSIONS: add_filing, MSFT_FACTS: add_amended_fact}
    )
    report = research("MSFT", source, CUTOFF, "offline")
    revenue = report.fiscal_years[-1].metrics["revenue"]

    assert report.status == "complete"
    assert revenue.value == 280_000_000_000
    assert report.evidence[revenue.evidence_ids[0]].filing.accession == accession
    assert (
        report.evidence[revenue.alternative_evidence_ids[0]].original_value
        == 281_724_000_000
    )
    original = research("MSFT", source, date(2025, 8, 9), "offline")
    assert original.fiscal_years[-1].metrics["revenue"].value == 281_724_000_000


def test_zero_denominator_leaves_margin_missing():
    def zero_revenue(data):
        _latest_revenue(data)["val"] = 0

    report = research(
        "MSFT", _fixture_with_changes({MSFT_FACTS: zero_revenue}), CUTOFF, "offline"
    )
    latest = report.fiscal_years[-1].metrics

    assert report.status == "partial"
    assert latest["revenue"].value == 0
    assert latest["operating_margin"].value is None
    assert latest["operating_margin"].note == "The denominator is zero."


def test_fixture_checksum_rejects_changed_data(tmp_path):
    destination = tmp_path / "sec"
    shutil.copytree(FIXTURES, destination)
    with (destination / "company_tickers.json").open("ab") as handle:
        handle.write(b"\n")

    report = research("MSFT", FixtureSecSource(destination), CUTOFF, "offline")

    assert report.status == "failed"
    assert "checksum mismatch" in report.notes[0]
    assert TICKERS_URL in report.notes[0]


def _capital_expenditure(changes):
    source = _fixture_with_changes({MSFT_FACTS: changes})
    report = research("MSFT", source, CUTOFF, "offline")
    return report.fiscal_years[-1].metrics


def test_productive_assets_line_is_read_when_it_is_the_only_one():
    def rename(data):
        facts = data["facts"]["us-gaap"]
        facts["PaymentsToAcquireProductiveAssets"] = facts.pop(
            "PaymentsToAcquirePropertyPlantAndEquipment"
        )

    metrics = _capital_expenditure(rename)
    assert metrics["capital_expenditure"].value == 64_551_000_000
    assert "can include intangible assets" in metrics["capital_expenditure"].note
    assert metrics["free_cash_flow"].value == 71_611_000_000


def test_productive_assets_line_never_competes_with_property_and_equipment():
    def add(data):
        facts = data["facts"]["us-gaap"]
        other = copy.deepcopy(facts["PaymentsToAcquirePropertyPlantAndEquipment"])
        for fact in other["units"]["USD"]:
            fact["val"] += 1_000_000
        facts["PaymentsToAcquireProductiveAssets"] = other

    metric = _capital_expenditure(add)["capital_expenditure"]
    assert metric.value == 64_551_000_000
    assert metric.note is None
