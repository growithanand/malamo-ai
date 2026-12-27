"""The finalization contract: financial claims, findings and answer coverage.

Gemini chooses which findings to make. Python decides what they may say:

* Every reported fact and calculation becomes a typed ``Claim`` bound to its
  evidence ID, issuer CIK, metric, figure type (a level for one fiscal year,
  or a change between two), verified fiscal period or comparison endpoints,
  unit and signed value.
* Every figure written in a finding's prose must bind to one directly cited
  claim, or to a dated input of a cited calculation, with its metric, the
  fiscal year written for it,
  the figure type its wording implies, its sign and direction, and its
  magnitude within display rounding. Citation order and unrelated matching
  numbers cannot satisfy the binding.
* The published text of a reported fact or calculation is rendered from the
  bound records, so an unchecked sentence never becomes a published figure.
  Gemini's wording is kept separately as ``stated``.
* Coverage of the original question is derived only from accepted findings
  and explicit gaps, never from a part name or a status Gemini declares.
"""

import re
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints

from malamo.agent_requirements import (
    CALENDAR_DATE,
    METRIC_LABELS,
    PROSE_PATTERNS,
    DirectoryEntry,
    Requirement,
    other_issuers,
    prose_metrics,
    year_mentions,
)
from malamo.agent_tools import RunScope, record_labels
from malamo.evidence import EvidenceRecord, Finding, FindingKind, PartCoverage
from malamo.published_text import text_issue

# Generous local limits: Gemini sees no length limits in its schema (they make
# the schema too complex to serve), so these only stop runaway output.
_Text = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
]
_Short = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
]
QUANTITATIVE = {"reported_fact", "calculation"}
# Findings grounded in filing text: each must quote a cited passage.
QUOTED = {"management_explanation", "filing_statement"}


class FindingDraft(BaseModel):
    kind: FindingKind
    text: _Text
    part: _Short
    evidence_ids: list[str] = Field(min_length=1, max_length=16)
    quote: Annotated[str, StringConstraints(max_length=2000)] | None = None
    requirement_ids: list[str] = Field(default_factory=list, max_length=16)


class PartDraft(BaseModel):
    part: _Short
    status: Literal["answered", "partial", "unknown"]
    requirement_id: str | None = None


# Typed financial claims


@dataclass(frozen=True)
class Claim:
    id: str
    cik: int
    metric: str
    figure: Literal["level", "change"]
    unit: str
    value: Decimal
    start: frozenset[int]
    end: frozenset[int]
    period_start: date | None
    period_end: date | None
    # An input of a cited calculation, not cited itself.
    implied: bool = False

    @property
    def labels(self) -> frozenset[int]:
        return self.start | self.end

    @property
    def sign(self) -> int:
        return (self.value > 0) - (self.value < 0)


# Rates that are the percentage change of a reported metric: "revenue
# growth of -20.2%" and "revenue fell 20.2%" state the same verified figure.
RATE_OF = {"revenue_growth": "revenue"}
_RATE_PATTERNS = {
    metric: re.compile(PROSE_PATTERNS[metric], re.I)
    for metric in RATE_OF
    if metric in PROSE_PATTERNS
}


def _base_metric(metric: str) -> tuple[str, bool]:
    """The reported metric a record measures, and whether it is a change."""
    for prefix in ("change_in_", "pct_change_in_"):
        if metric.startswith(prefix):
            return metric.removeprefix(prefix), True
    if metric in RATE_OF:
        return RATE_OF[metric], True
    return metric, False


def claim_of(
    record: EvidenceRecord, evidence: dict[str, EvidenceRecord]
) -> Claim | None:
    if record.kind not in QUANTITATIVE or record.value is None or not record.metric:
        return None
    metric, change = _base_metric(record.metric)
    inputs = sorted(
        (evidence[i] for i in record.inputs if i in evidence),
        key=lambda r: r.period_end or date.min,
    )
    if change and len(inputs) == 2:
        start = frozenset(record_labels(inputs[0], evidence))
        end = frozenset(record_labels(inputs[1], evidence))
    else:
        start = end = frozenset(record_labels(record, evidence))
    return Claim(
        id=record.id,
        cik=record.issuer_cik,
        metric=metric,
        figure="change" if change else "level",
        unit=record.unit or "",
        value=Decimal(record.value),
        start=start,
        end=end,
        period_start=inputs[0].period_end
        if change and len(inputs) == 2
        else record.period_start,
        period_end=record.period_end,
    )


def _claims(
    cited: list[EvidenceRecord], evidence: dict[str, EvidenceRecord]
) -> list[Claim]:
    """The cited claims, then the inputs that the cited calculations came from."""
    claims = [c for r in cited if (c := claim_of(r, evidence)) is not None]
    seen = {c.id for c in claims}
    for record in cited:
        for record_id in record.inputs:
            if record_id in seen or record_id not in evidence:
                continue
            seen.add(record_id)
            if (claim := claim_of(evidence[record_id], evidence)) is not None:
                claims.append(replace(claim, implied=True))
    return claims


def _amount(value: Decimal) -> str:
    return f"{value:,.0f}" if value == value.to_integral_value() else f"{value:,}"


def _money(value: Decimal, unit: str) -> str:
    sign = "-" if value < 0 else ""
    size = abs(value)
    if unit == "percent":
        # Published at two decimals; the verified line keeps every digit.
        return f"{value.quantize(Decimal('0.01')).normalize():f}%"
    if unit != "USD":
        return f"{sign}{_amount(size)} {unit}"
    if size >= 10**9:
        return f"{sign}${size / 10**9:,.3f} billion"
    if size >= 10**6:
        return f"{sign}${size / 10**6:,.1f} million"
    return f"{sign}${_amount(size)}"


def _period(labels: frozenset[int], end: date | None) -> str:
    if len(labels) == 1:
        return f"fiscal {next(iter(labels))}"
    return f"the fiscal year ended {end}"


def render(claim: Claim) -> str:
    """One plain sentence stating the claim, derived only from the record."""
    label = METRIC_LABELS.get(claim.metric, claim.metric.replace("_", " "))
    label = label[0].upper() + label[1:]
    if claim.figure == "level":
        return f"{label} was {_money(claim.value, claim.unit)} in {_period(claim.end, claim.period_end)}."
    verb = {1: "increased", -1: "decreased", 0: "was unchanged"}[claim.sign]
    by = "" if claim.sign == 0 else f" by {_money(abs(claim.value), claim.unit)}"
    return (
        f"{label} {verb}{by} from {_period(claim.start, claim.period_start)} "
        f"to {_period(claim.end, claim.period_end)}."
    )


def render_all(claims: list[Claim]) -> str:
    """Sentences for the cited claims; an amount and a percentage change of
    the same metric and years read as one sentence."""
    percents = {
        (c.metric, c.start, c.end): c
        for c in claims
        if c.figure == "change" and c.unit == "percent"
    }
    used: set[str] = set()
    sentences = []
    for claim in claims:
        if claim.id in used:
            continue
        key = (claim.metric, claim.start, claim.end)
        percent = percents.get(key)
        if (
            claim.figure == "change"
            and claim.unit == "USD"
            and claim.sign
            and percent is not None
            and percent.sign == claim.sign
            and percent.id not in used
        ):
            used |= {claim.id, percent.id}
            text = render(claim)
            by = f"by {_money(abs(claim.value), claim.unit)}"
            sentences.append(
                text.replace(by, f"{by} ({_money(abs(percent.value), 'percent')})", 1)
            )
            continue
        used.add(claim.id)
        sentences.append(render(claim))
    return " ".join(dict.fromkeys(sentences))


def verified_line(claim: Claim) -> str:
    return f"{render(claim)} ({_amount(claim.value)} {claim.unit}; {claim.id})"


# Reading figures out of prose

_NUMBER = re.compile(
    r"(?<![\w.])(?P<sign>[-−+])?(?P<cur>\$|USD\s?)?\s?(?P<sign2>[-−+])?"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?:\s?(?P<scale>trillion|billion|million|thousand|bn|b|m|k)\b)?"
    r"(?P<pct>\s?%|\s?percent\b)?",
    re.I,
)
_SCALES = {
    "trillion": 10**12,
    "billion": 10**9,
    "bn": 10**9,
    "b": 10**9,
    "million": 10**6,
    "m": 10**6,
    "thousand": 10**3,
    "k": 10**3,
}
_CLAUSE = re.compile(
    r"[;:]\s|(?<!\bvs)(?<!\bCo)(?<!\bInc)(?<!\bCorp)\.\s|,\s|\b(?:and|while|whereas|but|although|so|because|as)\b",
    re.I,
)
_UP = re.compile(
    r"\b(?:increas\w*|rose|rise[sn]?|rising|grew|grow(?:s|ing|th)?|higher|"
    r"improv\w*|gain\w*|expand\w*|stronger|up)\b",
    re.I,
)
_DOWN = re.compile(
    r"\b(?:decreas\w*|fell|fall(?:s|ing)?|declin\w*|lower|drop\w*|reduc\w*|"
    r"weaker|shr[ai]nk\w*|contract\w*|(?<!break )(?<!breaks )(?<!broken )down)\b",
    re.I,
)
# Negation applies to the next word or the one after ("did not rise",
# "not significantly lower"), never across a clause.
_NEGATED = re.compile(
    r"\b(?:not|no|never)\s+(?:\w+\s+)?$|n't\s+(?:\w+\s+)?$",
    re.I,
)
# Wider than the pattern that ranks filing passages: "driven primarily by".
_STATES_CAUSE = re.compile(
    r"\b(?:due (?:\w+ly )?to|driven (?:\w+ly )?by|because|"
    r"attributable (?:\w+ly )?to|owing to|result(?:ed|ing)? (?:\w+ly )?from|"
    r"reflect(?:s|ed|ing))\b",
    re.I,
)
# "Not due to weaker earnings" and "rather than a decline in core earnings"
# rule out a cause. They do not say whether earnings changed.
_RULED_OUT = re.compile(
    r"\b(?:rather than|not\s+(?:\w+\s+)?(?:(?:driven|caused|explained)\s+by|"
    r"(?:due|attributable)\s+to|because\s+of|the\s+result\s+of))\s+(?:[\w-]+\s+){0,3}$",
    re.I,
)
# What follows gives the reason for a change: "attributed the decline in operating
# cash flow to higher tax payments".
_CAUSE = re.compile(
    _STATES_CAUSE.pattern + r"|\b(?:caused|explained) (?:\w+ly )?by\b|"
    r"\battribut(?:ed|es|ing)\b.*?\bto\b(?!\s+[$\d])",
    re.I,
)
# "11.61 cents of each dollar of revenue as net income" is a net margin.
_CENTS = re.compile(
    r"([\d.]+) cents (?:of|from|on|for) (?:each|every) dollar of (?:its )?"
    r"(?:revenue|sales) (?:as|into) (net|operating) (?:income|profit)\b",
    re.I,
)
_PRONOUN = re.compile(r"\s*(?:it|this|that|these|which|the)\b", re.I)
_CHANGE_CUE = re.compile(r"\b(?:chang\w*|difference|delta|swing)\b", re.I)
_LEVEL_LEAD = re.compile(
    r"\b(?:to|from|at|of|was|were|is|are|totaled|totalled|reached|reported|"
    r"generated|spent|recorded|posted|earned|had|leaving)\s*$",
    re.I,
)
# "rose 17%" or "fell sharply 20%": the verb governs the figure after it.
_VERB_LEAD = re.compile(
    r"\b(?:rose|rise|risen|grew|grow|grown|increas(?:ed|e|es|ing)|fell|fall|fallen|"
    r"declin(?:ed|e|es|ing)|decreas(?:ed|e|es|ing)|dropp?(?:ed|s|ing)?|gained|shrank|"
    r"up|down)\s+(?:\w+ly\s+|an?\s+)?$",
    re.I,
)
_CHANGE_TAIL = re.compile(
    r"\)?\s*(?:increase|decrease|decline|rise|drop|gain|fall|reduction|change)\b", re.I
)
# "$9.6 billion in operating cash flow" names the metric after the figure.
_METRIC_TAIL = re.compile(
    r"\)?\s*(?:\([^()]*\)\s*)?"
    r"(?:(?:increase|decrease|decline|rise|drop|gain|fall|reduction|change|"
    r"improvement)\s+)?(?:in|of)\s+(?:its\s+|total\s+|the\s+)?",
    re.I,
)
_SPENT_TAIL = re.compile(r"\s*on\s+(?:its\s+)?", re.I)
_SPENT = re.compile(r"\bspen[dt]\w*\s*$", re.I)
# "(57% vs. 36%)" lists one figure for each of two metrics named before it.
_PAIR = re.compile(r"\([^()]*?\s(?:vs\.?|versus|against)\s[^()]*\)", re.I)
_ASIDE = re.compile(r"\([^()]*\)")
_RESTATED = re.compile(r"\s*\(\s*")
# After these a direction word is a verb or noun of its own. In "higher tax
# payments" it describes something the text does not measure.
_STANDS_ALONE = re.compile(
    r"\s*(?:$|[\d$+(−-]|(?:by|to|from|was|is|year|over|sharply|significantly|"
    r"slightly|modestly|steeply|much|more|faster|slower|only|than|again|at|"
    r"primarily|(?:in|for)\s+(?:fiscal|FY|20\d\d))\b)",
    re.I,
)
_RANGE_LEAD = re.compile(r"\b(from|to)\s*$", re.I)
_IN_YEAR = re.compile(r"\s+(?:in|for)\s+(?:fiscal\s+)?(?:year\s+)?20\d{2}\b", re.I)
# "In fiscal 2024," before the clause that it dates.
_OPENING = re.compile(r"\s*(?:in|for|during)\s+[^,;$%]*", re.I)
_FROM_TO = re.compile(
    r"\bfrom\s+(?:fiscal\s+)?(?:year\s+)?(20\d{2})\s+to\s+(?:fiscal\s+)?"
    r"(?:year\s+)?(20\d{2})\b",
    re.I,
)
_BY_LEAD = re.compile(
    r"\b(?:by|(?:an? )?(?:increase|decrease|decline|rise|drop|gain|reduction|"
    r"growth|fall|change|improvement|deterioration) of)\s*$",
    re.I,
)
_ARITHMETIC_CAUSE = re.compile(
    r"\b(?:due to|driven by|attributable to|because of|as a result of|owing to|"
    r"caused by)\b",
    re.I,
)
# A year right after a figure dates it: "$88.1 billion in fiscal 2024".
_DATES_FIGURE = re.compile(
    r"\s*\)?\s*(?:in|for|during)\s+(?:the\s+)?(?:fiscal\s+)?(?:year\s+)?", re.I
)
# A year after "from" is the base of a change: "up 19% from fiscal 2024".
_BASE_YEAR = re.compile(r"\bfrom\s+(?:the\s+)?(?:fiscal\s+)?(?:year\s+)?$", re.I)
# "Cash conversion" is operating cash flow as a share of net income.
_CONVERSION = re.compile(r"\bcash conversion\b(?!\s+cycle)", re.I)
_REFERENCE = re.compile(r"\brelative to\s+(?:its\s+|the\s+)?$", re.I)
_BROAD = re.compile(
    r"\b(?:financial (?:position|health|strength)|financially (?:stronger|weaker|"
    r"healthier|sound)|balance sheet (?:strength|weakness)|solvency|creditworth\w*)\b",
    re.I,
)
_QUALIFIED = re.compile(
    r"\b(?:not|cannot|can't|does not|do not|alone|limited|insufficient|only)\b", re.I
)


@dataclass
class _Number:
    value: Decimal
    tolerance: Decimal
    percent: bool
    sign: int
    position: int
    end: int
    digits: int


def _numbers(text: str) -> list[_Number]:
    """Monetary amounts and percentages; years and small counts are skipped."""
    years = {position for position, _ in year_mentions(text)}
    found = []
    for match in _NUMBER.finditer(text):
        if match.start("num") in years or match.start() in years:
            continue
        raw = match["num"].replace(",", "")
        try:
            number = Decimal(raw)
        except InvalidOperation:
            continue
        scale = _SCALES.get((match["scale"] or "").lower(), 1)
        percent = bool(match["pct"])
        if not (match["cur"] or match["scale"] or percent):
            if number == number.to_integral_value() and (
                number < 1000 or (1900 <= number <= 2100 and "," not in match["num"])
            ):
                continue  # counts such as "five segments" or a bare year
        signed = match["sign"] or match["sign2"] or ""
        sign = 1 if signed == "+" else -1 if signed in {"-", "−"} else 0
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        unit = Decimal(10) ** -decimals
        found.append(
            _Number(
                number * scale,
                unit * scale / 2,
                percent,
                sign,
                match.start(),
                match.end(),
                len(raw.replace(".", "").strip("0")),
            )
        )
    return found


def _clauses(text: str) -> list[str]:
    return [part for part in _CLAUSE.split(text) if part and part.strip()]


def _nearest(position: int, items: list[tuple[int, Any]]) -> Any:
    if not items:
        return None
    return min(items, key=lambda item: abs(item[0] - position))[1]


def _dated(
    clause: str, numbers: list[_Number], years: list[tuple[int, int]]
) -> dict[int, tuple[int, int]]:
    """The year written directly after a figure, by the figure's position."""
    return {
        number.position: mention
        for mention in years
        for number in numbers
        if _DATES_FIGURE.fullmatch(clause, number.end, mention[0])
    }


def _level_year(
    clause: str,
    number: _Number,
    years: list[tuple[int, int]],
    numbers: list[_Number] | None = None,
) -> tuple[int | None, int | None]:
    """The year written for an annual figure, or else the earlier year that
    the figure is compared with."""
    dated = _dated(clause, numbers or [number], years)
    if number.position in dated:
        return dated[number.position][1], None
    # A year that dates another figure says nothing about this one.
    years = [y for y in years if y not in dated.values()]
    base = [
        (position, year)
        for position, year in years
        if position > number.position and _BASE_YEAR.search(clause[:position])
    ]
    own = _nearest(number.position, [y for y in years if y not in base])
    return own, None if own is not None else _nearest(number.position, base)


def _outside_asides(
    clause: str, position: int, mentions: list[tuple[int, str]]
) -> list[tuple[int, str]]:
    """Mentions that are not in a bracket ``position`` is outside of.

    "Free cash flow (operating cash flow less capital expenditure) was $5
    million" is about free cash flow.
    """
    asides = [m.span() for m in _ASIDE.finditer(clause)]
    return [
        mention
        for mention in mentions
        if not any(
            start < mention[0] < end and not start < position < end
            for start, end in asides
        )
    ]


def _metric_of(
    clause: str,
    number: _Number,
    mentions: list[tuple[int, str]],
    carried: str | None,
) -> tuple[str | None, int | None]:
    """The metric a figure is written for, and where it is named."""
    mentions = _outside_asides(clause, number.position, mentions)
    before = [m for m in mentions if m[0] < number.position]
    after = [m for m in mentions if m[0] > number.position]
    if after:
        position, metric = after[0]
        if _METRIC_TAIL.fullmatch(clause, number.end, position) or (
            _SPENT_TAIL.fullmatch(clause, number.end, position)
            and _SPENT.search(clause[: number.position])
        ):
            return metric, position
    for pair in _PAIR.finditer(clause):
        named = [m for m in before if m[0] < pair.start()]
        if pair.start() < number.position < pair.end() and len(named) >= 2:
            first = not re.search(
                r"\b(?:vs|versus|against)\b", clause[pair.start() : number.position]
            )
            position, metric = named[-2 if first else -1]
            return metric, position
    if before:
        return before[-1][1], before[-1][0]
    if after:
        return after[0][1], after[0][0]
    return carried, None


def _fiscal_dates(text: str, claims: list[Claim]) -> str:
    """Write the end date of a cited fiscal year as that fiscal year.

    A year that ends on January 31, 2025 can be fiscal 2024.
    """
    labels = {c.period_end: c.end for c in claims if c.period_end and len(c.end) == 1}
    labels |= {
        c.period_start: c.start
        for c in claims
        if c.figure == "change" and c.period_start and len(c.start) == 1
    }

    def replace_date(match: re.Match[str]) -> str:
        for style in ("%B %d %Y", "%b %d %Y", "%d %B %Y", "%Y-%m-%d"):
            try:
                day = datetime.strptime(match[0].replace(",", ""), style).date()
            except ValueError:
                continue
            if day in labels:
                return f"fiscal {next(iter(labels[day]))}"
        return match[0]

    return CALENDAR_DATE.sub(replace_date, text)


def _conversion_trend(claims: list[Claim]) -> int:
    """Direction of operating cash flow to net income between the first and
    last period that both metrics have, or 0 if it cannot be determined."""
    values = {
        (c.metric, c.period_end): c.value
        for c in claims
        if c.figure == "level" and c.period_end
    }
    shares = [
        values["operating_cash_flow", end] / income
        for (metric, end), income in sorted(values.items(), key=lambda v: v[0][1])
        if metric == "net_income"
        and income > 0
        and ("operating_cash_flow", end) in values
    ]
    if len(shares) < 2:
        return 0
    return (shares[-1] > shares[0]) - (shares[-1] < shares[0])


def _directions(clause: str) -> list[tuple[int, int, bool]]:
    found = []
    for pattern, sign in ((_UP, 1), (_DOWN, -1)):
        for match in pattern.finditer(clause):
            if _RULED_OUT.search(clause[: match.start()]):
                continue
            negated = bool(_NEGATED.search(clause[: match.start()]))
            found.append((match.start(), sign, negated))
    return sorted(found)


def _allowed(sign: int, negated: bool) -> set[int]:
    return {-sign, 0} if negated else {sign}


def _figure(
    clause: str, number: _Number, directions: list
) -> Literal["level", "change"] | None:
    """What the wording says a figure is, or None if it fits both."""
    before = clause[: number.position]
    cue = bool(_CHANGE_CUE.search(clause))
    if cue or _BY_LEAD.search(before):
        return "change"
    if _LEVEL_LEAD.search(before):
        return "level"
    if (
        _VERB_LEAD.search(before)
        or _CHANGE_TAIL.match(clause, number.end)
        or (number.percent and number.sign)
    ):
        return "change"
    return None if directions else "level"


def _label(metric: str | None) -> str:
    return METRIC_LABELS.get(metric or "", metric or "the cited figure")


def _trend(metric: str, claims: list[Claim]) -> tuple[int, Claim | None]:
    for claim in claims:
        if claim.figure == "change" and claim.metric == metric and claim.sign:
            return claim.sign, claim
    levels = sorted(
        (
            c
            for c in claims
            if c.figure == "level" and c.metric == metric and c.period_end
        ),
        key=lambda c: c.period_end,  # type: ignore[arg-type, return-value]
    )
    if len(levels) >= 2 and levels[0].period_end != levels[-1].period_end:
        delta = levels[-1].value - levels[0].value
        return (delta > 0) - (delta < 0), None
    return 0, None


def _is_endpoint(claim: Claim, claims: list[Claim], word: str) -> bool:
    """Whether "from" or "to" names the start or end of a cited change."""
    return any(
        c.figure == "change"
        and not c.implied
        and c.metric == claim.metric
        and claim.period_end == (c.period_start if word == "from" else c.period_end)
        for c in claims
        if word
    )


def bind_text(
    text: str, claims: list[Claim], passage_text: str, *, figures: bool = True
) -> str | None:
    """Bind each figure and direction word in ``text`` to a cited claim.

    With ``figures=False`` only the direction words are checked.

    Returns the first problem found, or None when every figure binds.
    """
    passage_numbers = _numbers(passage_text) if passage_text else []
    text = _CENTS.sub(r"\1% \2 margin", _fiscal_dates(text, claims))
    for match in _FROM_TO.finditer(text):
        if int(match[1]) > int(match[2]):
            return f"compares fiscal {match[1]} with the earlier fiscal {match[2]}"
    carried: str | None = None
    carried_figure: str | None = None
    named: list[str] = []
    endpoint: tuple[str, list[date], str | None] | None = None
    # Years that introduce the text rather than date one figure.
    context: set[int] = set()
    if len(only := {year for _, year in year_mentions(text)}) == 1:
        context = only
    opening: int | None = None
    for clause in _clauses(text):
        clause_figure: str | None = None
        rate_spans = [
            (match.start(), match.end())
            for pattern in _RATE_PATTERNS.values()
            for match in pattern.finditer(clause)
        ]
        mentions = [
            (position, RATE_OF.get(metric, metric))
            for position, metric in prose_metrics(clause)
        ]
        rate_positions = {start for start, _ in rate_spans}
        years = year_mentions(clause)
        directions = [
            d
            for d in _directions(clause)
            if not any(start <= d[0] < end for start, end in rate_spans)
        ]
        metric_here = mentions[0][1] if mentions else carried
        asides = [m.span() for m in _ASIDE.finditer(clause)]
        named += [metric for _, metric in mentions]
        numbers = _numbers(clause)
        dating = _dated(clause, numbers, years).values()
        context |= {
            year for mention in years if mention not in dating for year in mention[1:]
        }
        opened, opening = opening, None
        if not numbers and not mentions and len({y for _, y in years}) == 1:
            if _OPENING.fullmatch(clause.rstrip(" ,")):
                opening = years[0][1]
        previous: _Number | None = None
        # Figures of a passage, such as a tax expense that SEC data does not hold.
        quoted: list[int] = []
        for number in numbers if figures else []:
            restated = (
                previous is not None
                and _RESTATED.fullmatch(clause, previous.end, number.position)
                and previous.percent == number.percent
                and abs(previous.value - number.value)
                <= max(previous.tolerance, number.tolerance)
                and number.sign in {0, previous.sign}
            )
            previous = number
            if restated:
                continue
            metric, mention = _metric_of(clause, number, mentions, carried)
            if not any(start < number.position < end for start, end in asides):
                metric_here = metric
            figure = _figure(clause, number, directions)
            if number.percent and mention in rate_positions:
                figure = "change"
                near_direction = any(
                    abs(d[0] - number.position) <= 60 for d in directions
                )
                if not number.sign and not near_direction:
                    # "Growth was 20.2%" asserts an increase; "negative
                    # growth" or "-20.2%" a decrease.
                    negative = re.search(
                        r"\bnegative\b",
                        clause[max(0, number.position - 40) : number.position],
                        re.I,
                    )
                    number = replace(number, sign=-1 if negative else 1)
            elif (
                carried_figure == "change"
                and not directions
                and not _CHANGE_CUE.search(clause)
                and not _LEVEL_LEAD.search(clause[: number.position])
            ):
                # "fell by $13.3 million, or 20.2%" or "operating income rose
                # 17.4% and net income 15.5%": a clause without its own verb
                # continues the previous change.
                figure = "change"
            clause_figure = figure
            year, base_year = _level_year(clause, number, years, numbers)
            if (
                opened
                and not years
                and number is numbers[0]
                and not _RANGE_LEAD.search(clause[: number.position])
            ):
                year = opened
            near = [d for d in directions if abs(d[0] - number.position) <= 60]
            direction = _nearest(number.position, [(d[0], d) for d in near])
            year_set = {y for _, y in years}
            lead = _RANGE_LEAD.search(clause[: number.position])
            range_word = lead[1].lower() if lead else ""

            def fits(
                claim: Claim,
                *,
                check_metric: bool = True,
                check_figure: bool = True,
                check_year: bool = True,
                check_sign: bool = True,
            ) -> bool:
                if (claim.unit == "percent") != number.percent:
                    return False
                if abs(abs(claim.value) - number.value) > number.tolerance + Decimal(
                    "1e-9"
                ):
                    return False
                if check_metric and metric and claim.metric != metric:
                    return False
                if check_figure and figure and claim.figure != figure:
                    return False
                if check_year:
                    if claim.figure == "level":
                        if year is not None and year not in claim.end:
                            return False
                        if base_year is not None and max(claim.end) <= base_year:
                            return False
                        if (
                            claim.implied
                            and year is None
                            and not claim.end & context
                            and not _is_endpoint(claim, claims, range_word)
                        ):
                            return False
                    if claim.figure == "change" and year_set:
                        if not year_set <= claim.labels:
                            return False
                        if len(year_set) >= 2 and not (
                            min(year_set) in claim.start and max(year_set) in claim.end
                        ):
                            return False
                if check_sign:
                    if number.sign and claim.sign != number.sign:
                        return False
                    # An explicit sign states the direction on its own.
                    if (
                        not number.sign
                        and claim.figure == "change"
                        and direction is not None
                        and claim.sign
                        and claim.sign not in _allowed(direction[1], direction[2])
                    ):
                        return False
                return True

            bound = [c for c in claims if fits(c)]
            if bound:
                word = range_word
                levels = [c.period_end for c in bound if c.figure == "level"]
                if endpoint and word and word != endpoint[0] and levels:
                    starts, ends = (
                        (endpoint[1], levels) if word == "to" else (levels, endpoint[1])
                    )
                    if min(starts) >= max(ends) and metric == endpoint[2]:
                        return f"reverses the start and end of {_label(metric)}"
                endpoint = (word, levels, metric) if word and levels else None
                continue
            # A figure of the cited records must be used as what it is, even if
            # the same number also appears somewhere in a cited passage.
            misused = number.digits >= 3 and any(
                fits(
                    c,
                    check_metric=False,
                    check_figure=False,
                    check_year=False,
                    check_sign=False,
                )
                for c in claims
            )
            if not misused and any(
                n.percent == number.percent
                and abs(n.value - number.value) <= number.tolerance + Decimal("1e-9")
                for n in passage_numbers
            ):
                if (
                    _RANGE_LEAD.search(clause[: number.position])
                    and _IN_YEAR.match(clause, number.end)
                    and any(c.metric == metric and c.figure == "level" for c in claims)
                ):
                    return (
                        f"gives {_label(metric)} a start or end value that is not the "
                        "reported figure"
                    )
                quoted.append(number.position)
                continue
            written = _money(
                number.value * (number.sign or 1),
                "percent" if number.percent else "USD",
            )
            if wrong := [c for c in claims if fits(c, check_year=False)]:
                if wrong[0].figure == "level" and year is None:
                    return (
                        f"states {written} without its own fiscal year; the figure is "
                        f"for {_period(wrong[0].end, wrong[0].period_end)}"
                    )
                return (
                    f"assigns {written} to fiscal {year}, but the cited figure is for "
                    f"{_period(wrong[0].end, wrong[0].period_end)}"
                    if wrong[0].figure == "level"
                    else f"states the wrong comparison years for {_label(metric)}"
                )
            if wrong := [c for c in claims if fits(c, check_figure=False)]:
                return (
                    f"presents the {_label(wrong[0].metric)} change ({written}) as an "
                    "annual amount"
                    if wrong[0].figure == "change"
                    else f"presents an annual {_label(wrong[0].metric)} amount as a change"
                )
            if wrong := [c for c in claims if fits(c, check_sign=False)]:
                return (
                    f"states the wrong direction or sign for {_label(metric)} (the "
                    f"verified change is {_amount(wrong[0].value)} {wrong[0].unit})"
                )
            if wrong := [c for c in claims if fits(c, check_metric=False)]:
                return (
                    f"attributes a figure to {_label(metric)} that belongs to "
                    f"{_label(wrong[0].metric)}"
                )
            return (
                f"states a figure ({written}) that the cited evidence does not support"
            )
        conversions = [(m.start(), None) for m in _CONVERSION.finditer(clause)]
        subjects = [
            m for m in mentions if not _REFERENCE.search(clause[: m[0]])
        ] + conversions
        cause = _CAUSE.search(clause)
        for position, sign, negated in directions:
            if conversions and _nearest(position, subjects) is None:
                trend = _conversion_trend(claims)
                if not trend and not _CONVERSION.search(passage_text):
                    return (
                        "states a direction for cash conversion that the cited "
                        "evidence does not establish"
                    )
                if trend and trend not in _allowed(sign, negated):
                    return "states the wrong direction for cash conversion"
                continue
            near = _outside_asides(clause, position, subjects or mentions)
            if re.search(r"\bcash flow\s+$", clause[:position], re.I):
                # "The cash flow decline was not driven by weaker earnings."
                near = [m for m in near if m[0] < position]
            if cause:
                # A reason and the change it explains are about different things.
                before = position < cause.end()
                near = [m for m in near if (m[0] < cause.end()) == before]
            metric = _nearest(position, near)
            if metric is None:
                word = (_UP if sign > 0 else _DOWN).match(clause, position)
                if word and not _STANDS_ALONE.match(clause, word.end()):
                    continue
                if (
                    word
                    and any(0 <= p - word.end() <= 6 for p in quoted)
                    and clause[:position].strip()
                    and not _PRONOUN.match(clause)
                ):
                    # "Income tax expense declined to $713 million."
                    continue
                # "This increase" can refer to any metric named so far.
                trends = {_trend(m, claims)[0] for m in named}
                if 0 in trends or trends & _allowed(sign, negated):
                    continue
                metric = carried
            if metric is None:
                continue
            trend, change = _trend(metric, claims)
            if trend and trend not in _allowed(sign, negated):
                detail = (
                    f" (the verified change is {_amount(change.value)} {change.unit})"
                    if change
                    else ""
                )
                return f"states the wrong direction for {_label(metric)}{detail}"
        carried = metric_here
        carried_figure = clause_figure
    return None


# Reported once for the whole company, unlike revenue or operating income,
# which filings also report by segment.
_COMPANY_WIDE = {"net_income", "operating_cash_flow", "free_cash_flow"}
_STATES_LEVEL = re.compile(
    r"[^$\d]*(?:(?:fiscal|FY|year)\s?)*(?:20\d{2}\s+)?"
    r"(?:was|were|is|totall?ed|reached)\s*(?:a record\s*)?",
    re.I,
)


def _reported_conflict(text: str, known: list[Claim]) -> str | None:
    """A company-wide amount that contradicts the figure in the SEC data.

    Text from a filing passage can support a figure, so without this check a
    passage could replace a reported amount with another one.
    """
    for clause in _clauses(text):
        years = year_mentions(clause)
        for number in _numbers(clause):
            before = [
                (position, metric)
                for position, metric in prose_metrics(clause)
                if position < number.position
            ]
            if number.percent or not before or before[-1][1] not in _COMPANY_WIDE:
                continue
            position, metric = before[-1]
            if (
                not _STATES_LEVEL.fullmatch(clause, position, number.position)
                or _figure(clause, number, _directions(clause)) != "level"
            ):
                continue
            year, _ = _level_year(clause, number, years)
            reported = [
                c
                for c in known
                if c.figure == "level"
                and c.metric == metric
                and (year is None or year in c.end)
            ]
            if reported and not any(
                abs(abs(c.value) - number.value) <= number.tolerance for c in reported
            ):
                return (
                    f"states {_money(number.value, 'USD')} for {_label(metric)}, which "
                    "contradicts the reported figure"
                )
    return None


def _normalize(text: str) -> str:
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip().casefold()


def finding_issue(
    finding: FindingDraft,
    evidence: dict[str, EvidenceRecord],
    scope: RunScope,
    directory: list[DirectoryEntry] | None = None,
) -> str | None:
    unknown = [i for i in finding.evidence_ids if i not in evidence]
    if unknown:
        return f"cites unknown evidence {', '.join(unknown)}"
    cited = [evidence[i] for i in finding.evidence_ids]
    if any(r.issuer_cik != scope.issuer.cik for r in cited) or any(
        r.period_end and r.period_end > scope.as_of for r in cited
    ):
        return "cites evidence outside the run's issuer or cutoff"
    if directory:
        named = other_issuers(finding.text, directory, scope.issuer.cik, scope.aliases)
        if named:
            return (
                f"attributes the claim to {named[0].display}, but the cited evidence "
                f"is for {scope.issuer.name} ({scope.issuer.ticker})"
            )
    kinds = {r.kind for r in cited}
    if finding.kind == "reported_fact" and "reported_fact" not in kinds:
        return "a reported fact must cite a reported SEC figure"
    if finding.kind == "calculation" and "calculation" not in kinds:
        return "a calculation must cite an application-computed figure"
    passages = [r for r in cited if r.kind == "filing_passage"]
    if finding.kind in QUOTED:
        if not passages or not finding.quote or len(finding.quote.strip()) < 12:
            label = (
                "a management explanation"
                if finding.kind == "management_explanation"
                else "a statement from the filing"
            )
            return f"{label} must quote a cited filing passage"
        quote = _normalize(finding.quote)
        if not any(quote in _normalize(r.text or "") for r in passages):
            return "the quote does not appear in the cited passage"
    if issue := text_issue(finding.text):
        return issue
    if issue := text_issue(finding.quote or ""):
        return f"quotes a passage that {issue}"
    known = _claims(list(evidence.values()), evidence)
    if issue := _reported_conflict(finding.text, known) or _reported_conflict(
        finding.quote or "", known
    ):
        return issue
    known_years: set[int] = set()
    for record in cited:
        known_years |= record_labels(record, evidence)
        known_years |= {y for _, y in year_mentions(record.text or "")}
    known_years |= {y for _, y in year_mentions(finding.quote or "")}
    for _, year in year_mentions(finding.text):
        if year not in known_years:
            return f"mentions {year}, a period absent from the cited evidence"
    targets = scope.fiscal_targets
    if targets:
        allowed = set(targets)
        figures = [r for r in cited if r.kind != "filing_passage"]
        if len(targets) == 1 and any(
            targets[0] in record_labels(r, evidence) for r in figures
        ):
            # The change into the requested year is context for its figure.
            allowed.add(targets[0] - 1)
        for record in figures:
            outside = sorted(record_labels(record, evidence) - allowed)
            if outside:
                return (
                    f"uses fiscal {', '.join(map(str, outside))} data outside the "
                    f"requested fiscal years ({', '.join(map(str, targets))})"
                )
    if finding.kind in QUANTITATIVE and _ARITHMETIC_CAUSE.search(finding.text):
        return (
            "attributes a cause inside an arithmetic finding; management's "
            "explanation must be a separate, quoted finding"
        )
    if (
        finding.kind not in QUOTED
        and _BROAD.search(finding.text)
        and not _QUALIFIED.search(finding.text)
    ):
        return "draws a broader financial conclusion than the cited figures support"
    claims = _claims(cited, evidence)
    passage_text = " ".join([finding.quote or ""] + [r.text or "" for r in passages])
    if issue := bind_text(finding.text, claims, passage_text):
        return issue
    if finding.kind in QUOTED:
        # A passage is text, so it cannot show that "the decrease" was one.
        # The SEC figures of this run can, if they cover the same years.
        years = {y for _, y in year_mentions(finding.text)}
        reported = [c for c in known if c.metric in _COMPANY_WIDE and years <= c.labels]
        return bind_text(finding.text, reported, passage_text, figures=False)
    return None


def summary_issue(
    text: str,
    findings: list[Finding],
    evidence: dict[str, EvidenceRecord],
    scope: RunScope,
    directory: list[DirectoryEntry] | None = None,
) -> str | None:
    """Check Gemini's direct answer against the accepted findings.

    The summary may restate only what validated findings established: every
    figure binds to a record an accepted finding cites, every year is one of
    their periods, no other company is named and broad conclusions are
    qualified.
    """
    cited = [evidence[i] for f in findings for i in f.evidence_ids if i in evidence]
    if not cited:
        return "has no validated finding to summarize"
    if directory and other_issuers(text, directory, scope.issuer.cik, scope.aliases):
        return "names a company other than the investigated issuer"
    known = _claims(list(evidence.values()), evidence)
    if issue := text_issue(text) or _reported_conflict(text, known):
        return issue
    years: set[int] = set()
    for record in cited:
        years |= record_labels(record, evidence)
        years |= {y for _, y in year_mentions(record.text or "")}
    for finding in findings:
        years |= {y for _, y in year_mentions(finding.quote or "")}
    for _, year in year_mentions(text):
        if year not in years:
            return f"mentions {year}, a period absent from the validated findings"
    if _BROAD.search(text) and not _QUALIFIED.search(text):
        return "draws a broader financial conclusion than the cited figures support"
    claims = _claims(cited, evidence)
    passages = " ".join(
        [f.quote or "" for f in findings]
        + [r.text or "" for r in cited if r.kind == "filing_passage"]
    )
    return bind_text(text, claims, passages)


def gap_issue(text: str, evidence: dict[str, EvidenceRecord]) -> str | None:
    """Check an unknown or limitation, which states what is missing.

    It may repeat a figure only if the run's evidence supports it.
    """
    if issue := text_issue(text, may_decline=True):
        return issue
    if not _numbers(text):
        return None
    records = list(evidence.values())
    known = _claims(records, evidence)
    passages = " ".join(r.text or "" for r in records if r.kind == "filing_passage")
    return _reported_conflict(text, known) or bind_text(text, known, passages)


def follow_ups(
    questions: list[str],
    scope: RunScope,
    directory: list[DirectoryEntry] | None = None,
) -> list[str]:
    """Suggested next questions: plain questions about this issuer only,
    without figures, which could be read as findings."""
    kept: list[str] = []
    for question in questions:
        question = " ".join(question.split())
        if not (12 <= len(question) <= 240) or not question.endswith("?"):
            continue
        if _numbers(question) or text_issue(question):
            continue
        if directory and other_issuers(
            question, directory, scope.issuer.cik, scope.aliases
        ):
            continue
        if question.casefold() not in {q.casefold() for q in kept}:
            kept.append(question)
    return kept[:3]


def accept(finding: FindingDraft, evidence: dict[str, EvidenceRecord]) -> Finding:
    """The published finding. Quantitative text is rendered from records."""
    claims = [
        c
        for i in finding.evidence_ids
        if (c := claim_of(evidence[i], evidence)) is not None
    ]
    data = finding.model_dump()
    if finding.kind in QUANTITATIVE and claims:
        data["stated"] = finding.text
        data["text"] = render_all(claims)
    published = Finding(**data)
    published.verified = [verified_line(c) for c in claims]
    return published


# Coverage of the original question


def _mentions(text: str, metrics: list[str]) -> bool:
    return any(re.search(PROSE_PATTERNS[m], text, re.I) for m in metrics)


def _in_targets(
    records: list[EvidenceRecord],
    evidence: dict[str, EvidenceRecord],
    targets: list[int],
) -> bool:
    if not targets:
        return True
    return any(record_labels(r, evidence) & set(targets) for r in records)


def supports(
    finding: Finding,
    requirement: Requirement,
    evidence: dict[str, EvidenceRecord],
    targets: list[int],
) -> bool:
    """Whether an accepted finding answers a requirement, judged from the
    evidence it cites and its kind, never from the name of its part."""
    cited = [evidence[i] for i in finding.evidence_ids]
    passages = [r for r in cited if r.kind == "filing_passage"]
    if requirement.kind == "metric":
        if finding.kind == "management_explanation":
            return False
        claims = [
            c
            for r in cited
            if (c := claim_of(r, evidence)) is not None
            and c.metric == requirement.metric
        ]
        if not claims:
            return False
        years = targets or requirement.fiscal_years
        if not years:
            return True
        # A finding may also cite the prior year as context; only claims within
        # the requested years count towards the requirement.
        within = [c.labels for c in claims if c.labels <= set(years)]
        return set().union(*within) == set(years)
    if requirement.kind in {"explanation", "definition"}:
        allowed = (
            QUOTED if requirement.kind == "definition" else {"management_explanation"}
        )
        if finding.kind not in allowed or not _in_targets(passages, evidence, targets):
            return False
        text = " ".join([finding.quote or ""] + [r.text or "" for r in passages])
        if requirement.metrics:
            if not _mentions(text, requirement.metrics):
                return False
        elif requirement.id not in finding.requirement_ids:
            return False
        return not requirement.causal or bool(_STATES_CAUSE.search(finding.quote or ""))
    if requirement.kind in {"disclosure", "general"}:
        # Relevance is Gemini's judgment (it links the finding); Python only
        # requires that the linked finding is grounded and in scope.
        if requirement.id not in finding.requirement_ids:
            return False
        if finding.kind in QUOTED:
            return _in_targets(passages, evidence, targets)
        return finding.kind in QUANTITATIVE
    # Another issuer cannot be answered from this run's evidence.
    return False


def coverage(
    parts_claimed: list[PartDraft],
    valid: list[Finding],
    requirements: list[Requirement],
    evidence: dict[str, EvidenceRecord],
    targets: list[int],
) -> list[PartCoverage]:
    claims = {d.requirement_id: d for d in parts_claimed if d.requirement_id}
    parts = []
    for requirement in requirements:
        support = [f for f in valid if supports(f, requirement, evidence, targets)]
        strong = [f for f in support if f.kind != "interpretation"]
        claim = claims.get(requirement.id)
        detail = None
        if requirement.gap:
            status, detail = "unknown", requirement.gap
        elif strong:
            status = "answered"
            if claim and claim.status != "answered":
                status, detail = (
                    claim.status,
                    "The final answer marked this part as incomplete.",
                )
        elif support:
            status, detail = (
                "partial",
                "Only an interpretation addresses this requirement.",
            )
        else:
            status = "unknown"
            detail = (
                "The final answer did not account for this requirement."
                if claim is None
                and not any(requirement.id in f.requirement_ids for f in valid)
                else "No validated finding supports this requirement."
            )
        parts.append(
            PartCoverage(
                part=requirement.text,
                status=status,
                finding_count=len(support),
                requirement_id=requirement.id,
                origin="question",
                detail=detail,
            )
        )
    return parts


def validate_final(
    final: Any,
    evidence: dict[str, EvidenceRecord],
    scope: RunScope,
    requirements: list[Requirement] | None = None,
    requested: list[int] | None = None,
    directory: list[DirectoryEntry] | None = None,
) -> tuple[list[Finding], list[str], list[PartCoverage]]:
    """Validate findings and judge coverage on one path.

    Coverage starts from the requirements recognized in the original question;
    each is answered only by an accepted finding bound to its evidence. The
    final reply's own parts are added after them and can never replace them.
    """
    if requested and not scope.fiscal_targets:
        scope = scope.model_copy(update={"fiscal_targets": list(requested)})
    valid: list[Finding] = []
    rejected: list[str] = []
    for index, draft in enumerate(final.findings, 1):
        issue = finding_issue(draft, evidence, scope, directory)
        if issue:
            rejected.append(f"Finding {index} was removed: it {issue}.")
        else:
            valid.append(accept(draft, evidence))
    requirements = requirements or []
    known = {r.id for r in requirements}
    parts = coverage(final.parts, valid, requirements, evidence, scope.fiscal_targets)
    drafts = [d for d in final.parts if d.requirement_id not in known] or (
        []
        if final.parts
        else [
            PartDraft(part=part, status="answered")
            for part in dict.fromkeys(f.part for f in final.findings)
        ]
    )
    for draft in drafts:
        if issue := text_issue(draft.part, may_decline=True):
            rejected.append(f"A part of the answer was removed: it {issue}.")
            continue
        key = draft.part.casefold()
        support = [f for f in valid if f.part.casefold() == key]
        status = draft.status
        if status == "answered" and not support:
            rejected.append(
                f"Part “{draft.part}” was marked answered without a supported finding."
            )
            status = "unknown"
        elif status == "answered" and all(f.kind == "interpretation" for f in support):
            # An inference without the data it rests on does not answer a part.
            status = "partial"
        parts.append(
            PartCoverage(part=draft.part, status=status, finding_count=len(support))
        )
    return valid, rejected, parts


__all__ = [
    "Claim",
    "FindingDraft",
    "PartDraft",
    "accept",
    "bind_text",
    "claim_of",
    "coverage",
    "finding_issue",
    "follow_ups",
    "gap_issue",
    "render",
    "summary_issue",
    "supports",
    "validate_final",
    "verified_line",
]
