import re
from decimal import Decimal
from html import escape

from malamo.evidence import (
    Filing,
    FilingAnswer,
    FilingComparison,
    FilingPassage,
    FinancialReport,
    Investigation,
    Metric,
    Unit,
)
from malamo.filings import SECTION_LABELS
from malamo.financials import METRIC_LABELS


def _markdown_text(value: str) -> str:
    return re.sub(
        r"([\\\x60*_\[\]{}|])", r"\\\1", escape(" ".join(value.split()), quote=False)
    )


def _display_value(value: int | Decimal, unit: Unit) -> str:
    amount = Decimal(value)
    if unit == "percent":
        return f"{amount:,.2f}%"
    return f"{amount / 1_000_000:,.2f}"


def render_markdown(report: FinancialReport) -> str:
    title = report.ticker
    if report.issuer:
        title = f"{_markdown_text(report.issuer.name)} ({report.ticker})"
    output = [
        f"# {title} financial brief",
        "",
        f"**Status** {report.status.capitalize()} | **Filing cutoff** {report.as_of}"
        f" | **Run mode** {report.mode}",
    ]
    if report.issuer:
        output.append(f"**SEC issuer ID (CIK)** {report.issuer.cik:010d}")

    references = {}
    for item in report.evidence.values():
        accession = item.filing.accession
        if accession not in references:
            references[accession] = (f"F{len(references) + 1}", item.filing)

    def citations(ids: list[str]) -> str:
        accessions = dict.fromkeys(
            report.evidence[evidence_id].filing.accession for evidence_id in ids
        )
        return " ".join(f"[{references[accession][0]}]" for accession in accessions)

    def cell(metric: Metric) -> str:
        if metric.value is None:
            return "N/A"
        return f"{_display_value(metric.value, metric.unit)} {citations(metric.evidence_ids)}".rstrip()

    if report.fiscal_years:
        latest = report.fiscal_years[-1]
        summary = []
        for key, label in (
            ("revenue_growth", "Revenue growth"),
            ("operating_margin", "Operating margin"),
            ("free_cash_flow", "Free cash flow in USD millions"),
        ):
            metric = latest.metrics[key]
            if metric.value is not None:
                value = _display_value(metric.value, metric.unit)
                summary.append(
                    f"- {label} was **{value}** {citations(metric.evidence_ids)}."
                )
        if summary:
            output.extend(["", f"## Fiscal year ended {latest.end}", "", *summary])

        output.extend(
            [
                "",
                "## Annual financials",
                "",
                "Amounts are in USD millions. Columns show fiscal year end dates.",
                "",
                "| Metric | "
                + " | ".join(str(year.end) for year in report.fiscal_years)
                + " |",
                "| --- |" + " ---: |" * len(report.fiscal_years),
            ]
        )
        for key, label in METRIC_LABELS.items():
            metrics = [year.metrics.get(key) for year in report.fiscal_years]
            if not any(metric is not None for metric in metrics):
                continue
            values = " | ".join(
                cell(metric) if metric is not None else "N/A" for metric in metrics
            )
            output.append(f"| {label} | {values} |")
        output.extend(
            [
                "",
                "Revenue growth compares consecutive fiscal years. Operating margin shows what"
                " share of revenue remained after operating costs. Free cash flow here is operating"
                " cash flow less cash spent on property, plant, and equipment.",
            ]
        )

    notes = list(report.notes)
    for year in report.fiscal_years:
        for key, metric in year.metrics.items():
            if metric.note:
                alternatives = citations(metric.alternative_evidence_ids)
                notes.append(
                    f"{year.end} | {METRIC_LABELS[key]} | {metric.note} {alternatives}".rstrip()
                )
    if notes:
        output.extend(
            ["", "## Coverage and data notes", "", *(f"- {note}" for note in notes)]
        )
    if references:
        output.extend(["", "## SEC filings", ""])
        for label, filing in references.values():
            output.append(
                f"- [{label}] | {filing.form} filed {filing.filed_on} | {filing.accession}"
            )
        output.append("")
        output.extend(
            f"[{label}]: {filing.url}" for label, filing in references.values()
        )
    return "\n".join(output) + "\n"


def _filing_link(filing: Filing) -> str:
    return (
        f"[Form 10-K for the fiscal year ended {filing.period_end}]"
        f"(<{filing.url}>) | Filed {filing.filed_on}"
    )


def _passage_lines(passages: list[FilingPassage]) -> list[str]:
    lines = []
    for passage in passages:
        lines.extend(
            [
                f"**[{passage.id}] {SECTION_LABELS[passage.section]}**",
                "",
                f"> {_markdown_text(passage.text)}",
                "",
            ]
        )
    return lines


def render_filing_answer(answer: FilingAnswer) -> str:
    title = answer.issuer.name if answer.issuer else answer.company_query
    output = [
        f"# {_markdown_text(title)} filing research",
        "",
        f"**Question** {_markdown_text(answer.question)}",
        "",
        f"**Status** {answer.status.capitalize()} | **Filing cutoff** {answer.as_of}"
        f" | **Run mode** {answer.mode}",
    ]
    if answer.filing:
        output.extend(["", _filing_link(answer.filing)])

    if answer.claims:
        output.extend(["", "## Gemini summary", ""])
        for claim in answer.claims:
            output.append(f"- {_markdown_text(claim.text)} [{claim.evidence_id}]")
    if answer.passages:
        output.extend(
            ["", "## SEC filing excerpts", "", *_passage_lines(answer.passages)]
        )
    if answer.notes:
        output.extend(
            [
                "",
                "## Coverage and data notes",
                "",
                *(f"- {_markdown_text(note)}" for note in answer.notes),
            ]
        )
    if answer.passages:
        output.append("")
        output.extend(f"[{passage.id}]: <{passage.url}>" for passage in answer.passages)
    return "\n".join(output).rstrip() + "\n"


def render_comparison(report: FilingComparison) -> str:
    title = report.issuer.name if report.issuer else report.company_query
    output = [
        f"# {_markdown_text(title)} filing comparison",
        "",
        f"**Question** {_markdown_text(report.question)}",
        "",
        f"**Status** {report.status.capitalize()} | **Filing cutoff** {report.as_of}"
        f" | **Run mode** {report.mode}",
    ]

    repeated = [match for match in report.matches if match.kind == "repeated"]
    if repeated:
        output.extend(["", "## Wording found in both filings", ""])
        output.extend(
            f"- {_markdown_text(match.earlier_text)} [{match.earlier_id}] [{match.later_id}]"
            for match in repeated
        )

    similar = [match for match in report.matches if match.kind == "similar"]
    if similar:
        earlier, later = report.filings
        output.extend(["", "## Similar disclosures with different wording", ""])
        for match in similar:
            output.extend(
                [
                    f"- **{earlier.filing.period_end}** {_markdown_text(match.earlier_text)} [{match.earlier_id}]",
                    f"  - **{later.filing.period_end}** {_markdown_text(match.later_text)} [{match.later_id}]",
                ]
            )

    shown = {(match.earlier_id, match.earlier_text) for match in report.matches}
    shown.update((match.later_id, match.later_text) for match in report.matches)
    for review in report.filings:
        output.extend(
            [
                "",
                f"## {review.filing.period_end} filing",
                "",
                _filing_link(review.filing),
                "",
            ]
        )
        if review.note:
            output.append(_markdown_text(review.note))
        output.extend(
            _passage_lines(
                [
                    passage
                    for passage in review.passages
                    if (passage.id, passage.text) not in shown
                ]
            )
        )

    if report.notes:
        output.extend(
            [
                "",
                "## Coverage notes",
                "",
                *(f"- {_markdown_text(note)}" for note in report.notes),
            ]
        )
    output.append("")
    output.extend(
        f"[{passage.id}]: <{passage.url}>"
        for review in report.filings
        for passage in review.passages
    )
    return "\n".join(output).rstrip() + "\n"


def _financial_links(evidence: dict, evidence_ids: list[str]) -> str:
    filings = dict.fromkeys(
        item.statement_url or item.filing.url
        for item in (evidence.get(evidence_id) for evidence_id in evidence_ids)
        if item is not None
    )
    return " ".join(f"[10-K](<{url}>)" for url in filings)


_FINDING_TITLES = {
    "reported_fact": "Reported facts",
    "calculation": "Calculations (computed by MALAMO)",
    "filing_statement": "From the filing",
    "management_explanation": "Management's explanation",
    "interpretation": "Interpretation",
}


def _render_agent(report: Investigation) -> list[str]:
    agent = report.agent
    assert agent is not None
    evidence = {record.id: record for record in agent.evidence}
    output = []
    if agent.summary:
        output.extend(
            [
                "",
                "## Summary",
                "",
                _markdown_text(agent.summary),
                "",
                "_Written by Gemini from the validated findings below; every figure "
                "in it was checked against them._",
            ]
        )
    output.extend(["", "## Findings", ""])
    if not agent.findings:
        output.append("- No supported findings.")
    for kind, title in _FINDING_TITLES.items():
        findings = [f for f in agent.findings if f.kind == kind]
        if not findings:
            continue
        output.extend(["", f"### {title}", ""])
        for finding in findings:
            refs = []
            for evidence_id in finding.evidence_ids:
                record = evidence[evidence_id]
                if record.kind == "calculation":
                    refs.append(f"`{evidence_id}` = {record.formula}")
                elif record.source_url:
                    refs.append(f"[`{evidence_id}`](<{record.source_url}>)")
                else:
                    refs.append(f"`{evidence_id}`")
            output.append(f"- {_markdown_text(finding.text)} ({'; '.join(refs)})")
            if finding.quote:
                output.append(f"  > {_markdown_text(finding.quote)}")
            if finding.kind not in {"reported_fact", "calculation"}:
                # Facts and calculations are already rendered from the records.
                output.extend(
                    f"  - Verified: {_markdown_text(line)}" for line in finding.verified
                )
    if agent.parts:
        output.extend(["", "### Question coverage", ""])
        output.extend(
            f"- {_markdown_text(part.part)}: {part.status}"
            + (" (from the question)" if part.origin == "question" else "")
            + (f". {_markdown_text(part.detail)}" if part.detail else "")
            for part in agent.parts
        )
    if agent.unknowns:
        output.extend(["", "### Unknowns", ""])
        output.extend(f"- {_markdown_text(item)}" for item in agent.unknowns)
    if agent.limitations:
        output.extend(["", "### Limitations", ""])
        output.extend(f"- {_markdown_text(item)}" for item in agent.limitations)
    if agent.follow_up_questions:
        output.extend(["", "### Suggested follow-up questions", ""])
        output.extend(f"- {_markdown_text(q)}" for q in agent.follow_up_questions)
    usage = agent.usage
    stop = (agent.stop_reason or agent.phase).replace("_", " ")
    collection = (agent.collection_stop or "").replace("_", " ")
    output.extend(
        [
            "",
            "## Investigation trace",
            "",
            f"- Run ID: `{agent.run_id}` ({agent.workflow_version}, {agent.prompt_version}).",
            f"- Stopped: {stop}"
            + (f"; collection ended by {collection}." if collection else "."),
            f"- Generation attempts: {usage.generation_attempts} of "
            f"{usage.generation_attempt_limit}"
            + (
                f" ({usage.generation_attempts_unknown} with unknown outcome)"
                if usage.generation_attempts_unknown
                else ""
            )
            + f"; tool invocations: {usage.tool_invocations} of "
            f"{usage.tool_invocation_limit}; time: {usage.time_used_ms / 1000:,.1f} s of "
            f"{usage.time_limit_ms / 1000:,.0f} s; SEC reads: {usage.sec_reads}"
            + (
                f" ({usage.sec_requests} upstream requests)."
                if usage.sec_requests is not None
                else "."
            ),
        ]
    )
    for action in agent.actions:
        new = len(action.new_evidence_ids)
        output.append(
            f"- {action.action_id} **{action.tool}** ({action.outcome}, {new} new "
            f"evidence{_RETRIEVAL_LABELS.get(action.retrieval or '', '')}) | "
            f"{_markdown_text(action.purpose)}"
        )
    return output


_RETRIEVAL_LABELS = {
    "hybrid": ", hybrid search",
    "keyword_fallback": ", keyword search only (semantic search unavailable)",
}


def render_investigation(report: Investigation) -> str:
    title = report.issuer.name if report.issuer else report.company_query
    output = [
        f"# {_markdown_text(title)} investigation",
        "",
        f"**Question** {_markdown_text(report.question)}",
        "",
        f"**Status** {report.status.capitalize()} | **Filing cutoff** {report.as_of}"
        f" | **Run mode** {report.mode}",
    ]
    if report.execution_status:
        output.append(
            f"**Execution** {report.execution_status.replace('_', ' ').capitalize()}"
        )
    if report.agent is not None:
        if earlier := report.agent.earlier_research:
            output.extend(["", f"**Follow-up to** {_markdown_text(earlier.question)}"])
        if not report.agent.findings:
            output.extend(
                [
                    "",
                    "**No supported findings** The evidence gathered in this run "
                    "does not support an answer to the question.",
                ]
            )
    if stop := report.interruption:
        retry = " Retry when Gemini is available." if stop.retryable else ""
        output.extend(
            [
                "",
                f"**Interrupted at {stop.stage}** {_markdown_text(stop.reason)}{retry}",
            ]
        )
    if report.agent is not None:
        output.extend(_render_agent(report))
    if report.results:
        planner = {
            "gemini": "Gemini",
            "agent": "the Gemini research agent",
        }.get(report.planner, "Local rules")
        output.extend(["", f"## Research tools chosen by {planner}", ""])
        for index, step in enumerate(report.results, start=1):
            output.append(
                f"{index}. **{step.tool}** ({step.result.status}) | {_markdown_text(step.focus)}"
            )
    if trace := report.planning_trace:
        output.extend(
            [
                "",
                "## Run details",
                "",
                f"- Planning took {trace.elapsed_ms:,.3f} ms.",
                f"- Planning requests sent to Gemini: {int(trace.attempted)}.",
            ]
        )
        if trace.requested_model:
            output.append(
                f"- Model requested: {_markdown_text(trace.requested_model)}."
            )
        if trace.estimated_cost_usd is not None:
            output.append(
                f"- Estimated planning cost: USD {trace.estimated_cost_usd:f}."
            )
        else:
            output.append("- Estimated planning cost unavailable.")
        if report.planning_usage and report.planning_usage.total_tokens is not None:
            output.append(
                f"- Reported model tokens: {report.planning_usage.total_tokens:,}."
            )
        if trace.fallback_reason:
            output.append(f"- Fallback: {_markdown_text(trace.fallback_reason)}")
        for step in report.results:
            if step.elapsed_ms is not None:
                output.append(
                    f"- {step.tool} took {step.elapsed_ms:,.3f} ms ({step.result.status})."
                )
        if synthesis := report.synthesis:
            outcome = synthesis.outcome.replace("_", " ")
            output.append(f"- Summary took {synthesis.elapsed_ms:,.3f} ms ({outcome}).")
            if synthesis.request_attempts is not None:
                output.append(f"- Summary requests: {synthesis.request_attempts}.")
            if synthesis.usage and synthesis.usage.total_tokens is not None:
                output.append(
                    f"- Reported summary tokens: {synthesis.usage.total_tokens:,}."
                )
            if synthesis.estimated_cost_usd is not None:
                description = (
                    "Estimated cost for the reported summary tokens"
                    if (synthesis.request_attempts or 0) > 1
                    else "Estimated summary cost"
                )
                output.append(f"- {description}: USD {synthesis.estimated_cost_usd:f}.")
            else:
                output.append("- Estimated summary cost unavailable.")
    if report.synthesis and report.synthesis.claims:
        output.extend(["", "## Gemini summary", ""])
        for claim in report.synthesis.claims:
            label = (
                f"10-K for year ended {claim.period_end}"
                if claim.period_end
                else "SEC filing"
            )
            output.append(f"- {_markdown_text(claim.text)} [{label}](<{claim.url}>)")
    explanations = {item.metric: item for item in report.metric_explanations}
    # An investigation can retrieve annual financials more than once (for
    # different fiscal years). Its metric changes may cite records from any of
    # those results, so they are rendered once, against all of them.
    financial_evidence = {
        evidence_id: record
        for step in report.results
        if isinstance(step.result, FinancialReport)
        for evidence_id, record in step.result.evidence.items()
    }
    changes_rendered = False
    for step in report.results:
        result = step.result
        if isinstance(result, FinancialReport) and report.metric_changes:
            if changes_rendered:
                output.extend(f"- {_markdown_text(note)}" for note in result.notes)
                continue
            changes_rendered = True
            title = "Answer" if explanations else "Changes in financial figures"
            output.extend(["", f"## {title}", ""])
            for change in report.metric_changes:
                before = _display_value(change.earlier_value, change.unit)
                after = _display_value(change.later_value, change.unit)
                delta = Decimal(change.absolute_change)
                if change.unit == "USD":
                    units = " million USD"
                    delta_text = f"{delta / 1_000_000:+,.2f} million USD"
                    if change.percent_change is not None:
                        delta_text += f", {change.percent_change:+,.2f}%"
                else:
                    units = ""
                    delta_text = f"{delta:+,.2f} percentage points"
                output.extend(
                    [
                        f"- **{METRIC_LABELS[change.metric]}** {before}{units} for {change.earlier_end} "
                        f"{_financial_links(financial_evidence, change.earlier_evidence_ids)}",
                        f"  to {after}{units} for {change.later_end} "
                        f"{_financial_links(financial_evidence, change.later_evidence_ids)}",
                        f"  ({delta_text}).",
                    ]
                )
                if explanation := explanations.get(change.metric):
                    output.extend(
                        [
                            "",
                            f"> {_markdown_text(explanation.quote)}",
                            "",
                            f"Management’s explanation. [10-K](<{explanation.url}>)",
                            "",
                        ]
                    )
            output.extend(f"- {_markdown_text(note)}" for note in result.notes)
            continue
        if isinstance(result, FinancialReport):
            detail = render_markdown(result)
        elif isinstance(result, FilingComparison):
            detail = render_comparison(result)
        else:
            detail = render_filing_answer(result)
        output.append("")
        output.extend(
            f"#{line}" if line.startswith("#") else line for line in detail.splitlines()
        )
    if report.notes:
        output.extend(
            [
                "",
                "## Coverage notes",
                "",
                *(f"- {_markdown_text(note)}" for note in report.notes),
            ]
        )
    return "\n".join(output).rstrip() + "\n"
