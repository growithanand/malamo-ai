from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from malamo.evidence import (
    FilingAnswer,
    FilingComparison,
    FinancialReport,
    Investigation,
)
from malamo.report_history import list_reports, load_report, save_report

AppTest = pytest.importorskip("streamlit.testing.v1").AppTest
APP_PATH = Path(__file__).resolve().parents[1] / "streamlit_app.py"
HISTORY_PATH = Path("reports/history.sqlite")


def test_open_workspace_with_offline_financial_brief():
    app = AppTest.from_file(APP_PATH, default_timeout=15).run()

    assert not app.exception
    assert app.radio(key="source").value == "offline"
    report = app.session_state.report
    assert isinstance(report, FinancialReport)
    assert report.ticker == "MSFT"
    assert len(app.metric) == 3
    assert len(app.get("vega_lite_chart")) == 1
    assert len(app.download_button) == 2
    assert len(app.get("link_button")) == len(report.sources)


def test_trace_calculated_figure_and_unavailable_year():
    app = AppTest.from_file(APP_PATH, default_timeout=15).run()
    app.selectbox(key="trace_metric").set_value("free_cash_flow").run()

    trace = next(tab for tab in app.tabs if tab.label == "Trace figures")
    assert {item.value for item in trace.code} == {
        "operating cash flow - cash capital expenditure",
        "NetCashProvidedByUsedInOperatingActivities",
        "PaymentsToAcquirePropertyPlantAndEquipment",
    }
    assert trace.markdown[0].value == "**USD 71,611,000,000**"
    assert any(
        "msft-20250630.htm" in item.value and "[SEC Company Facts]" in item.value
        for item in trace.markdown
    )

    app.selectbox(key="trace_year").set_value(date(2023, 6, 30))
    app.selectbox(key="trace_metric").set_value("revenue_growth").run()
    trace = next(tab for tab in app.tabs if tab.label == "Trace figures")
    assert trace.markdown[0].value == "**Figure unavailable**"
    assert trace.info[0].value == "Prior year is outside the report window."


@pytest.mark.parametrize(
    ("workflow", "question", "report_type", "company", "ticker", "has_figures"),
    [
        ("Financial brief", "", FinancialReport, "Apple", "AAPL", True),
        (
            "Filing question",
            "What does Apple sell?",
            FilingAnswer,
            "Apple",
            "AAPL",
            False,
        ),
        (
            "Compare filings",
            "How did component supply risks change?",
            FilingComparison,
            "Apple",
            "AAPL",
            False,
        ),
        (
            "Investigation",
            "What does Apple sell?",
            Investigation,
            "Apple",
            "AAPL",
            False,
        ),
        (
            "Investigation",
            "How has Microsoft's operating cash flow changed?",
            Investigation,
            "Microsoft",
            "MSFT",
            True,
        ),
    ],
)
def test_submit_save_and_reopen_research_report(
    workflow, question, report_type, company, ticker, has_figures, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    app = AppTest.from_file(APP_PATH, default_timeout=15).run()
    app.selectbox(key="workflow").set_value(workflow).run()
    app.text_input[0].set_value(company)
    if question:
        app.text_area[0].set_value(question)
    submit = next(button for button in app.button if button.label == "Run research")
    submit.click().run()

    assert not app.exception
    assert not app.error
    report = app.session_state.report
    assert isinstance(report, report_type)
    assert report.issuer.ticker == ticker
    assert report.status == "complete"
    assert report.sources
    expected = report.model_dump_json()

    app.button(key="save_report").click().run()
    assert app.success[0].value == "Saved to local report history."
    app.button(key="save_report").click().run()
    (saved,) = list_reports(HISTORY_PATH)
    assert load_report(HISTORY_PATH, saved.report_id).model_dump_json() == expected

    def unexpected_sec_read(*args, **kwargs):
        pytest.fail("Opening a saved report read SEC data.")

    monkeypatch.setattr("malamo.sec.FixtureSecSource.get", unexpected_sec_read)
    reopened = AppTest.from_file(APP_PATH, default_timeout=15)
    reopened.session_state.workspace = "Saved reports"
    reopened.run()
    assert not reopened.exception
    assert not reopened.error
    assert reopened.selectbox(key="saved_report").value == saved.report_id
    assert reopened.header[0].value == report.issuer.name
    assert len(reopened.get("link_button")) == len(report.sources)
    assert len(reopened.download_button) == 2
    assert any(tab.label == "Trace figures" for tab in reopened.tabs) == has_figures
    if has_figures:
        trace = next(tab for tab in reopened.tabs if tab.label == "Trace figures")
        assert any("10-K filed" in item.value for item in trace.markdown)


def test_saved_reports_is_empty_until_first_save(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    app = AppTest.from_file(APP_PATH, default_timeout=15).run()
    app.radio(key="workspace").set_value("Saved reports").run()

    assert not app.exception
    assert not app.error
    assert (
        app.info[0].value
        == "Use Save report on a research result to find it here later."
    )
    assert not HISTORY_PATH.exists()


def test_saved_reports_can_open_entries_saved_at_the_same_time(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    app = AppTest.from_file(APP_PATH, default_timeout=15).run()
    first = app.session_state.report
    second = first.model_copy(update={"as_of": date(2025, 10, 31)})
    with patch("malamo.report_history.datetime") as clock:
        clock.now.return_value = datetime(2025, 11, 1, 12, tzinfo=UTC)
        save_report(HISTORY_PATH, first)
        save_report(HISTORY_PATH, second)

    entries = list_reports(HISTORY_PATH)
    app.radio(key="workspace").set_value("Saved reports").run()
    picker = app.selectbox(key="saved_report")
    assert len(set(picker.options)) == 2
    for entry in entries:
        picker.set_value(entry.report_id).run()
        report = load_report(HISTORY_PATH, entry.report_id)
        assert not app.exception
        assert any(
            f"Filings through {report.as_of:%b %d, %Y}" in caption.value
            for caption in app.caption
        )
        picker = app.selectbox(key="saved_report")
