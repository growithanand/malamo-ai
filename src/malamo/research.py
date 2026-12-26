from collections import defaultdict
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal

from pydantic import ValidationError

from malamo.evidence import (
    FinancialReport,
    FiscalYear,
    Metric,
    Mode,
    Observation,
    Status,
)
from malamo.filings import StatementFacts, revenue_statement_facts
from malamo.financials import (
    FALLBACK_CONCEPTS,
    REPORTED_CONCEPTS,
    derived_metrics,
)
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
    fallback = FALLBACK_CONCEPTS.get(name)
    candidates = [item for item in candidates if item.concept != fallback] or candidates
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
    if selected.concept == fallback:
        notes.append(
            "The company reports this line as payments for productive assets, "
            "which can include intangible assets."
        )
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


def _separate_sales_and_revenue(
    observations: list[Observation],
    statement: Callable[[Observation], StatementFacts],
    evidence: dict[str, Observation],
) -> dict[str, Metric]:
    candidates = {
        item.id: item
        for item in observations
        if item.concept in REPORTED_CONCEPTS["revenue"]
    }
    if not candidates:
        return {}
    latest = max(item.filing.filed_on for item in candidates.values())
    current = [item for item in candidates.values() if item.filing.filed_on == latest]
    if (
        len(current) != 2
        or current[0].filing != current[1].filing
        or current[0].concept == current[1].concept
        or current[0].normalized_value == current[1].normalized_value
    ):
        return {}

    labels = statement(current[0])
    matched = {}
    for metric in ("revenue", "net_sales"):
        for item in current:
            if item.concept not in REPORTED_CONCEPTS[metric]:
                continue
            anchor = labels.get(
                (
                    metric,
                    item.concept,
                    item.period_start.isoformat(),
                    item.period_end.isoformat(),
                    Decimal(item.original_value),
                )
            )
            if anchor:
                matched[metric] = item.model_copy(
                    update={"statement_url": f"{item.filing.url}#{anchor}"}
                )
    if len(matched) != 2 or matched["revenue"].id == matched["net_sales"].id:
        return {}
    return {
        metric: _reported_metric(
            metric,
            [
                chosen,
                *(
                    item
                    for item in candidates.values()
                    if item.concept == chosen.concept and item.filing.filed_on < latest
                ),
            ],
            evidence,
        )
        for metric, chosen in matched.items()
    }


def research(
    ticker: str,
    source: SecSource,
    as_of: date,
    mode: Mode,
    *,
    cik: int | None = None,
    fiscal_years: set[int] | None = None,
) -> FinancialReport:
    report = FinancialReport(ticker=ticker, as_of=as_of, mode=mode)
    statements: dict[str, StatementFacts] = {}

    def fetch(url: str) -> Document:
        document = source.get(url)
        report.sources.append(document.source)
        return document

    def statement(item: Observation) -> StatementFacts:
        url = item.filing.url
        if url not in statements:
            try:
                document = source.get_raw(url)
            except SecError as exc:
                report.notes.append(
                    f"Could not verify separate revenue line items. {exc}"
                )
                statements[url] = {}
            else:
                if document.source not in report.sources:
                    report.sources.append(document.source)
                statements[url] = revenue_statement_facts(document, item.issuer_cik)
        return statements[url]

    try:
        if cik is None:
            cik = find_cik(fetch(TICKERS_URL), ticker)
        report.issuer, filings = read_submissions(
            fetch(submissions_url(cik)),
            ticker,
            cik,
            as_of,
            source=source,
            sources=report.sources,
        )
        if fiscal_years and len(fiscal_years) != 2:
            report.status = "partial"
            report.notes.append("Choose two fiscal years for a financial comparison.")
            return report
        annual_ends = sorted(
            {filing.period_end for filing in filings.values() if filing.form == "10-K"}
        )
        if not annual_ends:
            raise SecError(
                "No annual 10-K in SEC Submissions was filed by the cutoff date."
            )
        candidate_ends = (
            [end for end in annual_ends if fiscal_years & {end.year, end.year - 1}]
            if fiscal_years
            else annual_ends[-YEARS_IN_REPORT:]
        )
        facts = fetch(company_facts_url(cik))
        records = annual_observations(
            facts,
            cik,
            filings,
            set().union(*REPORTED_CONCEPTS.values()),
            set(candidate_ends),
        )
    except SecError as exc:
        report.notes.append(str(exc))
        return report
    except ValidationError:
        report.notes.append(
            "An SEC document was missing required fields or had invalid values."
        )
        return report

    selected_ends = candidate_ends
    if fiscal_years:
        # Company Facts repeats the filing's fiscal year on comparative facts.
        # Only the original annual filing identifies its own reporting period.
        labels: dict[date, set[int]] = defaultdict(set)
        for _, fact, filing in records:
            if (
                fact.fy is not None
                and filing.form == "10-K"
                and fact.end == filing.period_end
            ):
                labels[fact.end].add(fact.fy)
        selected_ends = [
            end
            for end in candidate_ends
            if len(labels[end]) == 1 and labels[end] <= fiscal_years
        ]
        matched_years = set().union(*(labels[end] for end in selected_ends))
        if matched_years != fiscal_years or len(selected_ends) != len(fiscal_years):
            missing = sorted(fiscal_years - matched_years) or sorted(fiscal_years)
            years = ", ".join(str(year) for year in missing)
            report.status = "partial"
            report.notes.append(
                f"Could not verify the requested fiscal periods ({years}) from annual SEC facts."
            )
            if len(selected_ends) != 1:
                return report
            # One year was found. Its figures stand without the comparison.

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

    previous_index = annual_ends.index(selected_ends[0]) - 1
    previous_end = annual_ends[previous_index] if previous_index >= 0 else None
    for end in selected_ends:
        candidates = observations[end]
        start = _period_start(end, previous_end, candidates)
        if start is None:
            report.notes.append(
                f"The annual start date for {end} could not be established."
            )
        candidates = [item for item in candidates if item.period_start == start]
        sales_and_revenue = _separate_sales_and_revenue(
            candidates, statement, report.evidence
        )
        metrics = {
            key: _reported_metric(key, candidates, report.evidence)
            for key in REPORTED_CONCEPTS
            if key != "net_sales" and key not in sales_and_revenue
        }
        metrics.update(sales_and_revenue)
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

    expected_years = len(fiscal_years) if fiscal_years else YEARS_IN_REPORT
    report.status = _status(report.fiscal_years, expected_years)
    lengths = [
        (year.end - year.start).days + 1 for year in report.fiscal_years if year.start
    ]
    if lengths and max(lengths) - min(lengths) >= 7:
        report.notes.append(
            "Fiscal years differ in length by at least a week. Growth uses the reported totals."
        )
    if len(selected_ends) < expected_years:
        report.notes.append(
            f"Only {len(selected_ends)} fiscal year(s) were available by the cutoff."
        )
    if report.status == "failed":
        report.notes.append(
            "No eligible financial values were available for the selected years."
        )
    return report


def _status(years: list[FiscalYear], expected_years: int) -> Status:
    if all(
        year.metrics[key].value is None
        for year in years
        for key in REPORTED_CONCEPTS
        if key in year.metrics
    ):
        return "failed"
    if len(years) < expected_years or any(
        metric.value is None
        for index, year in enumerate(years)
        for name, metric in year.metrics.items()
        if index > 0 or name != "revenue_growth"
    ):
        return "partial"
    return "complete"
