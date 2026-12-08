"""Okapi BM25 over pre-tokenised documents.

This module knows nothing about SEC filings. ``filings.py`` supplies the
tokens and decides which passages form the corpus, so the scoring function can
be tested and explained on its own.

For a query term ``t`` and document ``d``::

    idf(t)      = ln(1 + (N - n(t) + 0.5) / (n(t) + 0.5))
    score(d, q) = sum over t in q of
                  idf(t) * tf(t, d) * (k1 + 1)
                  / (tf(t, d) + k1 * (1 - b + b * |d| / avgdl))

``N`` is the number of documents, ``n(t)`` the number that contain ``t``,
``tf`` the term's count in ``d``, ``|d|`` the document length in tokens and
``avgdl`` the mean length. The IDF is the non-negative form used by Lucene: a
term in every document still adds a small positive weight, unlike the original
Robertson–Spärck Jones IDF, which turns negative for terms in more than half the
corpus. Query terms are de-duplicated, so repeating a word in the question does
not change the ranking.
"""

import math
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

# Standard defaults (Robertson & Zaragoza, 2009; Lucene). Not tuned on MALAMO data.
DEFAULT_K1 = 1.2
DEFAULT_B = 0.75


@dataclass(frozen=True)
class Bm25Index:
    k1: float
    b: float
    term_frequencies: tuple[Counter[str], ...]
    lengths: tuple[int, ...]
    document_frequency: Counter[str]
    average_length: float

    @classmethod
    def build(
        cls,
        documents: Sequence[Sequence[str]],
        *,
        k1: float = DEFAULT_K1,
        b: float = DEFAULT_B,
    ) -> "Bm25Index":
        if k1 < 0:
            raise ValueError("BM25 k1 cannot be negative.")
        if not 0 <= b <= 1:
            raise ValueError("BM25 b must be between 0 and 1.")
        frequencies = tuple(Counter(tokens) for tokens in documents)
        lengths = tuple(len(tokens) for tokens in documents)
        document_frequency: Counter[str] = Counter()
        for counts in frequencies:
            document_frequency.update(counts.keys())
        average = sum(lengths) / len(lengths) if lengths else 0.0
        return cls(k1, b, frequencies, lengths, document_frequency, average)

    def __len__(self) -> int:
        return len(self.lengths)

    def idf(self, term: str) -> float:
        n = self.document_frequency.get(term, 0)
        return math.log(1 + (len(self) - n + 0.5) / (n + 0.5))

    def score(self, document: int, query: Iterable[str]) -> float:
        counts = self.term_frequencies[document]
        norm = self.k1 * (
            1 - self.b + self.b * self.lengths[document] / self.average_length
            if self.average_length
            else 1.0
        )
        total = 0.0
        # A fixed term order makes the floating-point sum reproducible.
        for term in sorted(set(query)):
            tf = counts.get(term, 0)
            if tf:
                total += self.idf(term) * tf * (self.k1 + 1) / (tf + norm)
        return total

    def rank(self, query: Iterable[str]) -> list[tuple[int, float]]:
        """Documents that share at least one query term, best first.

        Ties keep corpus order, so the ranking is deterministic. Documents with
        no query term score zero and are omitted, as an inverted index would.
        """
        terms = sorted(set(query))
        scored = [
            (index, score)
            for index in range(len(self))
            if (score := self.score(index, terms)) > 0
        ]
        scored.sort(key=lambda item: (-item[1], item[0]))
        return scored
