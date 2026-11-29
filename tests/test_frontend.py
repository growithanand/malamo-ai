from pathlib import Path

import pytest

from malamo.evidence import (
    FilingAnswer,
    FilingComparison,
    FinancialReport,
    Investigation,
)

AppTest = pytest.importorskip("streamlit.testing.v1").AppTest
APP_PATH = Path(__file__).resolve().parents[1] / "streamlit_app.py"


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


@pytest.mark.parametrize(
    ("workflow", "question", "report_type"),
    [
        ("Financial brief", "", FinancialReport),
        ("Filing question", "What does Apple sell?", FilingAnswer),
        ("Compare filings", "How did component supply risks change?", FilingComparison),
        ("Investigation", "What does Apple sell?", Investigation),
    ],
)
def test_submit_research_in_browser_form(workflow, question, report_type):
    app = AppTest.from_file(APP_PATH, default_timeout=15).run()
    app.selectbox(key="workflow").set_value(workflow).run()
    app.text_input[0].set_value("Apple")
    if question:
        app.text_area[0].set_value(question)
    app.button[0].click().run()

    assert not app.exception
    assert not app.error
    report = app.session_state.report
    assert isinstance(report, report_type)
    assert report.issuer.ticker == "AAPL"
    assert report.status == "complete"
    assert report.sources
