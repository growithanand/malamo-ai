import os
from collections.abc import Callable
from datetime import date
from decimal import Decimal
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
    InvestigationProgress,
    Mode,
    Observation,
    Report,
    ResearchPlan,
)
from malamo.financials import METRIC_LABELS, REPORTED_CONCEPTS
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
TOOL_LABELS = {
    "research": "Review annual financials",
    "ask": "Find relevant filing excerpts",
    "compare": "Compare annual filings",
}
EXAMPLE_QUESTION = (
    "How did Microsoft's operating cash flow change, "
    "and what did management report about it?"
)
FINANCIAL_METRICS = ("revenue", "operating_cash_flow", "free_cash_flow")
CONCEPT_LABELS = {
    concept: METRIC_LABELS[metric]
    for metric, concepts in REPORTED_CONCEPTS.items()
    if metric != "net_sales"
    for concept in concepts
}
STATUS = {"complete": "green", "partial": "orange", "failed": "red"}
STYLES = """
<style>
    [data-testid="stMainBlockContainer"] { max-width: 1260px; padding-top: 4.6rem; }
    [data-testid="stSidebarContent"] { padding-top: 2.3rem; }
    .malamo-brand {
        align-items: center;
        display: flex;
        gap: 12px;
        color: #F3F6EF;
        font-size: 1.05rem;
        font-weight: 680;
        letter-spacing: .17em;
        margin: 0 0 1.6rem;
    }
    .malamo-brand-mark {
        display: grid;
        place-items: center;
        width: 34px;
        height: 34px;
        border-radius: 8px;
        background: #CEE88F;
        color: #172F26;
        font: 600 1.35rem Georgia, serif;
    }
    .malamo-intro {
        padding: clamp(1.65rem, 5vw, 3.4rem);
        border-radius: 18px;
        background: radial-gradient(ellipse at 94% -15%, #3D7056 0%, transparent 63%),
                    linear-gradient(117deg, #172F26, #244A38);
        color: #FFFDF5;
    }
    .malamo-intro h1 {
        margin: 0;
        padding: 0;
        color: #FFFDF5;
        font: 500 clamp(2.4rem, 4.9vw, 4.5rem)/1.04 Georgia, serif;
        letter-spacing: -.055em;
    }
    .malamo-intro p {
        max-width: 38rem;
        color: #DCEBDD;
        font-size: 1rem;
        margin: 1rem 0 0;
    }
    .st-key-composer [data-testid="stVerticalBlockBorderWrapper"],
    .st-key-activity [data-testid="stVerticalBlockBorderWrapper"] {
        border-color: #DCE2D7;
    }
    .st-key-composer, .st-key-activity {
        background: #FFFDF9;
        border-radius: 14px;
    }
    .st-key-activity [data-testid="stText"] { overflow-wrap: anywhere; white-space: pre-wrap; }
    [data-testid="stMetric"] {
        background: #FFFDF9;
        border: 1px solid #DCE2D7;
        border-radius: .65rem;
        padding: .85rem 1rem;
    }
    [data-testid="stMetricValue"] { font-variant-numeric: tabular-nums; }
    [data-testid="stTabs"] { margin-top: 1rem; }
    @media (max-width: 640px) {
        .malamo-intro { border-radius: 12px; }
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
    on_progress: Callable[[InvestigationProgress], None] | None = None,
) -> Report:
    use_gemini = use_gemini or (workflow == "Investigation" and mode == "live")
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
                company,
                question,
                source,
                as_of,
                mode,
                model=model,
                api_key=api_key,
                on_progress=on_progress,
            )

        answer = answer_question(company, question, source, as_of, mode)
        if model:
            add_gemini_synthesis(answer, api_key, model)
        return answer


def show_activity(
    report: Report | None = None,
    *,
    plan: ResearchPlan | None = None,
    running: bool = False,
) -> None:
    if running and report is None:
        st.badge("Planning", color="blue")
        st.caption("Resolving the issuer and choosing research tools.")
        return
    if report is None:
        st.badge("Ready", color="gray")
        st.caption("An investigation chooses up to two tools.")
        st.markdown("\n".join(f"- {label}" for label in TOOL_LABELS.values()))
        return

    if isinstance(report, Investigation):
        steps = plan.steps if plan is not None else report.results
        if steps:
            st.caption(
                "Gemini planner" if report.planner == "gemini" else "Local planner"
            )
        for index, step in enumerate(steps):
            if index < len(report.results):
                status = report.results[index].result.status
                label, color = status.capitalize(), STATUS[status]
            elif index == len(report.results):
                label, color = "Running", "blue"
            else:
                label, color = "Queued", "gray"
            with st.container(border=True):
                st.markdown(f"**{TOOL_LABELS[step.tool]}**")
                st.text(step.focus)
                st.badge(label, color=color)
        if running:
            return

    count = len({record.url for record in report.sources})
    st.caption(f"{count} SEC source document{'s' if count != 1 else ''}")
    st.badge(report.status.capitalize(), color=STATUS[report.status])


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


def show_observation(observation: Observation, label: str | None = None) -> None:
    filing = observation.filing
    title = label or CONCEPT_LABELS.get(observation.concept, "SEC fact")
    with st.container(border=True):
        st.markdown(f"**{title}** · USD {Decimal(observation.original_value):,f}")
        st.caption(
            f"Fiscal period {observation.period_start} to {observation.period_end}"
        )
        if observation.original_value != observation.normalized_value:
            st.caption(f"Used as USD {Decimal(observation.normalized_value):,f}")
        st.code(observation.concept, language=None)
        st.markdown(
            f"[{filing.form} filed {filing.filed_on}](<{observation.statement_url or filing.url}>)"
            f" · [SEC Company Facts](<{observation.source.url}>)"
        )


def show_metric_evidence(report: FinancialReport) -> None:
    years = {year.end: year for year in reversed(report.fiscal_years)}
    year_column, metric_column = st.columns(2)
    year_end = year_column.selectbox(
        "Fiscal year ended", tuple(years), format_func=date.isoformat, key="trace_year"
    )
    metrics = years[year_end].metrics
    key = metric_column.selectbox(
        "Metric",
        tuple(metrics),
        format_func=METRIC_LABELS.__getitem__,
        key="trace_metric",
    )
    metric = metrics[key]
    if metric.value is None:
        st.markdown("**Figure unavailable**")
    else:
        amount = f"{Decimal(metric.value):,f}"
        value = f"{amount}%" if metric.unit == "percent" else f"USD {amount}"
        st.markdown(f"**{value}**")
    if metric.formula:
        st.code(metric.formula, language=None)
    if metric.note:
        st.info(metric.note)
    if metric.evidence_ids:
        st.markdown("**Calculation inputs**" if metric.formula else "**Reported fact**")
        label = None if metric.formula else METRIC_LABELS[key]
        for observation_id in dict.fromkeys(metric.evidence_ids):
            show_observation(report.evidence[observation_id], label)
    if metric.alternative_evidence_ids:
        with st.expander("Other figures in eligible filings"):
            for observation_id in metric.alternative_evidence_ids:
                show_observation(report.evidence[observation_id], METRIC_LABELS[key])


def show_follow_up(report: Report, source_label: str) -> None:
    issuer = report.issuer
    if issuer is None:
        return

    with st.expander("Ask a follow-up", icon=":material/question_answer:"):
        st.caption(f"{issuer.ticker} · {source_label} · Filings through {report.as_of}")
        with st.form(
            f"follow_up_{issuer.cik}_{report.mode}_{report.as_of}", clear_on_submit=True
        ):
            question = st.text_area(
                "Follow-up question",
                placeholder="What risks does the company describe?",
                max_chars=600,
            ).strip()
            submitted = st.form_submit_button("Search filings", type="primary")
        if not submitted:
            return
        if not question:
            st.error("Enter a question about the company's filings.")
            return

        try:
            with (
                st.spinner("Searching filings…"),
                open_source(report.mode, FIXTURES) as source,
            ):
                if (
                    isinstance(source, FixtureSecSource)
                    and report.as_of > source.manifest.as_of
                ):
                    raise SecError(
                        f"The offline snapshot runs through {source.manifest.as_of}."
                    )
                answer = answer_question(
                    issuer.ticker,
                    question,
                    source,
                    report.as_of,
                    report.mode,
                    cik=issuer.cik,
                )
        except SecError as exc:
            st.error(str(exc))
        else:
            st.session_state.follow_up_result = answer
            st.rerun()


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
    if isinstance(report, Investigation) and report.interruption:
        stop = report.interruption
        st.warning(f"Interrupted at {stop.stage}. {stop.reason}")
    if can_save and st.button(
        "Save report", icon=":material/bookmark_add:", key="save_report"
    ):
        try:
            save_report(HISTORY, report)
        except ReportHistoryError as exc:
            st.error(str(exc))
        else:
            st.success("Saved to local report history.")
    show_follow_up(report, source)

    financial = None
    if isinstance(report, FinancialReport):
        financial = report
        markdown = render_markdown(report)
        if report.fiscal_years:
            show_financials(report)
    elif isinstance(report, FilingAnswer):
        markdown = render_filing_answer(report)
    elif isinstance(report, FilingComparison):
        markdown = render_comparison(report)
    else:
        markdown = render_investigation(report)
        for change in report.metric_changes:
            if change.unit == "USD":
                latest = f"USD {Decimal(change.later_value) / 1_000_000_000:,.2f}B"
                delta = f"{Decimal(change.absolute_change) / 1_000_000_000:+,.2f}B USD"
            else:
                latest = f"{change.later_value:,.2f}%"
                delta = f"{change.absolute_change:+,.2f} pp"
            st.metric(
                f"{METRIC_LABELS[change.metric]} · FY ended {change.later_end}",
                latest,
                f"{delta} vs {change.earlier_end}",
            )
        financial = next(
            (
                step.result
                for step in report.results
                if isinstance(step.result, FinancialReport)
            ),
            None,
        )

    has_figures = financial is not None and bool(financial.fiscal_years)
    tab_names = ["Report", "Source documents"]
    if has_figures:
        tab_names.insert(1, "Trace figures")
    details, *trace, evidence = st.tabs(tab_names)

    if trace:
        with trace[0]:
            show_metric_evidence(financial)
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
        if isinstance(report, Investigation):
            findings, activity = st.columns((2.15, 1), gap="medium")
            with activity, st.container(border=True, key="activity"):
                st.subheader("Research activity")
                show_activity(report)
            with findings:
                show_report(report)
        else:
            show_report(report)


def show_research() -> None:
    st.html(
        '<header class="malamo-intro">'
        "<h1>Investigate a company</h1>"
        "<p>Ask a question about a U.S. public company. Follow the research from the tool plan to the SEC evidence.</p>"
        "</header>"
    )
    try:
        snapshot_date = FixtureSecSource(FIXTURES).manifest.as_of
    except SecError as exc:
        st.error(str(exc))
        return

    composer, activity_column = st.columns((2.15, 1), gap="medium")
    with composer, st.container(border=True, key="composer"):
        st.subheader("New research")
        controls, data = st.columns(2)
        workflow = controls.selectbox(
            "Research type",
            ("Investigation", "Financial brief", "Filing question", "Compare filings"),
            key="workflow",
        )
        mode: Mode = data.radio(
            "Data source",
            ("offline", "live"),
            format_func={"offline": "Offline snapshot", "live": "Live SEC"}.__getitem__,
            horizontal=True,
            key="source",
        )
        max_date = snapshot_date if mode == "offline" else date.today()
        with st.form("research", border=False):
            company_column, cutoff_column = st.columns(2)
            company = company_column.text_input(
                "Company or ticker", "MSFT", max_chars=160
            ).strip()
            as_of = cutoff_column.date_input(
                "Include filings through",
                max_date,
                max_value=max_date,
                key=f"cutoff_{mode}",
            )
            question = ""
            if workflow != "Financial brief":
                question = st.text_area(
                    "Research question",
                    placeholder="How did operating cash flow change, and what did management report about it?",
                    max_chars=600,
                ).strip()
            use_gemini = False
            if mode == "live" and workflow == "Investigation":
                st.caption("Live investigations require Gemini.")
            if mode == "live" and workflow == "Filing question":
                has_key = bool(os.environ.get("GEMINI_API_KEY", "").strip())
                use_gemini = st.checkbox(
                    "Use Gemini",
                    disabled=not has_key,
                    help=(
                        "Sends filing excerpts for a Gemini answer."
                        if has_key
                        else "Set GEMINI_API_KEY and install the Gemini extra to enable this option."
                    ),
                )
            submitted = st.form_submit_button(
                "Run investigation" if workflow == "Investigation" else "Run research",
                type="primary",
                width="stretch",
            )
        if mode == "offline":
            st.caption("Snapshot coverage includes Microsoft and Apple.")
        example = st.button("Run Microsoft example", icon=":material/play_arrow:")

    with activity_column, st.container(border=True, key="activity"):
        st.subheader("Research activity")
        activity = st.empty()

    def update_activity(progress: InvestigationProgress) -> None:
        with activity.container():
            show_activity(progress.report, plan=progress.plan, running=True)

    if example:
        workflow, company, question = "Investigation", "MSFT", EXAMPLE_QUESTION
        mode, as_of, use_gemini = "offline", snapshot_date, False

    if submitted or example:
        if not company or (workflow != "Financial brief" and not question):
            st.error("Enter the company and any required filing question.")
        elif as_of is None:
            st.error("Choose a filing cutoff.")
        else:
            try:
                with activity.container():
                    if workflow == "Investigation":
                        show_activity(running=True)
                    else:
                        st.badge("Running", color="blue")
                        st.caption("Reviewing SEC filings.")
                with st.spinner("Reviewing filings…"):
                    st.session_state.report = run_report(
                        workflow,
                        company,
                        question,
                        mode,
                        as_of,
                        use_gemini=use_gemini,
                        on_progress=update_activity,
                    )
            except SecError as exc:
                st.error(str(exc))

    report = st.session_state.get("report")
    with activity.container():
        show_activity(report)
        if report is not None:
            st.markdown("[View findings](#findings)")
    if report is not None:
        st.divider()
        st.header("Findings", anchor="findings")
        show_report(report, can_save=True)


def main() -> None:
    st.set_page_config(page_title="MALAMO | Research", layout="wide")
    st.html(STYLES)
    if (follow_up := st.session_state.pop("follow_up_result", None)) is not None:
        st.session_state.report = follow_up
        st.session_state.workspace = "Research"
    with st.sidebar:
        st.html(
            '<div class="malamo-brand">'
            '<span class="malamo-brand-mark" aria-hidden="true">M</span>'
            "<span>MALAMO</span>"
            "</div>"
        )
        workspace = st.radio(
            "Workspace",
            ("Research", "Saved reports"),
            key="workspace",
        )
    if workspace == "Saved reports":
        show_history()
    else:
        show_research()


if __name__ == "__main__":
    main()
