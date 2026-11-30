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
from malamo.sec import TICKERS_URL, FixtureSecSource

AppTest = pytest.importorskip("streamlit.testing.v1").AppTest
APP_PATH = Path(__file__).resolve().parents[1] / "streamlit_app.py"
HISTORY_PATH = Path("reports/history.sqlite")


def submit_research(app):
    label = (
        "Run investigation"
        if app.selectbox(key="workflow").value == "Investigation"
        else "Run research"
    )
    next(button for button in app.button if button.label == label).click().run()


def test_workspace_defaults_to_investigation_and_runs_an_offline_example():
    app = AppTest.from_file(APP_PATH, default_timeout=15).run()
    assert not app.exception
    assert app.radio(key="source").value == "offline"
    assert app.selectbox(key="workflow").value == "Investigation"
    assert "report" not in app.session_state
    example = next(
        button for button in app.button if button.label == "Run Microsoft example"
    )
    example.click().run()

    assert not app.exception
    report = app.session_state.report
    assert isinstance(report, Investigation)
    assert report.status == "complete"
    assert [step.tool for step in report.results] == ["research", "ask"]
    assert report.issuer.ticker == "MSFT"
    assert any(item.value == "**Review annual financials**" for item in app.markdown)
    assert any(
        item.value == "**Find relevant filing excerpts**" for item in app.markdown
    )


def test_financial_brief_displays_figures_and_citations():
    app = AppTest.from_file(APP_PATH, default_timeout=15).run()
    app.selectbox(key="workflow").set_value("Financial brief").run()
    submit_research(app)

    assert not app.exception
    report = app.session_state.report
    assert isinstance(report, FinancialReport)
    assert report.ticker == "MSFT"
    assert len(app.metric) == 3
    assert len(app.get("vega_lite_chart")) == 1
    assert len(app.download_button) == 2
    assert len(app.get("link_button")) == len(report.sources)


def test_trace_calculated_figure_and_unavailable_year():
    app = AppTest.from_file(APP_PATH, default_timeout=15).run()
    app.selectbox(key="workflow").set_value("Financial brief").run()
    submit_research(app)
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
        field = next(
            area for area in app.text_area if area.label == "Research question"
        )
        field.set_value(question)
    submit_research(app)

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


def test_follow_up_from_saved_report_keeps_issuer_source_and_cutoff(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    app = AppTest.from_file(APP_PATH, default_timeout=15).run()
    app.selectbox(key="workflow").set_value("Financial brief").run()
    app.text_input[0].set_value("Apple")
    app.date_input(key="cutoff_offline").set_value(date(2025, 10, 30))
    submit_research(app)
    original = app.session_state.report
    app.button(key="save_report").click().run()
    (saved,) = list_reports(HISTORY_PATH)

    requested = []
    get_document = FixtureSecSource.get

    def record_document(source, url):
        requested.append(url)
        return get_document(source, url)

    monkeypatch.setattr(FixtureSecSource, "get", record_document)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    reopened = AppTest.from_file(APP_PATH, default_timeout=15)
    reopened.session_state.workspace = "Saved reports"
    reopened.run()
    submit = next(
        button for button in reopened.button if button.label == "Search filings"
    )
    submit.click().run()
    assert reopened.error[0].value == "Enter a question about the company's filings."
    assert not requested

    question = "What does Apple sell?"
    field = next(
        area for area in reopened.text_area if area.label == "Follow-up question"
    )
    field.set_value(question)
    submit = next(
        button for button in reopened.button if button.label == "Search filings"
    )
    with patch("malamo.synthesis.add_gemini_synthesis") as synthesize:
        submit.click().run()
        synthesize.assert_not_called()

    assert not reopened.exception
    assert not reopened.error
    assert reopened.radio(key="workspace").value == "Research"
    assert len(requested) == 1 and TICKERS_URL not in requested
    answer = reopened.session_state.report
    assert isinstance(answer, FilingAnswer)
    assert answer.issuer == original.issuer
    assert answer.as_of == original.as_of
    assert answer.mode == original.mode == "offline"
    assert answer.question == question
    assert answer.filing.period_end == date(2024, 9, 28)
    assert answer.passages
    assert (
        load_report(HISTORY_PATH, saved.report_id).model_dump_json()
        == original.model_dump_json()
    )
    reopened.button(key="save_report").click().run()
    assert len(list_reports(HISTORY_PATH)) == 2


def test_saved_reports_can_open_entries_saved_at_the_same_time(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    app = AppTest.from_file(APP_PATH, default_timeout=15).run()
    app.selectbox(key="workflow").set_value("Financial brief").run()
    submit_research(app)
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
