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
from malamo.explanations import CAUSE_QUESTION, attributed_sentence, question_metrics
from malamo.filings import (
    MAX_PASSAGES,
    asks_for_market_quote,
    asks_for_price,
    extract_passages,
    pricing_passages,
    rank_passages,
    requested_sections,
)
from malamo.sec import (
    TICKERS_URL,
    RawDocument,
    SecError,
    SecSource,
    find_company,
    read_submissions,
    submissions_url,
)

MARKET_QUOTE_NOTE = "A current stock price requires a market data source. This search uses annual SEC filings."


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
    *,
    original_question: str | None = None,
    document: RawDocument | None = None,
    fallback_question: str | None = None,
) -> FilingReview:
    evidence_question = original_question or question
    if asks_for_market_quote(evidence_question):
        return FilingReview(filing=filing, status="partial", note=MARKET_QUOTE_NOTE)
    if document is None:
        document = source.get_raw(filing.url)
    sources.append(document.source)
    passages = extract_passages(document)
    price_requested = asks_for_price(evidence_question)
    sections = requested_sections(evidence_question)
    candidates = (
        pricing_passages(passages, evidence_question, issuer)
        if price_requested
        else passages
    )
    metrics = (
        question_metrics(evidence_question)
        if CAUSE_QUESTION.search(evidence_question)
        else []
    )
    preferred = {
        passage.id
        for passage in candidates
        if passage.section == "management_discussion"
        and any(attributed_sentence(passage.text, metric) for metric in metrics)
    }
    if sections:
        candidates = [passage for passage in candidates if passage.section in sections]
    selected = rank_passages(
        candidates,
        question,
        issuer,
        preferred=preferred,
        sections=sections,
        original_question=evidence_question,
    )
    retry_note = None
    retry_question = evidence_question if sections else fallback_question
    if not selected and retry_question and retry_question != question:
        selected = rank_passages(
            candidates,
            retry_question,
            issuer,
            preferred=preferred,
            sections=sections,
            original_question=evidence_question,
        )
        if not sections:
            retry_note = (
                f"Retried the filing search using the local query “{retry_question}”."
            )
    if price_requested and not selected:
        selected = candidates[:MAX_PASSAGES]
    if not passages:
        note = "The parser found no narrative passages in Items 1, 1A, or 7."
    elif price_requested and not selected:
        note = "The analyzed filing sections did not establish the requested price or whether the service is free."
    elif sections - {passage.section for passage in selected}:
        note = "The filing search did not find evidence in every requested section."
    elif not selected:
        note = "The analyzed filing sections did not provide a close match for this question."
    else:
        note = None
    return FilingReview(
        filing=filing,
        status="partial" if note else "complete",
        passages=selected,
        note=" ".join(part for part in (retry_note, note) if part) or None,
    )


def answer_question(
    company: str,
    question: str,
    source: SecSource,
    as_of: date,
    mode: Mode,
    *,
    cik: int | None = None,
    original_question: str | None = None,
    period_end: date | None = None,
    fallback_question: str | None = None,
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
        answer.filing = (
            next(
                (filing for filing in filings if filing.period_end == period_end), None
            )
            if period_end is not None
            else filings[0]
        )
        if answer.filing is None:
            answer.status = "partial"
            answer.notes.append(
                f"No annual 10-K was available for the fiscal period ending {period_end}."
            )
            return answer
        review = review_filing(
            answer.filing,
            question,
            answer.issuer,
            source,
            answer.sources,
            original_question=original_question,
            fallback_question=fallback_question,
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
