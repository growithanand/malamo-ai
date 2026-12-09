"""Optional diagnostics for the filing search.

Production code records nothing unless a caller opens ``record_retrieval()``.
The evaluation harness uses the records to explain where expected evidence was
lost without changing what the search returns.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from malamo.evidence import FilingPassage, FilingSection

type ExclusionReason = Literal[
    "section_filter", "overlap_cutoff", "non_positive_score", "fusion_depth"
]
type QueryRole = Literal["original", "retry"]


@dataclass
class RankedPassage:
    passage_id: str
    score: float
    overlap: int
    preferred: bool


@dataclass
class RankingAttempt:
    query: str
    minimum_overlap: int
    sections: list[FilingSection]
    ranked: list[RankedPassage]
    excluded: dict[str, ExclusionReason]
    selected: list[str]
    elapsed_ns: int
    role: QueryRole = "original"


@dataclass
class FilingRetrieval:
    accession: str
    filing_url: str
    period_end: date
    question: str
    evidence_question: str
    passages: list[FilingPassage]
    extraction_ns: int
    price_filter: bool = False
    after_price_filter: list[str] = field(default_factory=list)
    requested_sections: list[FilingSection] = field(default_factory=list)
    after_section_filter: list[str] = field(default_factory=list)
    preferred: list[str] = field(default_factory=list)
    attempts: list[RankingAttempt] = field(default_factory=list)
    price_fallback: bool = False
    selected: list[str] = field(default_factory=list)

    @property
    def final_attempt(self) -> RankingAttempt | None:
        """The ranking whose output was used, or None for the price fallback."""
        if self.price_fallback or not self.attempts:
            return None
        # The retry runs only when the original query selected nothing.
        return self.attempts[-1]


@dataclass
class RetrievalTrace:
    filings: list[FilingRetrieval] = field(default_factory=list)
    current: FilingRetrieval | None = None


_active: ContextVar[RetrievalTrace | None] = ContextVar("retrieval_trace", default=None)


@contextmanager
def record_retrieval() -> Iterator[RetrievalTrace]:
    trace = RetrievalTrace()
    token = _active.set(trace)
    try:
        yield trace
    finally:
        _active.reset(token)


def active_trace() -> RetrievalTrace | None:
    return _active.get()


def current_filing() -> FilingRetrieval | None:
    trace = _active.get()
    return trace.current if trace is not None else None
