import math
import re
from collections import Counter
from collections.abc import Iterator
from urllib.parse import quote, unquote

from bs4 import BeautifulSoup, Tag

from malamo.evidence import FilingPassage, FilingSection, Issuer
from malamo.sec import RawDocument, SecError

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
_BLOCK_NAMES = ("div", "p", "li", "h1", "h2", "h3", "h4", "h5", "h6")
_HIDDEN_STYLE = re.compile(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.I)
_MAX_FILING_BYTES = 24 * 1024 * 1024
_MAX_ITEM_HEADING_LENGTH = 220
_PASSAGE_LENGTH = 520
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


def _chunks(text: str) -> Iterator[str]:
    while len(text) > _PASSAGE_LENGTH:
        window = text[:_PASSAGE_LENGTH]
        split = max(window.rfind(punctuation + " ") + 1 for punctuation in ".!?")
        if split < _PASSAGE_LENGTH // 2:
            split = window.rfind(" ")
        split = _PASSAGE_LENGTH if split <= 0 else split
        yield text[:split].strip()
        text = text[split:].strip()
    if text:
        yield text


def extract_passages(document: RawDocument) -> list[FilingPassage]:
    """Read narrative text from SEC 10-K items 1, 1A, and 7."""
    if len(document.content) > _MAX_FILING_BYTES:
        raise SecError("The filing exceeds the 24 MiB document limit.")
    soup = BeautifulSoup(document.content, "html.parser")
    anchors = _toc_anchors(soup)
    for tag in soup.select(
        "head, script, style, template, noscript, nav, table, ix\\:header, ix\\:hidden, "
        "[hidden], [aria-hidden=true]"
    ) + soup.find_all(style=_HIDDEN_STYLE):
        if tag.parent is not None:
            tag.decompose()

    output = []
    seen = set()
    section: FilingSection | None = None
    section_url = document.source.url
    for block in soup.find_all(_BLOCK_NAMES):
        if block.find(_BLOCK_NAMES):
            continue
        text = _text(block)
        if not text:
            continue
        heading = (
            _ITEM_HEADING.fullmatch(text)
            if len(text) <= _MAX_ITEM_HEADING_LENGTH
            else None
        )
        if heading:
            section = _ITEMS.get(heading[1].upper())
            if section != _section_title(heading[2]):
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


def rank_passages(
    passages: list[FilingPassage], question: str, issuer: Issuer
) -> list[FilingPassage]:
    question = question.casefold()
    topic = _broad_topic(question)
    query = _terms(question) - _terms(f"{issuer.name} {issuer.ticker}")
    if topic:
        query -= _BROAD_QUERY_WORDS
    # A couple of generic terms can overlap even when a specific detail is absent.
    minimum_overlap = min(len(query), max(2, math.ceil(len(query) / 2)))
    corpus = [
        (passage, _terms(passage.text))
        for passage in passages
        if topic is None or passage.section == topic
    ]
    frequency = Counter(term for _, terms in corpus for term in terms)
    ranked = []
    for passage, terms in corpus:
        overlap = terms & query
        if topic is None and len(overlap) < minimum_overlap:
            continue
        score = sum(
            math.log1p(len(corpus) / frequency[term]) for term in sorted(overlap)
        )
        if topic:
            score += 1 + len(terms & _TOPIC_TERMS[topic])
        if topic == "business" and _BUSINESS_OVERVIEW.search(passage.text.casefold()):
            score += 4
        if topic == "risk_factors" and passage.text.casefold().startswith(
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
        if score > 0:
            ranked.append((score, passage))
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    return [passage for _, passage in ranked[:4]]
