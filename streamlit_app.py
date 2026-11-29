import os
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import streamlit as st
from pydantic import ValidationError

from malamo.comparison import compare_filings
from malamo.evidence import (
    FilingAnswer,
    FilingComparison,
    FinancialReport,
    Investigation,
    Mode,
    Report,
)
from malamo.financials import METRIC_LABELS
from malamo.gemini import DEFAULT_MODEL
from malamo.investigation import investigate
from malamo.questions import answer_question
from malamo.report import (
    render_comparison,
    render_filing_answer,
    render_investigation,
    render_markdown,
)
from malamo.report_history import (
    ReportHistoryError,
    list_reports,
    load_report,
    save_report,
)
from malamo.research import research
from malamo.sec import (
    TICKERS_URL,
    FixtureSecSource,
    SecError,
    find_company,
    open_source,
)
from malamo.synthesis import add_gemini_synthesis

FIXTURES = Path(__file__).resolve().parent / "tests" / "fixtures" / "sec"
HISTORY = Path("reports/history.sqlite")
WORKFLOWS = ("Financial brief", "Filing question", "Compare filings", "Investigation")
REPORT_LABELS = dict(
    zip((FinancialReport, FilingAnswer, FilingComparison, Investigation), WORKFLOWS)
)
HISTORY_LABELS = dict(zip(("research", "ask", "compare", "investigate"), WORKFLOWS))
FINANCIAL_METRICS = ("revenue", "operating_cash_flow", "free_cash_flow")
STATUS = {"complete": "green", "partial": "orange", "failed": "red"}
STYLES = """
<style>
    [data-testid="stMainBlockContainer"] { max-width: 1120px; padding-top: 3rem; }
    [data-testid="stSidebar"] { border-right: 1px solid #DCE6E1; }
    [data-testid="stSidebarContent"] [data-testid="stHeading"] h2 {
        font-family: Georgia, serif;
        font-weight: 500;
        letter-spacing: -.06em;
        font-size: 2.3rem;
    }
    h1 {
        font-family: Georgia, serif;
        letter-spacing: -.045em;
        font-weight: 500;
    }
    [data-testid="stMetric"] {
        background: #fff;
        border: 1px solid #DCE6E1;
        border-radius: .65rem;
        padding: .85rem 1rem;
    }
    [data-testid="stMetricValue"] { font-variant-numeric: tabular-nums; }
    [data-testid="stTabs"] { margin-top: 1rem; }
    @media (max-width: 640px) {
        [data-testid="stMainBlockContainer"] { padding-top: 2rem; }
    }
</style>
"""


def run_report(
    workflow: str,
    company: str,
    question: str,
    mode: Mode,
    as_of: date,
    *,
    use_gemini: bool = False,
) -> Report:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip() if use_gemini else ""
    model = (
        (os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_MODEL)
        if api_key
        else None
    )

    with open_source(mode, FIXTURES) as source:
        if workflow == "Financial brief":
            index = source.get(TICKERS_URL)
            try:
                ticker, cik = find_company(index, company)
            except ValidationError as exc:
                raise SecError("The SEC ticker index has invalid values.") from exc
            report = research(ticker, source, as_of, mode, cik=cik)
            report.sources.insert(0, index.source)
            return report
        if workflow == "Compare filings":
            return compare_filings(company, question, source, as_of, mode)
        if workflow == "Investigation":
            return investigate(
                company, question, source, as_of, mode, model=model, api_key=api_key
            )

        answer = answer_question(company, question, source, as_of, mode)
        if model:
            add_gemini_synthesis(answer, api_key, model)
        return answer


def show_financials(report: FinancialReport) -> None:
    latest = report.fiscal_years[-1]
    st.caption(f"Fiscal year ended {latest.end:%b %d, %Y}")
    for column, key in zip(st.columns(3), FINANCIAL_METRICS, strict=True):
        value = latest.metrics[key].value
        column.metric(
            METRIC_LABELS[key],
            f"${value / 1_000_000_000:,.2f}B" if value is not None else "N/A",
        )

    with st.container(border=True):
        metric = st.selectbox(
            "Annual trend",
            FINANCIAL_METRICS,
            format_func=METRIC_LABELS.__getitem__,
            key="trend_metric",
        )
        series = [
            {
                "Fiscal year end": year.end.isoformat(),
                "USD billions": float(value) / 1e9,
            }
            for year in report.fiscal_years
            if (value := year.metrics[metric].value) is not None
        ]
        if series:
            st.line_chart(
                series, x="Fiscal year end", y="USD billions", color="#137565"
            )
        else:
            st.info(f"No annual {METRIC_LABELS[metric].lower()} values were available.")


def show_report(report: Report, *, can_save: bool = False) -> None:
    label = REPORT_LABELS[type(report)]
    source = "SEC snapshot" if report.mode == "offline" else "Live SEC"
    st.caption(f"{label}  ·  {source}  ·  Filings through {report.as_of:%b %d, %Y}")
    if report.issuer:
        st.header(report.issuer.name)
        st.caption(f"{report.issuer.ticker}  ·  SEC CIK {report.issuer.cik:010d}")
    elif isinstance(report, FinancialReport):
        st.header(report.ticker)
    else:
        st.header(report.company_query)
    st.badge(report.status.capitalize(), color=STATUS[report.status])
    if can_save and st.button(
        "Save report", icon=":material/bookmark_add:", key="save_report"
    ):
        try:
            save_report(HISTORY, report)
        except ReportHistoryError as exc:
            st.error(str(exc))
        else:
            st.success("Saved to local report history.")

    if isinstance(report, FinancialReport):
        markdown = render_markdown(report)
        if report.fiscal_years:
            show_financials(report)
    elif isinstance(report, FilingAnswer):
        markdown = render_filing_answer(report)
    elif isinstance(report, FilingComparison):
        markdown = render_comparison(report)
    else:
        markdown = render_investigation(report)

    details, evidence = st.tabs(("Report", "Source documents"))
    with details:
        st.markdown(markdown.partition("\n")[2].strip())
        issuer = report.issuer.ticker.lower() if report.issuer else "malamo"
        filename = f"{issuer}-{label.lower().replace(' ', '-')}-{report.as_of}"
        markdown_column, json_column = st.columns(2)
        markdown_column.download_button(
            "Download Markdown",
            markdown,
            f"{filename}.md",
            "text/markdown",
            on_click="ignore",
        )
        json_column.download_button(
            "Download JSON",
            report.model_dump_json(indent=2),
            f"{filename}.json",
            "application/json",
            on_click="ignore",
        )
    with evidence:
        for record in report.sources:
            path = urlsplit(record.url).path
            if record.url == TICKERS_URL:
                label = "SEC company ticker index"
            elif path.startswith("/submissions/"):
                label = "Issuer submissions"
            elif path.startswith("/api/xbrl/companyfacts/"):
                label = "Company Facts"
            else:
                label = path.rsplit("/", 1)[-1]
            with st.container(border=True):
                st.link_button(label, record.url, icon=":material/open_in_new:")
                st.caption(f"Retrieved {record.retrieved_at:%Y-%m-%d %H:%M UTC}")
                with st.expander("SHA-256 checksum"):
                    st.code(record.sha256, language=None)
        if not report.sources:
            st.info("This run retrieved no source documents.")


def show_history() -> None:
    st.title("Saved reports")
    try:
        entries = list_reports(HISTORY)
        if not entries:
            st.info("Use Save report on a research result to find it here later.")
            return

        labels = {}
        displayed_labels = set()
        for entry in entries:
            label = (
                f"{entry.company} · {HISTORY_LABELS[entry.kind]}"
                f" · {entry.saved_at:%b %d, %H:%M:%S} UTC"
            )
            if entry.question:
                question = " ".join(entry.question.split())
                label += f" · {question[:56]}{'…' if len(question) > 56 else ''}"
            if label in displayed_labels:
                label += f" · {entry.report_id}"
            displayed_labels.add(label)
            labels[entry.report_id] = label

        report_id = st.selectbox(
            "Open a report", labels, format_func=labels.__getitem__, key="saved_report"
        )
        selected = next(entry for entry in entries if entry.report_id == report_id)
        report = load_report(HISTORY, selected.report_id)
    except ReportHistoryError as exc:
        st.error(str(exc))
    else:
        st.caption(f"Saved {selected.saved_at:%b %d, %Y at %H:%M UTC}")
        show_report(report)


def show_research() -> None:
    st.title("Research workspace")
    st.caption("U.S. company research from SEC filings")
    try:
        snapshot_date = FixtureSecSource(FIXTURES).manifest.as_of
    except SecError as exc:
        st.error(str(exc))
        return

    with st.sidebar:
        st.header("MALAMO")
        workflow = st.selectbox("Research type", WORKFLOWS, key="workflow")
        mode: Mode = st.radio(
            "Data source",
            ("offline", "live"),
            format_func={"offline": "Offline snapshot", "live": "Live SEC"}.__getitem__,
            key="source",
        )
        max_date = snapshot_date if mode == "offline" else date.today()
        with st.form("research"):
            company = st.text_input("Company or ticker", "MSFT", max_chars=160).strip()
            question = ""
            if workflow != "Financial brief":
                question = st.text_area(
                    "Filing question",
                    placeholder="What are the main supply risks?",
                    max_chars=600,
                ).strip()
            as_of = st.date_input(
                "Include filings through",
                max_date,
                max_value=max_date,
                key=f"cutoff_{mode}",
            )
            use_gemini = False
            if mode == "live" and workflow in {"Filing question", "Investigation"}:
                has_key = bool(os.environ.get("GEMINI_API_KEY", "").strip())
                use_gemini = st.checkbox(
                    "Use Gemini",
                    disabled=not has_key,
                    help=(
                        "One request for this run. Sends filing excerpts for a question "
                        "or the company and question to plan an investigation."
                        if has_key
                        else "Set GEMINI_API_KEY and install the Gemini extra to enable this option."
                    ),
                )
            submitted = st.form_submit_button(
                "Run research", type="primary", width="stretch"
            )
        if mode == "offline":
            st.caption("Snapshot coverage includes Microsoft and Apple.")

    if submitted:
        if not company or (workflow != "Financial brief" and not question):
            st.error("Enter the company and any required filing question.")
        elif as_of is None:
            st.error("Choose a filing cutoff.")
        else:
            try:
                with st.spinner("Reviewing filings…"):
                    st.session_state.report = run_report(
                        workflow, company, question, mode, as_of, use_gemini=use_gemini
                    )
            except SecError as exc:
                st.error(str(exc))
    elif "report" not in st.session_state:
        try:
            st.session_state.report = run_report(
                "Financial brief", "MSFT", "", "offline", snapshot_date
            )
        except SecError as exc:
            st.error(str(exc))

    if "report" in st.session_state:
        show_report(st.session_state.report, can_save=True)


def main() -> None:
    st.set_page_config(page_title="MALAMO | Research", layout="wide")
    st.html(STYLES)
    workspace = st.radio(
        "Workspace",
        ("Research", "Saved reports"),
        horizontal=True,
        label_visibility="collapsed",
        key="workspace",
    )
    if workspace == "Saved reports":
        show_history()
    else:
        show_research()


if __name__ == "__main__":
    main()
