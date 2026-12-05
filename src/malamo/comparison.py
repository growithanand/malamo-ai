import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher

from pydantic import ValidationError

from malamo.evidence import (
    Filing,
    FilingComparison,
    FilingPassage,
    FilingReview,
    Mode,
    WordingMatch,
)
from malamo.filings import filing_fiscal_year, requested_fiscal_years
from malamo.questions import locate_annual_filings, review_filing
from malamo.sec import RawDocument, SecError, SecSource

_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+(?=[A-Z\u201c])")
_TOKENS = re.compile(r"\d+(?:[.,]\d+)*|[^\W\d_]+|[$%+\-]")
_MIN_MATCH = 0.72


@dataclass(frozen=True)
class _Statement:
    passage: FilingPassage
    text: str
    normalized: str
    tokens: tuple[str, ...]


def _statements(passages: list[FilingPassage]) -> Iterator[_Statement]:
    seen = set()
    for passage in passages:
        for text in _SENTENCE_BREAK.split(passage.text):
            normalized = " ".join(text.casefold().split())
            tokens = tuple(_TOKENS.findall(normalized))
            key = (passage.section, normalized)
            if len(tokens) >= 7 and key not in seen:
                seen.add(key)
                yield _Statement(passage, text, normalized, tokens)


def match_wording(
    earlier_passages: list[FilingPassage], later_passages: list[FilingPassage]
) -> list[WordingMatch]:
    earlier = list(_statements(earlier_passages))
    later = list(_statements(later_passages))
    candidates = []
    for i, left in enumerate(earlier):
        for j, right in enumerate(later):
            if left.passage.section != right.passage.section:
                continue
            same_text = left.normalized == right.normalized
            score = SequenceMatcher(
                None, left.tokens, right.tokens, autojunk=False
            ).ratio()
            if score >= _MIN_MATCH:
                candidates.append((not same_text, -score, i, j))

    candidates.sort()
    used_earlier, used_later = set(), set()
    matches = []
    for different, _, i, j in candidates:
        if i in used_earlier or j in used_later:
            continue
        left, right = earlier[i], later[j]
        matches.append(
            WordingMatch(
                kind="similar" if different else "repeated",
                earlier_id=left.passage.id,
                earlier_text=left.text,
                later_id=right.passage.id,
                later_text=right.text,
            )
        )
        used_earlier.add(i)
        used_later.add(j)
    return matches


def compare_filings(
    company: str,
    question: str,
    source: SecSource,
    as_of: date,
    mode: Mode,
    *,
    cik: int | None = None,
    original_question: str | None = None,
) -> FilingComparison:
    report = FilingComparison(
        company_query=company, question=question, as_of=as_of, mode=mode
    )
    try:
        report.issuer, filings = locate_annual_filings(
            company,
            source,
            as_of,
            report.sources,
            cik=cik,
        )
        if not filings:
            raise SecError(
                "No annual 10-K in SEC Submissions was filed by the cutoff date."
            )
    except SecError as exc:
        report.notes.append(str(exc))
        return report
    except ValidationError:
        report.notes.append(
            "An SEC document was missing required fields or had invalid values."
        )
        return report

    requested_years = requested_fiscal_years(original_question or question)
    chosen: list[tuple[Filing, RawDocument | None]] = [
        (filing, None) for filing in reversed(filings[:2])
    ]
    if len(requested_years) > 2:
        report.status = "partial"
        report.notes.append("Choose two fiscal years for a filing comparison.")
        return report
    if len(requested_years) == 2:
        found = {}
        for filing in filings:
            if not any(
                year <= filing.period_end.year <= year + 1 for year in requested_years
            ):
                continue
            try:
                document = source.get_raw(filing.url)
            except SecError:
                continue
            year = filing_fiscal_year(document)
            if year in requested_years:
                found.setdefault(year, (filing, document))
            if requested_years <= found.keys():
                break
        chosen = [found[year] for year in sorted(found)]
        if requested_years - found.keys():
            missing = ", ".join(
                str(year) for year in sorted(requested_years - found.keys())
            )
            report.notes.append(
                f"Could not verify a 10-K for the requested fiscal year(s) {missing}."
            )
            report.status = "partial"

    for index, (filing, document) in enumerate(chosen, start=1):
        try:
            review = review_filing(
                filing,
                question,
                report.issuer,
                source,
                report.sources,
                original_question=original_question,
                document=document,
            )
        except SecError as exc:
            review = FilingReview(filing=filing, status="failed", note=str(exc))
        review.passages = [
            passage.model_copy(update={"id": f"F{index}-{passage.id}"})
            for passage in review.passages
        ]
        report.filings.append(review)

    if len(report.filings) < 2 and len(requested_years) < 2:
        report.notes.append("Only one annual 10-K was available by the cutoff date.")
    if len(report.filings) == 2 and all(
        review.status == "complete" for review in report.filings
    ):
        report.status = "complete"
        earlier, later = report.filings
        report.matches = match_wording(earlier.passages, later.passages)
        if not report.matches:
            report.notes.append(
                "The retrieved excerpts did not contain closely matching wording. "
                "The change in the underlying disclosure is unclear."
            )
        else:
            matched_ids = {match.earlier_id for match in report.matches}
            matched_ids.update(match.later_id for match in report.matches)
            if any(
                passage.id not in matched_ids
                for review in report.filings
                for passage in review.passages
            ):
                report.notes.append(
                    "Some retrieved excerpts have no close match in the other filing. "
                    "Whether those disclosures changed is unclear from these excerpts."
                )
    elif any(review.status != "failed" for review in report.filings):
        report.status = "partial"
        report.notes.append(
            "A comparison requires relevant evidence from both annual filings."
        )
    return report
