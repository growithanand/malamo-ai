import math
import re
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import islice
from time import perf_counter_ns
from typing import Literal, get_args
from urllib.parse import quote, unquote

from bs4 import BeautifulSoup, Tag

from malamo.bm25 import Bm25Index
from malamo.embeddings import EmbeddingInput, cosine, current_embedder
from malamo.evidence import MAX_PASSAGE_LENGTH, FilingPassage, FilingSection, Issuer
from malamo.retrieval_trace import (
    ExclusionReason,
    FilingRetrieval,
    RankedPassage,
    RankingAttempt,
    current_filing,
    record_retrieval,
)
from malamo.sec import MAX_FILING_BYTES, RawDocument, SecError, filing_dei_facts

SECTION_LABELS: dict[FilingSection, str] = {
    "business": "Item 1. Business",
    "risk_factors": "Item 1A. Risk Factors",
    "management_discussion": "Item 7. Management's Discussion and Analysis",
}
_ITEMS: dict[str, FilingSection] = {
    "1": "business",
    "1A": "risk_factors",
    "7": "management_discussion",
}
_ITEM_HEADING = re.compile(
    r"^item\s+(\d{1,2}[a-c]?)(?:\s*[.:\-\u2013\u2014]\s*|\s+)(\S.*)$",
    re.I,
)
_ITEM_CELL = re.compile(r"item\s+\d{1,2}[a-c]?\s*[.:\-\u2013\u2014]?", re.I)
_BLOCK_NAMES = ("div", "p", "li", "h1", "h2", "h3", "h4", "h5", "h6")
_BULLET = re.compile(r"^(?:[•●▪◦‣‧]|[-–]\s)\s*")
_HIDDEN_STYLE = re.compile(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.I)
_MAX_ITEM_HEADING_LENGTH = 220
MAX_PASSAGES = 4
# "keyword" is the production ranker. The others are evaluation-only BM25
# configurations selected with use_retrieval_method(); nothing in the
# application selects them. See docs/decisions/0008-bm25-ablation.md.
type RetrievalMethod = Literal[
    "keyword",
    "bm25",
    "bm25_rules",
    "bm25_overlap",
    "bm25_rules_overlap",
    "bm25_rules_overlap_boosts",
    "dense",
    "hybrid_keyword_dense",
    "hybrid_bm25f_dense",
]
RETRIEVAL_METHODS: tuple[RetrievalMethod, ...] = get_args(RetrievalMethod.__value__)
_retrieval_method: ContextVar[RetrievalMethod] = ContextVar(
    "retrieval_method", default="keyword"
)
_STOP_WORDS = set(
    "about after along also and any are can could did does for from had has have how its "
    "into more most other our say says show some than that the their them there these they "
    "this those through use was were what when where which who why will with would your "
    "company filing report reports annual discuss tell describe inc corp corporation "
    "between change changed changes compare differ difference drove last latest previous prior since two "
    "year years".split()
)
_TOPIC_TERMS = {
    "business": {
        "customer",
        "product",
        "revenue",
        "business",
        "sell",
        "segment",
        "service",
    },
    "risk_factors": {"adverse", "depend", "risk", "uncertainty", "material", "result"},
}
_BROAD_QUERY_WORDS = {
    "make",
    "money",
    "model",
    "main",
    "major",
    "key",
    "biggest",
    "face",
    "factor",
}
_BUSINESS_OVERVIEW = re.compile(
    r"\b(?:reportable|operating|business) segments\b|\breport our financial performance\b"
)
_MDA_REFERENCE = re.compile(r"\b(?:management['’]s|management) discussion\b|\bmd&a\b")
_SECTION_REFERENCES: dict[FilingSection, re.Pattern[str]] = {
    "business": re.compile(r"\bitem\s+1\b|\bbusiness sections?\b", re.I),
    "risk_factors": re.compile(r"\bitem\s+1a\b|\brisk factors\b", re.I),
    "management_discussion": re.compile(
        _MDA_REFERENCE.pattern + r"|\bitem\s+7\b", re.I
    ),
}
_FISCAL_PERIOD = re.compile(
    r"\b(?:fiscal(?: year)?|fy)\s+(?:20\d\d)(?:\s+and\s+20\d\d)?\b", re.I
)
_FISCAL_YEAR_REQUEST = re.compile(
    r"\b(?:fiscal(?: years?)?\s+|fy\s*)(\d{4})(?:\s*(?:to|and|vs\.?|versus|[-–])\s*(\d{4}))?",
    re.I,
)
_FISCAL_YEAR_TAG = re.compile(
    rb"<ix:nonnumeric\b[^>]*\bname\s*=\s*['\"]dei:documentfiscalyearfocus['\"][^>]*>\s*(\d{4})\s*<",
    re.I,
)
_PERCENT_QUESTION = re.compile(
    r"\b(?:percent(?:age)?s?|proportions?|shares? of (?:total )?(?:revenue|sales))\b",
    re.I,
)
_PERCENT_DISCLOSURE = re.compile(r"\d\s*(?:%|percent\b)", re.I)
_CAPABILITY_COMPARISON = re.compile(
    r"\b(?:compar\w*|contrast\w*|evolv\w*|differ\w*)\b[^?]{0,180}\b(?:capabilities|features|functionality)\b",
    re.I,
)
_INTRODUCED_FEATURES = re.compile(
    r"\b(?:introduced|launched|added|expanded .{1,100}with the launch)\b", re.I
)
_FINANCING = re.compile(r"\b(?:fund(?:s|ed|ing)?|financ(?:e|es|ed|ing))\b", re.I)
_FINANCING_SOURCES = {
    "cash on hand": re.compile(r"\bcash on hand\b", re.I),
    "commercial paper": re.compile(r"\bcommercial paper\b", re.I),
    "long-term debt": re.compile(r"\blong.term debt\b", re.I),
    "short-term debt": re.compile(r"\bshort.term debt\b", re.I),
    "credit facility": re.compile(r"\bcredit facilit(?:y|ies)\b", re.I),
    "term loan": re.compile(r"\bterm loans?\b", re.I),
    "equity issuance": re.compile(r"\bequity issuance\b", re.I),
}
_FINANCING_LIST = re.compile(
    r"\b(?:a combination of|funded (?:with|by)|financed (?:with|by))\b", re.I
)
_FINANCING_SCOPE = re.compile(
    r"\b(?:sources? (?:did|does|were|of)|how (?:did|was|were|is))\b", re.I
)
_CASH_SOURCE_WORDING = re.compile(
    r"\bcash(?: flow)?\b.{0,100}\b(?:primarily from|comes? from|generated by)\b",
    re.I,
)
_PRICE_QUESTION = re.compile(
    r"\bhow much\b[^?]{0,180}\b(?:prices?|pricing|costs?|charges?|fees?|free|pay)\b"
    r"|\bwhat\s+(?:(?:is|are|was|were)\s+)?(?:the\s+)?"
    r"(?:(?:exact|current|monthly|annual|retail|list|subscription|installation)\s+)*"
    r"(?:prices?|pricing|costs?|charges?|fees?)\b"
    r"|\bwhat\s+(?:does|do|did)\s+[^?]{1,100}\b(?:charge|pay)\s+(?:for|to)\b"
    r"|\b(?:is|are|does|do|can|will)\b[^?]{0,180}\b(?:free|complimentary|no charge)\b",
    re.I,
)
_MARKET_QUOTE = re.compile(
    r"\b(?:current|live|latest|today['’]s|real[- ]time)\s+(?:stock|share)\s+(?:price|quote)\b"
    r"|\b(?:current|live|latest|today['’]s|real[- ]time)\s+(?:price|quote)\s+(?:of|for)\s+"
    r"[^?]{1,70}\b(?:stock|shares?)\s*\??$"
    r"|\b(?:stock|share)\s+(?:price|quote)\b[^?]{0,70}\b(?:today|right now|currently)\b"
    r"|\b(?:what(?:['’]s| is)|how much is)\b[^?]{0,70}\btrading at\b"
    r"|\bwhat(?:['’]s| is)\b[^?]{0,70}\b(?:stock|share)\s+(?:price|quote)\s*\??$",
    re.I,
)
_FREE_CASH_FLOW = re.compile(r"\bfree[ -]+cash[ -]+flows?\b", re.I)
_PRICE_AMOUNT = re.compile(
    r"\b(?:costs?|price[ds]?|fees?|charge[ds]?|is|are|starts? at|starting at)"
    r"(?:\s+(?:of|at|from|only|just))?\s+\$\s*\d+(?:,\d{3})*(?:\.\d{1,2})?"
    r"(?![\d.,]|\s+(?:million|billion|trillion)\b)",
    re.I,
)
_NO_CHARGE = re.compile(
    r"\b(?:without charge|no (?:additional |extra )?(?:cost|charge|fee))\b",
    re.I,
)
_FREE_ATTRIBUTE = re.compile(
    r"\b(?P<before>[a-z]+)\s+(?:is|are|was|were|remain[s]?)\s+(?:free|complimentary)\b"
    r"|\b(?:free|complimentary)\s+(?:(?:basic|standard|professional)\s+)?(?P<after>[a-z]+)\b",
    re.I,
)
_PRICE_CLAUSE = re.compile(r"[!?;]|\.(?=\s|$)|,?\s+(?:and|but|while|whereas)\s+", re.I)
_INSTALLATION = re.compile(r"\binstall(?:s|ed|ing|ations?)?\b", re.I)
_PRICE_WORDS = set(
    "also any charge charg cost complimentary customer fee fees free include included labor much "
    "offer pay price pricing purchase purchas service".split()
)
_STATEMENT_LABELS = {
    "net sales": "net_sales",
    "total revenue": "revenue",
    "total revenues": "revenue",
}
_DISPLAYED_NUMBER = re.compile(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?")


type StatementFacts = dict[tuple[str, str, str, str, Decimal], str]


def revenue_statement_facts(document: RawDocument, issuer_cik: int) -> StatementFacts:
    """Find labeled, consolidated USD facts for corroborating Company Facts."""
    if len(document.content) > MAX_FILING_BYTES:
        return {}
    soup = BeautifulSoup(document.content, "html.parser")
    periods = {}
    for context in soup.find_all("xbrli:context", id=True):
        if context.find(["xbrli:segment", "xbrli:scenario"]):
            continue
        identifier = context.find("xbrli:identifier")
        start = context.find("xbrli:startdate")
        end = context.find("xbrli:enddate")
        if (
            identifier
            and identifier.get_text(strip=True).lstrip("0") == str(issuer_cik)
            and start
            and end
        ):
            periods[context["id"]] = (
                start.get_text(strip=True),
                end.get_text(strip=True),
            )
    usd = {
        unit["id"]
        for unit in soup.find_all("xbrli:unit", id=True)
        if [item.get_text(strip=True) for item in unit.find_all("xbrli:measure")]
        == ["iso4217:USD"]
    }
    found = {}
    for row in soup.find_all("tr"):
        label = row.find(["td", "th"], recursive=False)
        key = _STATEMENT_LABELS.get(_text(label).casefold()) if label else None
        if key is None:
            continue
        for fact in row.find_all("ix:nonfraction", id=True):
            period = periods.get(fact.get("contextref"))
            prefix, _, concept = fact.get("name", "").partition(":")
            displayed = fact.get_text(strip=True)
            scale = fact.get("scale", "0")
            if (
                period is None
                or prefix != "us-gaap"
                or fact.get("unitref") not in usd
                or not _DISPLAYED_NUMBER.fullmatch(displayed)
                or not re.fullmatch(r"[0-9]", scale)
            ):
                continue
            sign = -1 if fact.get("sign") == "-" else 1
            value = sign * Decimal(displayed.replace(",", "")).scaleb(int(scale))
            found.setdefault((key, concept, *period, value), quote(fact["id"], safe=""))
    return found


def _text(tag: Tag) -> str:
    return " ".join(tag.get_text().split())


def _section_title(title: str) -> FilingSection | None:
    title = title.casefold().replace("\u2019", "'").rstrip(".")
    if title == "business":
        return "business"
    if title == "risk factors":
        return "risk_factors"
    if title.startswith("management's discussion and analysis"):
        return "management_discussion"
    return None


def _toc_anchors(soup: BeautifulSoup) -> dict[FilingSection, str]:
    targets = {tag.get("id") for tag in soup.find_all(id=True)}
    targets.update(tag.get("name") for tag in soup.find_all("a", attrs={"name": True}))
    anchors = {}
    for link in soup.find_all("a", href=True):
        href = link["href"]
        if not href.startswith("#") or len(href) == 1:
            continue
        label = _text(link)
        heading = _ITEM_HEADING.fullmatch(label)
        section = _section_title(heading[2] if heading else label)
        anchor = unquote(href[1:])
        if section and anchor in targets:
            anchors.setdefault(section, anchor)
    return anchors


def _retain_table_headings(soup: BeautifulSoup) -> None:
    # Some filings use a two-cell layout table for one body heading.
    for table in soup.find_all("table"):
        if table.parent is None:
            continue
        rows = list(islice((row for row in table.find_all("tr") if _text(row)), 2))
        if len(rows) == 1:
            row = rows[0]
            cells = row.find_all(["td", "th"], recursive=False)
            if len(cells) == 2 and not row.find("a", href=True):
                item, title = map(_text, cells)
                text = f"{item} {title}"
                if (
                    _ITEM_CELL.fullmatch(item)
                    and len(text) <= _MAX_ITEM_HEADING_LENGTH
                    and _ITEM_HEADING.fullmatch(text)
                ):
                    heading = soup.new_tag("div")
                    heading.string = text
                    if anchor := row.get("id") or table.get("id"):
                        heading["id"] = anchor
                    table.replace_with(heading)
                    continue
        table.decompose()


def _narrative_blocks(soup: BeautifulSoup) -> Iterator[tuple[Tag, str]]:
    lead = None
    lines: list[str] = []
    for block in soup.find_all(_BLOCK_NAMES):
        if block.find(_BLOCK_NAMES):
            continue
        text = _text(block)
        if not text:
            continue
        if lead is not None:
            if block.name == "li" or _BULLET.match(text):
                lines.append(text)
                continue
            yield lead, " ".join(lines)
            lead = None
        if text.endswith(":"):
            lead, lines = block, [text]
        else:
            yield block, text
    if lead is not None:
        yield lead, " ".join(lines)


def _chunks(text: str) -> Iterator[str]:
    while len(text) > MAX_PASSAGE_LENGTH:
        window = text[:MAX_PASSAGE_LENGTH]
        split = max(window.rfind(punctuation + " ") + 1 for punctuation in ".!?")
        if split < MAX_PASSAGE_LENGTH // 2:
            split = window.rfind(" ")
        split = MAX_PASSAGE_LENGTH if split <= 0 else split
        yield text[:split].strip()
        text = text[split:].strip()
    if text:
        yield text


def extract_passages(document: RawDocument) -> list[FilingPassage]:
    """Read narrative text from SEC 10-K items 1, 1A, and 7."""
    if len(document.content) > MAX_FILING_BYTES:
        raise SecError("The filing exceeds the 24 MiB document limit.")
    soup = BeautifulSoup(document.content, "html.parser")
    anchors = _toc_anchors(soup)
    for tag in soup.select(
        "head, script, style, template, noscript, nav, ix\\:header, ix\\:hidden, "
        "[hidden], [aria-hidden=true]"
    ) + soup.find_all(style=_HIDDEN_STYLE):
        if tag.parent is not None:
            tag.decompose()
    _retain_table_headings(soup)

    output = []
    seen = set()
    section: FilingSection | None = None
    section_url = document.source.url
    for block, text in _narrative_blocks(soup):
        heading = (
            _ITEM_HEADING.fullmatch(text)
            if len(text) <= _MAX_ITEM_HEADING_LENGTH
            else None
        )
        if heading:
            item = _ITEMS.get(heading[1].upper())
            title = _section_title(heading[2])
            if section is not None and item == section and title is None:
                # A running page header such as "Item 7. MD&A - Results of
                # Operations" repeats the current item; it is not a boundary.
                # Keep the section and its citation anchor.
                continue
            section = item
            if section != title:
                section = None
            anchor = block.get("id") or (anchors.get(section) if section else None)
            section_url = document.source.url
            if anchor:
                section_url += "#" + quote(anchor, safe="-._:")
            continue
        if section is None or len(text) < 40:
            continue
        for chunk in _chunks(text):
            key = (section, chunk.casefold())
            if len(chunk) < 25 or key in seen:
                continue
            seen.add(key)
            output.append(
                FilingPassage(
                    id=f"P{len(output) + 1}",
                    section=section,
                    url=section_url,
                    text=chunk,
                )
            )
    return output


def _terms(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]{3,}", text.lower())
    return {
        word[:-1]
        if len(word) >= 5 and word.endswith("s") and not word.endswith("ss")
        else word
        for word in words
        if word not in _STOP_WORDS
    }


def _tokens(text: str) -> list[str]:
    """The terms of ``_terms`` in document order, with repeats kept for BM25."""
    return [
        word[:-1]
        if len(word) >= 5 and word.endswith("s") and not word.endswith("ss")
        else word
        for word in re.findall(r"[a-z0-9]{3,}", text.lower())
        if word not in _STOP_WORDS
    ]


def _query_terms(question: str, issuer: Issuer) -> set[str]:
    """Content terms of a question without fiscal periods, section names or issuer."""
    content = _FISCAL_PERIOD.sub("", question.casefold())
    for pattern in _SECTION_REFERENCES.values():
        content = pattern.sub("", content)
    return _terms(content) - _terms(f"{issuer.name} {issuer.ticker}")


@contextmanager
def use_retrieval_method(method: RetrievalMethod) -> Iterator[None]:
    """Select the passage ranker for the current context, for evaluation."""
    if method not in RETRIEVAL_METHODS:
        raise ValueError(f"Unknown retrieval method: {method!r}.")
    token = _retrieval_method.set(method)
    try:
        yield
    finally:
        _retrieval_method.reset(token)


def retrieval_method() -> RetrievalMethod:
    return _retrieval_method.get()


def asks_for_price(question: str) -> bool:
    return bool(_PRICE_QUESTION.search(_FREE_CASH_FLOW.sub("", question)))


def asks_for_market_quote(question: str) -> bool:
    return bool(_MARKET_QUOTE.search(question))


def _priced_subject(clause: str, subject: set[str]) -> bool:
    normalized = _INSTALLATION.sub("install", clause)
    if not subject <= _terms(normalized):
        return False
    if _PRICE_AMOUNT.search(normalized) or _NO_CHARGE.search(normalized):
        return True
    return any(
        _terms(match["before"] or match["after"]) & subject
        for match in _FREE_ATTRIBUTE.finditer(normalized)
    )


def pricing_passages(
    passages: list[FilingPassage], question: str, issuer: Issuer
) -> list[FilingPassage]:
    # Keep product qualifiers and tie the price or no-charge language to the same clause.
    subject = (
        _terms(_INSTALLATION.sub("install", question))
        - _terms(f"{issuer.name} {issuer.ticker}")
        - _PRICE_WORDS
    )
    if not subject:
        return []
    return [
        passage
        for passage in passages
        if any(
            _priced_subject(clause, subject)
            for clause in _PRICE_CLAUSE.split(_FREE_CASH_FLOW.sub("", passage.text))
        )
    ]


def _broad_topic(question: str) -> FilingSection | None:
    if re.search(
        r"\b(make money|business model|business segments|products and services)\b",
        question,
    ):
        return "business"
    if re.fullmatch(r"what does .+ (?:do|sell)\??", question):
        return "business"
    if re.search(r"\b(?:main|major|key|biggest) risks\b|\brisk factors\b", question):
        return "risk_factors"
    if re.fullmatch(r"what risks does .+ face\??", question):
        return "risk_factors"
    return None


def requested_sections(question: str) -> set[FilingSection]:
    return {
        section
        for section, pattern in _SECTION_REFERENCES.items()
        if pattern.search(question)
    }


def compares_capabilities(question: str) -> bool:
    return bool(_CAPABILITY_COMPARISON.search(question))


def requested_fiscal_years(question: str) -> set[int]:
    return {
        int(year)
        for match in _FISCAL_YEAR_REQUEST.finditer(question)
        for year in match.groups()
        if year
    }


def filing_fiscal_year(document: RawDocument) -> int | None:
    match = _FISCAL_YEAR_TAG.search(document.content)
    if match:
        return int(match[1])
    years = {
        tag.get_text(strip=True)
        for tag in filing_dei_facts(document, "DocumentFiscalYearFocus")
    }
    if len(years) == 1:
        [year] = years
        if re.fullmatch(r"[0-9]{4}", year):
            return int(year)
    return None


def funding_sources(text: str) -> set[str]:
    return {
        name for name, pattern in _FINANCING_SOURCES.items() if pattern.search(text)
    }


def disclosed_funding_sources(
    question: str, passages: list[FilingPassage], issuer: Issuer | None
) -> set[str]:
    if issuer is None or not (
        _FINANCING_SCOPE.search(question) and _FINANCING.search(question)
    ):
        return set()
    subject = (
        _terms(question)
        - _terms(f"{issuer.name} {issuer.ticker}")
        - {
            "acquisition",
            "fund",
            "source",
            "financ",
            "funding",
            "funded",
            "finance",
            "financed",
        }
    )
    lists = (
        funding_sources(sentence)
        for passage in passages
        for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z])", passage.text)
        if _FINANCING_LIST.search(sentence) and subject & _terms(sentence)
    )
    return max(lists, key=len, default=set())


@dataclass(frozen=True)
class _QueryPlan:
    """The keyword ranker's reading of a question, shared with the BM25 ablation."""

    topic: FilingSection | None
    sections: set[FilingSection]
    query: set[str]
    financing: bool
    asks_percentage: bool
    capability_comparison: bool
    minimum_overlap: int
    asks_cash_sources: bool


def _plan_query(
    question: str,
    issuer: Issuer,
    sections: set[FilingSection] | None,
    original_question: str | None,
) -> _QueryPlan:
    question = question.casefold()
    topic = _broad_topic(question)
    sections = sections or requested_sections(question)
    if not sections and topic:
        sections = {topic}
    query = _query_terms(question, issuer)
    intent = original_question or question
    financing = bool(_FINANCING.search(intent))
    if financing:
        query |= {"fund", "financ"}
    if topic:
        query -= _BROAD_QUERY_WORDS
    # A couple of generic terms can overlap even when a specific detail is absent.
    minimum_overlap = min(len(query), max(2, math.ceil(len(query) / 2)))
    if sections:
        minimum_overlap = min(minimum_overlap, 2)
    return _QueryPlan(
        topic=topic,
        sections=sections,
        query=query,
        financing=financing,
        asks_percentage=bool(_PERCENT_QUESTION.search(intent)),
        capability_comparison=compares_capabilities(intent),
        minimum_overlap=minimum_overlap,
        asks_cash_sources={"cash", "source"} <= query,
    )


def _added_terms(passage: FilingPassage, plan: _QueryPlan) -> set[str]:
    """Terms the keyword ranker credits to a passage beyond its own words."""
    added = set()
    if plan.asks_cash_sources and _CASH_SOURCE_WORDING.search(passage.text):
        added.add("source")
    if plan.financing and _FINANCING.search(passage.text):
        added |= {"fund", "financ"}
    return added


def _adjust(
    score: float,
    passage: FilingPassage,
    terms: set[str],
    overlap: set[str],
    plan: _QueryPlan,
) -> float:
    """The keyword ranker's additive score adjustments, applied in its order.

    The constants were set against the keyword ranker's own scale, a sum of
    log1p(N / df) over matched terms.
    """
    if plan.financing and overlap - {"fund", "financ", "source"}:
        score += 2 * len(funding_sources(passage.text))
    if (
        plan.asks_percentage
        and len(overlap) >= 2
        and _PERCENT_DISCLOSURE.search(passage.text)
    ):
        score += 5
    if plan.capability_comparison and _INTRODUCED_FEATURES.search(passage.text):
        score += 4
    if plan.topic:
        score += 1 + len(terms & _TOPIC_TERMS[plan.topic])
    if plan.topic == "business" and _BUSINESS_OVERVIEW.search(passage.text.casefold()):
        score += 4
    if plan.topic == "risk_factors" and passage.text.casefold().startswith(
        (
            "the following summarizes",
            "our operations and financial results are subject",
        )
    ):
        score -= 4
    if passage.text.casefold().startswith(
        ("additional information", "for more information")
    ):
        score -= 3
    return score


def rank_passages(
    passages: list[FilingPassage],
    question: str,
    issuer: Issuer,
    *,
    preferred: set[str] | None = None,
    sections: set[FilingSection] | None = None,
    original_question: str | None = None,
) -> list[FilingPassage]:
    method = _retrieval_method.get()
    if method in _HYBRID_COMPONENTS:
        return rank_passages_hybrid(
            passages,
            question,
            issuer,
            components=_HYBRID_COMPONENTS[method],
            preferred=preferred,
            sections=sections,
            original_question=original_question,
        )
    if method == "dense":
        return rank_passages_dense(passages, question, issuer, sections=sections)
    if method != "keyword":
        rules, overlap, boosts = _BM25_CONFIGURATIONS[method]
        return rank_passages_bm25(
            passages,
            question,
            issuer,
            sections=sections,
            rules=rules,
            overlap_cutoff=overlap,
            boosts=boosts,
            preferred=preferred,
            original_question=original_question,
        )
    started = perf_counter_ns()
    # Diagnostics are recorded only while an evaluation is tracing retrieval.
    trace = current_filing()
    excluded: dict[str, ExclusionReason] = {}
    overlaps: dict[str, int] = {}
    plan = _plan_query(question, issuer, sections, original_question)
    corpus = []
    for passage in passages:
        if plan.sections and passage.section not in plan.sections:
            excluded[passage.id] = "section_filter"
            continue
        corpus.append((passage, _terms(passage.text) | _added_terms(passage, plan)))
    frequency = Counter(term for _, terms in corpus for term in terms)
    ranked = []
    for passage, terms in corpus:
        overlap = terms & plan.query
        priority = bool(preferred and passage.id in preferred)
        overlaps[passage.id] = len(overlap)
        if not priority and plan.topic is None and len(overlap) < plan.minimum_overlap:
            excluded[passage.id] = "overlap_cutoff"
            continue
        score = sum(
            math.log1p(len(corpus) / frequency[term]) for term in sorted(overlap)
        )
        score = _adjust(score, passage, terms, overlap, plan)
        if score > 0 or priority:
            ranked.append((priority, score, passage))
        else:
            excluded[passage.id] = "non_positive_score"
    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
    selected = [passage for _, _, passage in ranked[:MAX_PASSAGES]]
    if trace is not None:
        trace.attempts.append(
            RankingAttempt(
                query=question,
                minimum_overlap=plan.minimum_overlap,
                sections=sorted(plan.sections),
                ranked=[
                    RankedPassage(passage.id, score, overlaps[passage.id], priority)
                    for priority, score, passage in ranked
                ],
                excluded=excluded,
                selected=[passage.id for passage in selected],
                elapsed_ns=perf_counter_ns() - started,
            )
        )
    return selected


# Evaluation-only BM25 configurations: (domain rules, overlap cutoff, boosts).
_BM25_CONFIGURATIONS: dict[str, tuple[bool, bool, bool]] = {
    "bm25": (False, False, False),
    "bm25_rules": (True, False, False),
    "bm25_overlap": (False, True, False),
    "bm25_rules_overlap": (True, True, False),
    "bm25_rules_overlap_boosts": (True, True, True),
}


def rank_passages_bm25(
    passages: list[FilingPassage],
    question: str,
    issuer: Issuer,
    *,
    sections: set[FilingSection] | None = None,
    rules: bool = False,
    overlap_cutoff: bool = False,
    boosts: bool = False,
    preferred: set[str] | None = None,
    original_question: str | None = None,
) -> list[FilingPassage]:
    """Rank one filing's passages with Okapi BM25 for a controlled comparison.

    It shares the keyword ranker's inputs: the same candidate passages, the same
    tokeniser and stop words, the same query normalisation and any explicitly
    requested 10-K sections. The corpus for IDF and average length is the
    candidate passages of this one filing, as in the keyword ranker.

    With every option off this is plain BM25. The options add back the keyword
    ranker's own rules, unchanged, for the ablation study:

    - ``rules``: its scale-free domain rules. The broad-topic section
      restriction, the query rules (financing terms, cash-source wording,
      dropping broad words from topic questions) and priority for the
      ``preferred`` attributed explanations, which rank first and are kept even
      without a positive score.
    - ``overlap_cutoff``: its minimum word-overlap filter. With ``rules`` it
      keeps the keyword ranker's waivers for priority passages and topic
      questions; without them it applies to every passage.
    - ``boosts``: its additive score adjustments, which were set against a
      different score scale. Requires ``rules``.
    """
    if boosts and not rules:
        raise ValueError("Score adjustments depend on the domain rules' query plan.")
    started = perf_counter_ns()
    trace = current_filing()
    plan = _plan_query(question, issuer, sections, original_question) if rules else None
    if plan is None:
        sections = sections or requested_sections(question)
        query = _query_terms(question, issuer)
        minimum_overlap = min(len(query), max(2, math.ceil(len(query) / 2)))
        if sections:
            minimum_overlap = min(minimum_overlap, 2)
    else:
        sections, query, minimum_overlap = (
            plan.sections,
            plan.query,
            plan.minimum_overlap,
        )
    excluded: dict[str, ExclusionReason] = {}
    corpus = []
    for passage in passages:
        if sections and passage.section not in sections:
            excluded[passage.id] = "section_filter"
        else:
            corpus.append(passage)
    tokens = [_tokens(passage.text) for passage in corpus]
    terms = [set(words) for words in tokens]
    if plan is not None:
        # Credit the keyword ranker's added terms as one occurrence each.
        for position, passage in enumerate(corpus):
            added = sorted(_added_terms(passage, plan) - terms[position])
            tokens[position] = tokens[position] + added
            terms[position] |= set(added)
    index = Bm25Index.build(tokens)
    ordered_query = sorted(query)
    ranking = []
    for position, passage in enumerate(corpus):
        overlap = terms[position] & query
        priority = bool(plan and preferred and passage.id in preferred)
        waived = priority or (plan is not None and plan.topic is not None)
        if overlap_cutoff and not waived and len(overlap) < minimum_overlap:
            excluded[passage.id] = "overlap_cutoff"
            continue
        score = index.score(position, ordered_query) if query else 0.0
        if boosts:
            score = _adjust(score, passage, terms[position], overlap, plan)
        if score > 0 or priority:
            ranking.append((priority, score, position, len(overlap)))
        else:
            excluded[passage.id] = "non_positive_score"
    ranking.sort(key=lambda item: (not item[0], -item[1], item[2]))
    selected = [corpus[position] for _, _, position, _ in ranking[:MAX_PASSAGES]]
    if trace is not None:
        trace.attempts.append(
            RankingAttempt(
                query=question,
                minimum_overlap=minimum_overlap if overlap_cutoff else 0,
                sections=sorted(sections),
                ranked=[
                    RankedPassage(corpus[position].id, score, shared, priority)
                    for priority, score, position, shared in ranking
                ],
                excluded=excluded,
                selected=[passage.id for passage in selected],
                elapsed_ns=perf_counter_ns() - started,
            )
        )
    return selected


def rank_passages_dense(
    passages: list[FilingPassage],
    question: str,
    issuer: Issuer,
    *,
    sections: set[FilingSection] | None = None,
) -> list[FilingPassage]:
    """Rank one filing's passages by exact cosine similarity of embeddings.

    Evaluation-only. It receives the same candidate passages as plain BM25:
    everything after the price filter, restricted only to explicitly requested
    10-K sections, with none of the keyword ranker's rules. Each passage is
    embedded on its own, with its section label as the title; the question is
    embedded as written. There is no relevance threshold, so like plain BM25 it
    always returns up to four passages when any candidate exists.
    """
    started = perf_counter_ns()
    trace = current_filing()
    sections = sections or requested_sections(question)
    excluded: dict[str, ExclusionReason] = {}
    corpus = []
    for passage in passages:
        if sections and passage.section not in sections:
            excluded[passage.id] = "section_filter"
        else:
            corpus.append(passage)
    ranking: list[tuple[float, int]] = []
    if corpus:
        embedder = current_embedder()
        vectors = embedder.embed(
            [EmbeddingInput("query", question)]
            + [
                EmbeddingInput(
                    "document", passage.text, SECTION_LABELS[passage.section]
                )
                for passage in corpus
            ]
        )
        query, documents = vectors[0], vectors[1:]
        ranking = sorted(
            (
                (cosine(query, vector), position)
                for position, vector in enumerate(documents)
            ),
            key=lambda item: (-item[0], item[1]),
        )
    selected = [corpus[position] for _, position in ranking[:MAX_PASSAGES]]
    if trace is not None:
        trace.attempts.append(
            RankingAttempt(
                query=question,
                minimum_overlap=0,
                sections=sorted(sections),
                ranked=[
                    RankedPassage(corpus[position].id, score, 0, False)
                    for score, position in ranking
                ],
                excluded=excluded,
                selected=[passage.id for passage in selected],
                elapsed_ns=perf_counter_ns() - started,
            )
        )
    return selected


# Evaluation-only Reciprocal Rank Fusion. Equal weights, k = 60 (the value from
# Cormack, Clarke and Buettcher, 2009) and 20 candidates per retriever are
# initial experimental choices, not tuned parameters.
RRF_K = 60
FUSION_DEPTH = 20
_HYBRID_COMPONENTS: dict[str, tuple[RetrievalMethod, RetrievalMethod]] = {
    "hybrid_keyword_dense": ("keyword", "dense"),
    "hybrid_bm25f_dense": ("bm25_rules_overlap_boosts", "dense"),
}
_fusion_log: ContextVar[list[dict[str, object]] | None] = ContextVar(
    "fusion_log", default=None
)


@contextmanager
def record_fusion() -> Iterator[list[dict[str, object]]]:
    """Collect per-search fusion diagnostics, for evaluation."""
    log: list[dict[str, object]] = []
    token = _fusion_log.set(log)
    try:
        yield log
    finally:
        _fusion_log.reset(token)


def _component_ranking(
    method: RetrievalMethod,
    passages: list[FilingPassage],
    question: str,
    issuer: Issuer,
    **options,
) -> RankingAttempt:
    """Run one ranker unchanged and return its full ranking from a private trace."""
    scratch = FilingRetrieval(
        accession="",
        filing_url="",
        period_end=date.min,
        question=question,
        evidence_question=question,
        passages=passages,
        extraction_ns=0,
    )
    with record_retrieval() as trace, use_retrieval_method(method):
        trace.current = scratch
        rank_passages(passages, question, issuer, **options)
    [attempt] = scratch.attempts
    return attempt


def rank_passages_hybrid(
    passages: list[FilingPassage],
    question: str,
    issuer: Issuer,
    *,
    components: tuple[RetrievalMethod, ...],
    preferred: set[str] | None = None,
    sections: set[FilingSection] | None = None,
    original_question: str | None = None,
) -> list[FilingPassage]:
    """Fuse component rankings with equal-weight Reciprocal Rank Fusion.

    Each component runs exactly as it does alone, with its own candidate
    selection: the keyword ranker keeps its overlap cutoff, priority and topic
    rules, and dense retrieval keeps every candidate with no lexical filter. The
    top FUSION_DEPTH passages of each are fused by passage ID with score
    sum(1 / (RRF_K + rank)). Ties go to the passage with the better best rank
    in any component, then to document order. The passages returned are the
    original objects, so sections, URLs and anchors are unchanged.
    """
    started = perf_counter_ns()
    trace = current_filing()
    by_id = {passage.id: passage for passage in passages}
    if len(by_id) != len(passages):
        raise ValueError("Passage IDs must be unique within a filing to fuse rankings.")
    options = {
        "preferred": preferred,
        "sections": sections,
        "original_question": original_question,
    }
    attempts = [
        _component_ranking(method, passages, question, issuer, **options)
        for method in components
    ]
    lists = [[item.passage_id for item in a.ranked][:FUSION_DEPTH] for a in attempts]
    fusion_started = perf_counter_ns()
    scores: dict[str, float] = {}
    best: dict[str, int] = {}
    for ids in lists:
        for rank, passage_id in enumerate(ids, start=1):
            scores[passage_id] = scores.get(passage_id, 0.0) + 1 / (RRF_K + rank)
            best[passage_id] = min(best.get(passage_id, rank), rank)
    order = {passage.id: position for position, passage in enumerate(passages)}
    fused = sorted(scores, key=lambda pid: (-scores[pid], best[pid], order[pid]))
    selected = [by_id[passage_id] for passage_id in fused[:MAX_PASSAGES]]
    fusion_ns = perf_counter_ns() - fusion_started
    priority = {
        item.passage_id for a in attempts for item in a.ranked if item.preferred
    }
    excluded: dict[str, ExclusionReason] = {}
    for passage in passages:
        if passage.id in scores:
            continue
        reasons = {a.excluded.get(passage.id) for a in attempts}
        excluded[passage.id] = (
            "section_filter" if reasons == {"section_filter"} else "fusion_depth"
        )
    if (log := _fusion_log.get()) is not None:
        tops = [set(ids[:MAX_PASSAGES]) for ids in lists]
        log.append(
            {
                "components": list(components),
                "candidates": [len(ids) for ids in lists],
                "overlap_at_depth": len(set(lists[0]) & set(lists[1])),
                "overlap_at_4": len(tops[0] & tops[1]),
                "fused": len(fused),
                "selected_from": [sum(p.id in top for p in selected) for top in tops],
                "fusion_ns": fusion_ns,
                "component_ns": [a.elapsed_ns for a in attempts],
            }
        )
    if trace is not None:
        trace.attempts.append(
            RankingAttempt(
                query=question,
                minimum_overlap=0,
                sections=sorted({s for a in attempts for s in a.sections}),
                ranked=[
                    RankedPassage(pid, scores[pid], 0, pid in priority) for pid in fused
                ],
                excluded=excluded,
                selected=[passage.id for passage in selected],
                elapsed_ns=perf_counter_ns() - started,
            )
        )
    return selected
