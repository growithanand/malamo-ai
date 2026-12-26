import re
from decimal import Decimal

METRIC_PATTERNS = {
    "revenue": r"\brevenues?\b",
    "net_sales": r"\bnet sales\b",
    "operating_income": r"\b(?:operating income|operating profit)\b",
    "net_income": r"\b(?:net income|net profit|earnings)\b",
    "operating_cash_flow": (
        r"\b(?:operating cash flows?|cash from operations|"
        r"cash (?:from|flows? from|provided by|used in) operating activities)\b"
    ),
    "capital_expenditure": r"\b(?:capex|capital expenditures?|capital spending)\b",
    "revenue_growth": r"\b(?:revenue|sales) growth\b",
    "operating_margin": r"\boperating margins?\b",
    "net_margin": r"\b(?:net (?:profit )?margins?|profit margins?)\b",
    "free_cash_flow": r"\b(?:free cash flow|fcf)\b",
}
CAUSE_QUESTION = re.compile(
    r"\b(?:why|drivers?|drove|driven|caus\w*|due to|led to|"
    r"what(?: (?:one|two|three|four|five|\d+))?(?: (?:main|key|primary))? factors)\b",
    re.I,
)
_ATTRIBUTION = re.compile(
    r"\b(?:due (?:\w+ly )?to|driven (?:\w+ly )?by|because|"
    r"attributable (?:\w+ly )?to|owing to|result(?:ed|ing)? (?:\w+ly )?from|reflect(?:s|ed|ing))\b",
    re.I,
)
_INCREASE = re.compile(r"\b(?:increas\w*|rose|grew|higher|improv\w*)\b", re.I)
_DECREASE = re.compile(r"\b(?:decreas\w*|fell|declin\w*|lower|drop\w*)\b", re.I)
_FORECAST_OR_INTERIM = re.compile(
    r"\b(?:may|might|could|will|expect\w*|forecast\w*|quarter|quarterly|q[1-4])\b",
    re.I,
)
_SENTENCES = re.compile(r"(?<=[.!?])\s+(?=[A-Z“])")
_OFFSET = re.compile(r"\boffset by\b", re.I)
_SAME_CHANGE = re.compile(
    r"^(?:(?:this|the) (?:increase|decrease|decline|change)|these impacts)\b", re.I
)
_PERIOD_AMOUNT = (
    r"\$\s*(\d[\d,]*(?:\.\d+)?)\s*(thousand|million|billion|trillion)\s+"
    r"(?:for|in) (?:fiscal(?: year)? )?(\d{4})"
)
_PERIOD_COMPARISON = re.compile(
    rf"{_PERIOD_AMOUNT},?\s+compared (?:to|with)\s+{_PERIOD_AMOUNT}", re.I
)
_UNITS = {"thousand": 10**3, "million": 10**6, "billion": 10**9, "trillion": 10**12}


def question_metrics(question: str) -> list[str]:
    return [
        metric
        for metric, pattern in METRIC_PATTERNS.items()
        if re.search(pattern, question, re.I)
    ]


def _change_direction(text: str) -> int:
    if match := _PERIOD_COMPARISON.search(text):
        later, later_unit, later_year, earlier, earlier_unit, earlier_year = (
            match.groups()
        )
        if int(later_year) == int(earlier_year) + 1:
            delta = (
                Decimal(later.replace(",", "")) * _UNITS[later_unit.lower()]
                - Decimal(earlier.replace(",", "")) * _UNITS[earlier_unit.lower()]
            )
            return (delta > 0) - (delta < 0)
    return bool(_INCREASE.search(text)) - bool(_DECREASE.search(text))


def attributed_sentence(
    text: str, metric: str | None, change: int | Decimal | None = None
) -> str | None:
    sentences = _SENTENCES.split(text)
    for index, sentence in enumerate(sentences):
        attribution = _ATTRIBUTION.search(sentence)
        if not attribution:
            continue
        subject = sentence[: attribution.start()]
        context = ""
        if metric is not None and not re.search(METRIC_PATTERNS[metric], subject, re.I):
            if not index or not _SAME_CHANGE.search(subject):
                continue
            context = sentences[index - 1]
            if not re.search(METRIC_PATTERNS[metric], context, re.I):
                continue
            subject = context
        if change is not None:
            if (
                _FORECAST_OR_INTERIM.search(subject)
                or not change
                or _change_direction(subject) != ((change > 0) - (change < 0))
            ):
                continue
        if context:
            explanation = f"{context} {sentence}"
            if index + 1 < len(sentences):
                following = sentences[index + 1]
                if _SAME_CHANGE.search(following) and _OFFSET.search(following):
                    explanation += f" {following}"
            return explanation
        return sentence
    return None


def reported_offset(passage: str, attribution: str) -> str:
    if offset := _OFFSET.search(attribution):
        return attribution[offset.end() :].strip(" .")
    _, found, following = passage.partition(attribution)
    next_sentence = _SENTENCES.split(following.strip(), maxsplit=1)[0]
    if (
        found
        and _SAME_CHANGE.search(next_sentence)
        and (offset := _OFFSET.search(next_sentence))
    ):
        return next_sentence[offset.end() :].strip(" .")
    return ""
