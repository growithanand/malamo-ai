from collections import defaultdict
from datetime import date, timedelta

from pydantic import ValidationError

from malamo.evidence import (
    FinancialReport,
    FiscalYear,
    Metric,
    Mode,
    Observation,
    Status,
)
from malamo.financials import REPORTED_CONCEPTS, derived_metrics
from malamo.sec import (
    TICKERS_URL,
    Document,
    SecError,
    SecSource,
    annual_observations,
    company_facts_url,
    find_cik,
    read_submissions,
    submissions_url,
)

YEARS_IN_REPORT = 3


def _reported_metric(
    name: str,
    observations: list[Observation],
    evidence: dict[str, Observation],
) -> Metric:
    concepts = REPORTED_CONCEPTS[name]
    candidates = [item for item in observations if item.concept in concepts]
    if not candidates:
        return Metric(
            unit="USD",
            note="No eligible SEC fact matched the fiscal dates and USD unit.",
        )

    candidates.sort(
        key=lambda item: (
            item.filing.filed_on,
            -concepts.index(item.concept),
            item.filing.accession,
        ),
        reverse=True,
    )
    selected = candidates[0]
    alternatives = {
        item.id: item
        for item in candidates
        if item.normalized_value != selected.normalized_value
    }
    evidence.update({selected.id: selected, **alternatives})
    if any(
        item.filing.filed_on == selected.filing.filed_on
        for item in alternatives.values()
    ):
        return Metric(
            unit="USD",
            alternative_evidence_ids=[selected.id, *alternatives],
            note="Conflicting eligible figures share the latest filing date.",
        )

    notes = []
    if alternatives:
        notes.append(
            "An earlier filing reports a different value. The latest eligible figure is shown."
        )
    if selected.original_value != selected.normalized_value:
        notes.append("Cash capital expenditure is displayed as a positive outflow.")
    return Metric(
        value=selected.normalized_value,
        unit="USD",
        evidence_ids=[selected.id],
        alternative_evidence_ids=list(alternatives),
        note=" ".join(notes) or None,
    )


def _period_start(
    end: date, previous_end: date | None, observations: list[Observation]
) -> date | None:
    if previous_end is not None and 350 <= (end - previous_end).days <= 380:
        return previous_end + timedelta(days=1)
    starts = {item.period_start for item in observations}
    return starts.pop() if len(starts) == 1 else None


def research(
    ticker: str, source: SecSource, as_of: date, mode: Mode, *, cik: int | None = None
) -> FinancialReport:
    report = FinancialReport(ticker=ticker, as_of=as_of, mode=mode)

    def fetch(url: str) -> Document:
        document = source.get(url)
        report.sources.append(document.source)
        return document

    try:
        if cik is None:
            cik = find_cik(fetch(TICKERS_URL), ticker)
        report.issuer, filings = read_submissions(
            fetch(submissions_url(cik)), ticker, cik, as_of
        )
        annual_ends = sorted(
            {filing.period_end for filing in filings.values() if filing.form == "10-K"}
        )
        if not annual_ends:
            raise SecError(
                "No annual 10-K in SEC Submissions was filed by the cutoff date."
            )
        selected_ends = annual_ends[-YEARS_IN_REPORT:]
        facts = fetch(company_facts_url(cik))
        records = annual_observations(
            facts,
            cik,
            filings,
            set().union(*REPORTED_CONCEPTS.values()),
            set(selected_ends),
        )
    except SecError as exc:
        report.notes.append(str(exc))
        return report
    except ValidationError:
        report.notes.append(
            "An SEC document was missing required fields or had invalid values."
        )
        return report

    observations = defaultdict(list)
    for concept, fact, filing in records:
        outflow = concept in REPORTED_CONCEPTS["capital_expenditure"]
        observations[fact.end].append(
            Observation(
                issuer_cik=cik,
                concept=concept,
                period_start=fact.start,
                period_end=fact.end,
                original_value=fact.val,
                normalized_value=abs(fact.val) if outflow else fact.val,
                filing=filing,
                source=facts.source,
            )
        )

    previous_end = (
        annual_ends[-YEARS_IN_REPORT - 1]
        if len(annual_ends) > YEARS_IN_REPORT
        else None
    )
    for end in selected_ends:
        candidates = observations[end]
        start = _period_start(end, previous_end, candidates)
        if start is None:
            report.notes.append(
                f"The annual start date for {end} could not be established."
            )
        candidates = [item for item in candidates if item.period_start == start]
        metrics = {
            key: _reported_metric(key, candidates, report.evidence)
            for key in REPORTED_CONCEPTS
        }
        prior = (
            report.fiscal_years[-1].metrics["revenue"] if report.fiscal_years else None
        )
        consecutive = (
            start is not None
            and previous_end is not None
            and start == previous_end + timedelta(days=1)
        )
        metrics.update(derived_metrics(metrics, prior, consecutive=consecutive))
        report.fiscal_years.append(FiscalYear(start=start, end=end, metrics=metrics))
        previous_end = end

    report.status = _status(report.fiscal_years)
    lengths = [
        (year.end - year.start).days + 1 for year in report.fiscal_years if year.start
    ]
    if lengths and max(lengths) - min(lengths) >= 7:
        report.notes.append(
            "Fiscal years differ in length by at least a week. Growth uses the reported totals."
        )
    if len(selected_ends) < YEARS_IN_REPORT:
        report.notes.append(
            f"Only {len(selected_ends)} fiscal year(s) were available by the cutoff."
        )
    if report.status == "failed":
        report.notes.append(
            "No eligible financial values were available for the selected years."
        )
    return report


def _status(years: list[FiscalYear]) -> Status:
    if all(
        year.metrics[key].value is None for year in years for key in REPORTED_CONCEPTS
    ):
        return "failed"
    if len(years) < YEARS_IN_REPORT or any(
        metric.value is None
        for index, year in enumerate(years)
        for name, metric in year.metrics.items()
        if index > 0 or name != "revenue_growth"
    ):
        return "partial"
    return "complete"
