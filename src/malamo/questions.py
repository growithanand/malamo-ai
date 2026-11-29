from datetime import date

from pydantic import ValidationError

from malamo.evidence import (
    Filing,
    FilingAnswer,
    FilingReview,
    Issuer,
    Mode,
    SourceRecord,
)
from malamo.filings import extract_passages, rank_passages
from malamo.sec import (
    TICKERS_URL,
    SecError,
    SecSource,
    find_company,
    read_submissions,
    submissions_url,
)


def locate_annual_filings(
    company: str,
    source: SecSource,
    as_of: date,
    sources: list[SourceRecord],
    *,
    cik: int | None = None,
) -> tuple[Issuer, list[Filing]]:
    ticker = company
    if cik is None:
        index = source.get(TICKERS_URL)
        sources.append(index.source)
        ticker, cik = find_company(index, company)
    submissions = source.get(submissions_url(cik))
    sources.append(submissions.source)
    issuer, filings = read_submissions(submissions, ticker, cik, as_of)
    originals = sorted(
        (filing for filing in filings.values() if filing.form == "10-K"),
        key=lambda filing: (filing.period_end, filing.filed_on, filing.accession),
        reverse=True,
    )
    periods = {}
    for filing in originals:
        periods.setdefault(filing.period_end, filing)
    return issuer, list(periods.values())


def review_filing(
    filing: Filing,
    question: str,
    issuer: Issuer,
    source: SecSource,
    sources: list[SourceRecord],
) -> FilingReview:
    document = source.get_raw(filing.url)
    sources.append(document.source)
    passages = extract_passages(document)
    selected = rank_passages(passages, question, issuer)
    if not passages:
        note = "The parser found no narrative passages in Items 1, 1A, or 7."
    elif not selected:
        note = "The analyzed filing sections did not provide a close match for this question."
    else:
        note = None
    return FilingReview(
        filing=filing,
        status="complete" if selected else "partial",
        passages=selected,
        note=note,
    )


def answer_question(
    company: str,
    question: str,
    source: SecSource,
    as_of: date,
    mode: Mode,
    *,
    cik: int | None = None,
) -> FilingAnswer:
    answer = FilingAnswer(
        company_query=company, question=question, as_of=as_of, mode=mode
    )
    try:
        answer.issuer, filings = locate_annual_filings(
            company,
            source,
            as_of,
            answer.sources,
            cik=cik,
        )
        if not filings:
            raise SecError(
                "No annual 10-K in SEC Submissions was filed by the cutoff date."
            )
        answer.filing = filings[0]
        review = review_filing(
            answer.filing,
            question,
            answer.issuer,
            source,
            answer.sources,
        )
    except SecError as exc:
        answer.notes.append(str(exc))
        return answer
    except ValidationError:
        answer.notes.append(
            "An SEC document was missing required fields or had invalid values."
        )
        return answer

    answer.passages = review.passages
    if review.note:
        answer.notes.append(review.note)
    answer.status = review.status
    return answer
