from datetime import date

from pydantic import ValidationError

from malamo.evidence import FilingAnswer, Mode
from malamo.filings import extract_passages, rank_passages
from malamo.sec import (
    TICKERS_URL,
    SecError,
    SecSource,
    find_company,
    read_submissions,
    submissions_url,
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
        ticker = company
        if cik is None:
            index = source.get(TICKERS_URL)
            answer.sources.append(index.source)
            ticker, cik = find_company(index, company)
        submissions = source.get(submissions_url(cik))
        answer.sources.append(submissions.source)
        answer.issuer, filings = read_submissions(submissions, ticker, cik, as_of)
        answer.filing = max(
            (filing for filing in filings.values() if filing.form == "10-K"),
            key=lambda filing: (filing.period_end, filing.filed_on, filing.accession),
            default=None,
        )
        if answer.filing is None:
            raise SecError(
                "No annual 10-K in SEC Submissions was filed by the cutoff date."
            )

        document = source.get_raw(answer.filing.url)
        answer.sources.append(document.source)
        passages = extract_passages(document)
    except SecError as exc:
        answer.notes.append(str(exc))
        return answer
    except ValidationError:
        answer.notes.append(
            "An SEC document was missing required fields or had invalid values."
        )
        return answer

    answer.passages = rank_passages(passages, question, answer.issuer)
    if not passages:
        answer.notes.append(
            "The parser found no narrative passages in Items 1, 1A, or 7."
        )
    elif not answer.passages:
        answer.notes.append(
            "The analyzed filing sections did not provide a close match for this question."
        )
    answer.status = "complete" if answer.passages else "partial"
    return answer
