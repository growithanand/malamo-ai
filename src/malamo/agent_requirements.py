"""What the original question asks for, fixed before the first model call.

The question is split into sub-questions and each becomes one or more
requirements with a stable ID. They are persisted with the run, so neither
the first decomposition nor a final answer can narrow the objective by
renaming or omitting a part. Gemini can add parts of its own, but it cannot
remove these. Each requirement is answered only by a validated finding bound
to evidence of the right kind, metric and fiscal period; there is no
catch-all requirement that any finding can satisfy.

Python recognizes only the structured fields that financial attribution
depends on: metrics, fiscal years (read after removing calendar dates, so a
cutoff is never a target), requests for management's explanation, and other
companies named in the question (from SEC's own ticker directory, a closed
list). Every other sub-question is kept verbatim as a requirement. Whether a
finding answers it is Gemini's judgment, expressed by linking the finding to
the requirement ID; Python checks that the finding is grounded.
"""

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel

from malamo.explanations import CAUSE_QUESTION, METRIC_PATTERNS
from malamo.published_text import not_offered

RequirementKind = Literal[
    "metric",
    "explanation",
    "definition",
    "disclosure",
    "issuer",
    "general",
]

METRIC_LABELS = {
    "revenue": "revenue",
    "operating_income": "operating income",
    "net_income": "net income",
    "operating_cash_flow": "operating cash flow",
    "capital_expenditure": "cash capital expenditure",
    "free_cash_flow": "free cash flow",
    "operating_margin": "operating margin",
    "net_margin": "net margin",
    "revenue_growth": "revenue growth",
}
# The question recognizer reuses the legacy patterns and adds plain-language
# terms the adaptive prompts use for the same reported metrics.
PROSE_PATTERNS = {
    **{m: p for m, p in METRIC_PATTERNS.items() if m != "net_sales"},
    "revenue": r"\b(?:revenues?|net sales|total sales)\b",
    "operating_cash_flow": (
        r"\b(?:operating cash flows?|cash from operations|cash generation|"
        r"cash generated|net operating cash|cash (?:from|flows? from|provided by|used in) "
        r"operating activities)\b"
    ),
    "capital_expenditure": (
        r"\b(?:capex|capital expenditures?|capital spending|capital investments?)\b"
    ),
}
_COMMENTARY = re.compile(
    r"\b(?:management|commentary|explain\w*|attribut\w*)\b|"
    r"\bwhat did\b.{0,80}\b(?:say|said|describe|cite)\b",
    re.I,
)
# "Waste Management" is a company, not a request for management's view.
_NAMED_MANAGEMENT = re.compile(
    r"\b(?!(?:Did|Does|Do|Has|Have|Is|Was|What|How|Why|Can|Could|Will|The)\b)"
    r"[A-Z][\w&]+ Management\b"
)
_DEFINITION = re.compile(r"\bdefin\w*\b", re.I)
_CHANGE = re.compile(
    r"\b(?:chang\w*|increas\w*|decreas\w*|declin\w*|grow\w*|grew|growth|ris\w*|"
    r"rose|fall\w*|fell|drop\w*|improv\w*|translate|compar\w*|affect\w*)\b",
    re.I,
)
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|"
    r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
)
# Calendar dates name a cutoff or a moment, never a fiscal target.
CALENDAR_DATE = re.compile(
    rf"\b(?:(?:19|20)\d{{2}}-\d{{1,2}}-\d{{1,2}}|\d{{1,2}}/\d{{1,2}}/(?:19|20)\d{{2}}|"
    rf"{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+(?:19|20)\d{{2}}|"
    rf"\d{{1,2}}\s+{_MONTH},?\s+(?:19|20)\d{{2}}|{_MONTH}\s+(?:19|20)\d{{2}})\b",
    re.I,
)
_RANGE = re.compile(r"(?<![\d$.])(20\d{2})\s?[-–/]\s?(\d{2})(?![\d-])")
_SHORT_FY = re.compile(r"\bFY\s?'?(\d{2})\b", re.I)
_YEAR = re.compile(r"(?<![\d$.,])(?:FY\s?)?(20\d{2})(?!\d|,\d)", re.I)
_SPLIT = re.compile(
    r"\?\s+|;\s*|,\s*(?:and|but|also|plus)\s+|"
    r"\s+and\s+(?=(?:how|what|who|whom|which|why|when|where|did|does|do|is|are|"
    r"was|were|has|have|can|could|should|will)\b)",
    re.I,
)
_LEGAL = re.compile(
    r"(?:\s*,?\s*\b(?:inc|incorporated|corp|corporation|co|company|ltd|limited|"
    r"plc|llc|lp|l\.p|n\.v|s\.a|ag|se|holdings?|group|the)\b\.?)+$",
    re.I,
)


class Requirement(BaseModel):
    id: str
    kind: RequirementKind
    text: str
    metric: str | None = None
    metrics: list[str] = []
    fiscal_years: list[int] = []
    causal: bool = False
    gap: str | None = None
    # The SEC directory entry of another company named in the question.
    issuer_cik: int | None = None


def prose_metrics(text: str) -> list[tuple[int, str]]:
    """Positions of metric mentions in free text, earliest first."""
    found = []
    for metric, pattern in PROSE_PATTERNS.items():
        for match in re.finditer(pattern, text, re.I):
            found.append((match.start(), metric))
    found.sort()
    return found


def without_dates(text: str) -> str:
    """Blank out calendar dates (cutoffs), keeping character positions."""
    return CALENDAR_DATE.sub(lambda m: " " * len(m[0]), text)


def year_mentions(text: str) -> list[tuple[int, int]]:
    """(position, fiscal year) for each fiscal-year mention, dates excluded.

    Recognizes "2025", "FY2025", "FY25" and "2024-25"/"2024/25"; a comma or
    other punctuation after the year does not hide it.
    """
    text = without_dates(text)
    found: dict[int, int] = {}
    for match in _RANGE.finditer(text):
        first = int(match[1])
        second = (first // 100) * 100 + int(match[2])
        if second == first + 1:
            found[match.start(1)] = first
            found[match.start(2)] = second
    for match in _SHORT_FY.finditer(text):
        found.setdefault(match.start(), 2000 + int(match[1]))
    for match in _YEAR.finditer(text):
        if not any(match.start() <= p < match.end() for p in found):
            found[match.start()] = int(match[1])
    return sorted(found.items())


def requested_years(question: str) -> list[int]:
    """Fiscal years named in the question, widened to a comparison pair when
    a single year is the later year of a change."""
    years = sorted({year for _, year in year_mentions(question)})
    if len(years) == 1 and _CHANGE.search(question):
        years = [years[0] - 1, years[0]]
    return years


def sub_questions(question: str) -> list[str]:
    return [part.strip(" ,.?") for part in _SPLIT.split(question) if part.strip(" ,.?")]


def _asks_commentary(text: str) -> bool:
    return bool(_COMMENTARY.search(_NAMED_MANAGEMENT.sub("", text)))


def question_requirements(question: str) -> list[Requirement]:
    metrics = list(dict.fromkeys(metric for _, metric in prose_metrics(question)))
    years = requested_years(question)
    if len({year for _, year in year_mentions(question)}) <= 1:
        # Growth in one year is the change in revenue into that year.
        metrics = [m for m in metrics if m != "revenue_growth"]
    # A named fiscal year asks for a reported figure as well.
    declined = None if years else not_offered(question)
    defined = []
    if _DEFINITION.search(question):
        # "How does X define free cash flow" asks for a definition, not a value.
        defined = [
            m
            for m in metrics
            if re.search(
                rf"defin\w*\s+(?:its\s+|the\s+)?(?:{PROSE_PATTERNS[m]})|"
                rf"(?:{PROSE_PATTERNS[m]})\s+(?:is\s+)?defin",
                question,
                re.I,
            )
        ]
    requirements: list[Requirement] = []

    def add(**fields) -> None:
        requirements.append(Requirement(id=f"R{len(requirements) + 1}", **fields))

    for metric in metrics:
        if metric in defined:
            continue
        label = METRIC_LABELS[metric]
        if len(years) >= 2:
            text = f"Change in {label} from fiscal {years[0]} to fiscal {years[-1]}"
        elif years:
            text = f"{label.capitalize()} for fiscal {years[0]}"
        elif declined:
            text = f"{label.capitalize()} in future periods"
        else:
            text = f"{label.capitalize()} for the periods in question"
        add(
            kind="metric",
            text=text,
            metric=metric,
            fiscal_years=years,
            gap=declined,
        )
    for metric in defined:
        add(
            kind="definition",
            text=f"Definition of {METRIC_LABELS[metric]}",
            metric=metric,
            metrics=[metric],
        )
    causal = bool(CAUSE_QUESTION.search(question))
    if causal or _asks_commentary(question):
        asked = [
            metric
            for clause in sub_questions(question)
            if CAUSE_QUESTION.search(clause) or _asks_commentary(clause)
            for _, metric in prose_metrics(clause)
        ]
        # "..., and why?" names no metric, so it covers every metric asked about.
        subjects = [m for m in metrics if m in (asked or metrics) and m not in defined]
        about = " and ".join(METRIC_LABELS[m] for m in subjects) or "the question"
        add(
            kind="explanation",
            text=(
                f"Management's explanation of {about}"
                if causal
                else f"Management's commentary on {about}"
            ),
            metrics=subjects,
            causal=causal,
        )
    # Every other sub-question is kept verbatim, so it cannot be dropped.
    # Gemini decides which grounded finding answers it.
    for clause in sub_questions(question):
        if prose_metrics(clause) or (
            requirements and (CAUSE_QUESTION.search(clause) or _asks_commentary(clause))
        ):
            continue
        add(
            kind="disclosure",
            text=f"{clause[0].upper()}{clause[1:]}",
            gap=not_offered(clause),
        )
    if not requirements:
        add(kind="general", text="Answer to the question as asked")
    return requirements


# The SEC issuer directory


@dataclass(frozen=True)
class DirectoryEntry:
    cik: int
    ticker: str
    title: str

    @property
    def core(self) -> str:
        title = re.sub(r"\s*/[A-Z]{2,}/?\s*$", "", self.title).strip()
        core = _LEGAL.sub("", title).strip(" ,.")
        return core or title

    @property
    def display(self) -> str:
        return f"{self.title} ({self.ticker})"


def read_directory(data: dict) -> list[DirectoryEntry]:
    """Entries from SEC company_tickers.json."""
    entries = []
    for row in data.values():
        try:
            entries.append(
                DirectoryEntry(
                    int(row["cik_str"]), str(row["ticker"]), str(row["title"])
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return entries


def name_pattern(name: str) -> str:
    """A regex for a company name, with or without the apostrophe in "Lowe's"."""
    return re.sub(r"(?i)(?<=\w)['’]?s\b", "['’]?s", re.escape(name))


def _name_key(name: str) -> str:
    joined = re.sub(r"(?<=\w)['’](?=s\b)", "", name.casefold())
    return re.sub(r"[\s\-]+", " ", joined)


@lru_cache(maxsize=8)
def _matchers(
    entries: tuple[DirectoryEntry, ...],
) -> tuple[
    re.Pattern[str] | None, dict[str, list[DirectoryEntry]], dict[str, DirectoryEntry]
]:
    by_core: dict[str, list[DirectoryEntry]] = {}
    for entry in entries:
        core = entry.core
        if len(core) >= 3:
            by_core.setdefault(_name_key(core), []).append(entry)
    tickers = {e.ticker: e for e in entries if len(e.ticker) >= 2}
    names = sorted(by_core, key=len, reverse=True)
    pattern = (
        re.compile(
            r"(?<![\w&])(?:"
            + "|".join(name_pattern(n).replace(r"\ ", r"[\s\-]+") for n in names)
            + r")(?![\w&])",
            re.I,
        )
        if names
        else None
    )
    return pattern, by_core, tickers


_TICKER = r"([A-Z][A-Z.\-]{0,5})(?![\w.\-])"
# A ticker counts only where it is written as one. Bare capitals are too often
# ordinary abbreviations (AI, IT, API, CRM, NET) that are also listed tickers.
_EXCHANGE_TICKER = re.compile(
    r"\b(?:NYSE|NASDAQ|Nasdaq|AMEX|ticker|symbol)\s*:?\s*" + _TICKER
)
_CASHTAG = re.compile(r"(?<![\w$])\$" + _TICKER)
_PAREN_TICKER = re.compile(r"\(\s*" + _TICKER + r"\s*\)")
_MINOR_WORDS = {"of", "and", "the", "for", "&"}


def _defines_abbreviation(before: str, token: str) -> bool:
    """Whether ``before (TOKEN)`` defines an abbreviation, as in
    "artificial intelligence (AI)", rather than naming a company's ticker."""
    words = re.findall(r"[^\W_][\w'.\-]*|&", before)
    if not words or not words[-1][0].isupper():
        return True
    letters = token.replace(".", "").replace("-", "")
    initials = [w[0].upper() for w in words if w.casefold() not in _MINOR_WORDS]
    return "".join(initials[-len(letters) :]) == letters


def _written_tickers(text: str) -> list[str]:
    found = [m[1] for m in _EXCHANGE_TICKER.finditer(text)]
    found += [m[1] for m in _CASHTAG.finditer(text)]
    found += [
        m[1]
        for m in _PAREN_TICKER.finditer(text)
        if not _defines_abbreviation(text[: m.start()], m[1])
    ]
    return found


def issuers_named(text: str, directory: list[DirectoryEntry]) -> list[DirectoryEntry]:
    """Directory entries named in ``text`` by name (capitalized) or by a ticker
    written as one: "Name (TICKER)", "NYSE: TICKER" or "$TICKER"."""
    if not directory:
        return []
    pattern, by_core, tickers = _matchers(tuple(directory))
    found: dict[int, DirectoryEntry] = {}
    if pattern is not None:
        for match in pattern.finditer(text):
            if not match[0][0].isupper():
                continue
            # "Visa's" is the possessive of Visa, not a company called Visas.
            owner = _name_key(re.sub(r"(?i)['’]s$", "", match[0]))
            for entry in by_core.get(owner) or by_core.get(_name_key(match[0]), []):
                found.setdefault(entry.cik, entry)
    for token in _written_tickers(text):
        entry = tickers.get(token)
        if entry is not None:
            found.setdefault(entry.cik, entry)
    return list(found.values())


def other_issuers(
    text: str,
    directory: list[DirectoryEntry],
    cik: int,
    aliases: list[str],
) -> list[DirectoryEntry]:
    """Companies named in ``text`` other than the run's issuer.

    A name shared with the run's issuer (an alias) is never another company.
    """
    own = {a.casefold() for a in aliases if a}
    return [
        entry
        for entry in issuers_named(text, directory)
        if entry.cik != cik and entry.core.casefold() not in own
    ]


def names_issuer(
    text: str, aliases: list[str], directory: list[DirectoryEntry], cik: int
) -> bool:
    if any(e.cik == cik for e in issuers_named(text, directory)):
        return True
    return any(
        re.search(rf"(?<![\w&]){name_pattern(a)}(?![\w&])", text, re.I)
        for a in aliases
        if len(a) >= 3
    )


__all__ = [
    "METRIC_LABELS",
    "PROSE_PATTERNS",
    "DirectoryEntry",
    "Requirement",
    "issuers_named",
    "name_pattern",
    "names_issuer",
    "other_issuers",
    "prose_metrics",
    "question_requirements",
    "read_directory",
    "requested_years",
    "sub_questions",
    "without_dates",
    "year_mentions",
]
