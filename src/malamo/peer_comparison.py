"""Compare two companies' investigations in Python, without a model or network."""

import re
from datetime import date
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from malamo.agent_requirements import METRIC_LABELS, name_pattern
from malamo.evidence import FinancialReport, FiscalYear, Investigation, Status
from malamo.published_text import text_issue
from malamo.report import markdown_text

# Fiscal years compare when they end within half a year of each other.
MAX_PERIOD_GAP_DAYS = 183
# Size-independent measures that MALAMO's financial brief does not include.
RATIOS = {
    "cash_conversion": ("operating_cash_flow", "net_income"),
    "capital_expenditure_share": ("capital_expenditure", "operating_cash_flow"),
}
LABELS = {
    **METRIC_LABELS,
    "cash_conversion": "operating cash flow as a share of net income",
    "capital_expenditure_share": (
        "cash capital expenditure as a share of operating cash flow"
    ),
}


class Figure(BaseModel):
    ticker: str
    fiscal_year_end: date
    value: Decimal
    source_urls: list[str]


class ComparisonRow(BaseModel):
    id: str
    metric: str
    label: str
    unit: Literal["USD", "percent"]
    figures: tuple[Figure, Figure]
    # The ticker with the higher value; None when the values are equal.
    higher: str | None


class Quote(BaseModel):
    id: str
    ticker: str
    text: str
    url: str


class RowClaim(BaseModel):
    row_id: str
    higher: str | None = None


class Statement(BaseModel):
    text: str = Field(min_length=8, max_length=400)
    rows: list[RowClaim] = Field(default_factory=list, max_length=4)
    quote_ids: list[str] = Field(default_factory=list, max_length=3)


class RemovedStatement(BaseModel):
    text: str
    reason: str


class CompanyResult(BaseModel):
    """What MALAMO returned for one company."""

    company: str
    question: str
    status: Status = "failed"
    message: str = ""
    unanswered: list[str] = Field(default_factory=list)
    report: Investigation | None = None

    @property
    def ticker(self) -> str:
        return self.report.issuer.ticker

    @property
    def name(self) -> str:
        return self.report.issuer.name


class PeerComparison(BaseModel):
    question: str
    status: Status
    results: list[CompanyResult]
    rows: list[ComparisonRow] = Field(default_factory=list)
    quotes: list[Quote] = Field(default_factory=list)
    statements: list[Statement] = Field(default_factory=list)
    removed: list[RemovedStatement] = Field(default_factory=list)
    unanswered: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    # Both investigations and this agent's own requests; None when any is unknown.
    estimated_cost_usd: Decimal | None = None


def _financials(result: CompanyResult) -> FinancialReport | None:
    reports = [
        step.result
        for step in result.report.results
        if isinstance(step.result, FinancialReport)
    ]
    return reports[-1] if reports else None


def _figures(
    ticker: str, report: FinancialReport, year: FiscalYear
) -> dict[str, tuple[str, Figure]]:
    """Each available measure for one fiscal year, with its unit."""

    def urls(evidence_ids: list[str]) -> list[str]:
        records = [report.evidence[i] for i in evidence_ids if i in report.evidence]
        return list(dict.fromkeys(r.statement_url or r.source.url for r in records))

    found = {
        name: (
            metric.unit,
            Figure(
                ticker=ticker,
                fiscal_year_end=year.end,
                value=Decimal(metric.value),
                source_urls=urls(metric.evidence_ids),
            ),
        )
        for name, metric in year.metrics.items()
        if metric.value is not None and name in LABELS
    }
    for name, (part, whole) in RATIOS.items():
        if part not in found or whole not in found or found[whole][1].value <= 0:
            continue
        with localcontext(Context(prec=50, rounding=ROUND_HALF_EVEN)):
            share = found[part][1].value / found[whole][1].value * 100
        found[name] = (
            "percent",
            Figure(
                ticker=ticker,
                fiscal_year_end=year.end,
                value=share.quantize(Decimal("0.0001")),
                source_urls=list(
                    dict.fromkeys(
                        found[part][1].source_urls + found[whole][1].source_urls
                    )
                ),
            ),
        )
    return found


def compare_figures(first: CompanyResult, second: CompanyResult) -> list[ComparisonRow]:
    """Every measure both companies report for matching fiscal years."""
    reports = _financials(first), _financials(second)
    if None in reports:
        return []
    rows: list[ComparisonRow] = []
    for year in sorted(reports[0].fiscal_years, key=lambda y: y.end, reverse=True):
        match = min(
            reports[1].fiscal_years,
            key=lambda other: abs((other.end - year.end).days),
            default=None,
        )
        if match is None or abs((match.end - year.end).days) > MAX_PERIOD_GAP_DAYS:
            continue
        ours = _figures(first.ticker, reports[0], year)
        theirs = _figures(second.ticker, reports[1], match)
        for metric, label in LABELS.items():
            if metric not in ours or metric not in theirs:
                continue
            unit, a = ours[metric]
            b = theirs[metric][1]
            rows.append(
                ComparisonRow(
                    id=f"F{len(rows) + 1}",
                    metric=metric,
                    label=label,
                    unit=unit,
                    figures=(a, b),
                    higher=None
                    if a.value == b.value
                    else max(a, b, key=lambda figure: figure.value).ticker,
                )
            )
    return rows


def collect_quotes(results: list[CompanyResult]) -> list[Quote]:
    """Management explanations that MALAMO has checked against the filing."""
    quotes: list[Quote] = []
    for result in results:
        if result.report.agent is None:
            continue
        urls = {r.id: r.source_url for r in result.report.agent.evidence}
        for finding in result.report.agent.findings:
            url = next((urls[i] for i in finding.evidence_ids if urls.get(i)), None)
            if finding.quote and url and not text_issue(finding.quote):
                quotes.append(
                    Quote(
                        id=f"Q{len(quotes) + 1}",
                        ticker=result.ticker,
                        text=finding.quote,
                        url=url,
                    )
                )
    return quotes


def report_issue(report: Investigation, question: str) -> str | None:
    """Why a returned report cannot be used, or None.

    This finds a report for another question and sources outside the SEC. It
    cannot find a figure that the server itself changed.
    """
    if report.question != question:
        return "answers a different question"
    urls = [r.source_url for r in report.agent.evidence] if report.agent else []
    for step in report.results:
        if isinstance(step.result, FinancialReport):
            for record in step.result.evidence.values():
                urls += [record.statement_url, record.source.url]
    for url in filter(None, urls):
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in _SEC_HOSTS:
            return "cites a source outside the SEC"
    return None


_SEC_HOSTS = {"www.sec.gov", "data.sec.gov"}
_CAUSE = re.compile(
    r"\battribut(?:ed|es)\b|\b(?:due (?:\w+ly )?to|driven (?:\w+ly )?by|because)\b",
    re.I,
)
_FORM = re.compile(r"\b10-K\b")
_HIGHER = re.compile(r"\b(?:more|higher|greater|larger)\b", re.I)
_LOWER = re.compile(r"\b(?:less|lower|smaller)\b", re.I)
_NEGATED = re.compile(r"\b(?:not|no|neither)\b.*\b(?:more|higher|less|lower)\b", re.I)


def _mentions(text: str, names: dict[str, str]) -> dict[str, int]:
    """Where each company named in a statement first appears, by ticker."""
    found = {}
    for ticker, name in names.items():
        aliases = "|".join(map(name_pattern, (name, name.split()[0], ticker)))
        if match := re.search(rf"(?<!\w)(?:{aliases})(?!\w)", text, re.I):
            found[ticker] = match.start()
    return found


def statement_issue(
    statement: Statement,
    rows: list[ComparisonRow],
    quotes: list[Quote],
    names: dict[str, str],
) -> str | None:
    """Why a drafted statement cannot be published, or None.

    ``names`` maps each ticker to its company name. Figures are printed from
    the cited rows, so the statement itself may not contain any.
    """
    known = {row.id: row for row in rows}
    if issue := text_issue(statement.text):
        return issue
    if not statement.rows and not statement.quote_ids:
        return "cites no figure or quote"
    unknown = {claim.row_id for claim in statement.rows} - known.keys()
    unknown |= set(statement.quote_ids) - {quote.id for quote in quotes}
    if unknown:
        return f"cites unknown evidence ({', '.join(sorted(unknown))})"
    if re.search(r"\d", _FORM.sub("", statement.text)):
        return "writes a figure instead of citing it"
    for claim in statement.rows:
        if claim.higher != known[claim.row_id].higher:
            return f"names the wrong company as higher in {claim.row_id}"
    compared = statement.text
    if statement.quote_ids and (cause := _CAUSE.search(compared)):
        # "Attributed the decline to higher tax payments" compares two years of
        # one company. "Higher than Visa's" still compares the companies.
        if not re.search(r"\bthan\b", compared[cause.end() :], re.I):
            compared = compared[: cause.start()]
    more, less = _HIGHER.search(compared), _LOWER.search(compared)
    if not (more or less):
        return None
    mentioned = _mentions(statement.text, names)
    if not statement.rows:
        # "Higher receipts" in one company's quoted explanation compares years.
        quoted = {q.ticker for q in quotes if q.id in statement.quote_ids}
        if len(quoted) == 1 and mentioned.keys() <= quoted:
            return None
        return "compares the companies without citing a figure"
    leaders = {claim.higher for claim in statement.rows}
    subject = next((t for t, position in mentioned.items() if position == 0), None)
    if (
        subject
        and len(leaders) == 1
        and bool(more) != bool(less)
        and not _NEGATED.search(compared)
        and (subject in leaders) != bool(more)
    ):
        return "contradicts the cited figures"
    return None


def display(row: ComparisonRow, figure: Figure) -> str:
    if row.unit == "percent":
        return f"{figure.value:,.2f}%"
    return f"${figure.value / 1_000_000_000:,.3f} billion"


def render_peer_comparison(comparison: PeerComparison) -> str:
    researched = [r for r in comparison.results if r.report and r.report.issuer]
    names = " and ".join(r.name for r in researched) or "Company"
    output = [
        f"# {names} comparison",
        "",
        f"**Question** {markdown_text(comparison.question)}",
        "",
        f"**Status** {comparison.status.capitalize()}",
    ]
    quotes = {quote.id: quote for quote in comparison.quotes}
    cited = {claim.row_id for s in comparison.statements for claim in s.rows}
    if comparison.statements:
        output.extend(["", "## Answer", ""])
    for statement in comparison.statements:
        references = "".join(f" [{claim.row_id}]" for claim in statement.rows)
        output.append(f"- {markdown_text(statement.text)}{references}")
        for quote in (quotes[i] for i in statement.quote_ids):
            output.append(
                f'  - {quote.ticker}: "{markdown_text(quote.text)}" '
                f"[10-K](<{quote.url}>)"
            )
    if cited:
        shown = [row for row in comparison.rows if row.id in cited]
    else:
        latest = [row.figures[0].fiscal_year_end for row in comparison.rows[:1]]
        shown = [
            row for row in comparison.rows if row.figures[0].fiscal_year_end in latest
        ]
    if shown:
        first, second = (figure.ticker for figure in shown[0].figures)
        output.extend(
            [
                "",
                "## Figures",
                "",
                f"| ID | Measure | {first} | {second} | Higher |",
                "| --- | --- | ---: | ---: | --- |",
            ]
        )
        for row in shown:
            cells = [
                f"{display(row, figure)} (year to {figure.fiscal_year_end})"
                for figure in row.figures
            ]
            label = row.label[0].upper() + row.label[1:]
            output.append(
                f"| {row.id} | {label} | {cells[0]} | {cells[1]} "
                f"| {row.higher or 'Equal'} |"
            )
        urls = dict.fromkeys(
            (figure.ticker, url)
            for row in shown
            for figure in row.figures
            for url in figure.source_urls
        )
        output.extend(["", "Sources"])
        output.extend(f"- {ticker}: <{url}>" for ticker, url in urls)
    if comparison.unanswered:
        output.extend(["", "## Not answered", ""])
        output.extend(f"- {markdown_text(item)}" for item in comparison.unanswered)
    if comparison.estimated_cost_usd:
        output.extend(
            ["", f"Estimated Gemini cost: ${comparison.estimated_cost_usd:.3f}"]
        )
    if comparison.notes:
        output.extend(["", "## Notes", ""])
        output.extend(f"- {markdown_text(note)}" for note in comparison.notes)
    return "\n".join(output) + "\n"
