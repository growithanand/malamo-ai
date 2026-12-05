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
    "free_cash_flow": r"\b(?:free cash flow|fcf)\b",
}
CAUSE_QUESTION = re.compile(
    r"\b(?:why|drivers?|drove|driven|caus\w*|due to|led to|"
    r"what(?: (?:one|two|three|four|five|main|key|\d+))? factors)\b",
    re.I,
)
_ATTRIBUTION = re.compile(
    r"\b(?:due (?:primarily )?to|driven by|because|attributable to|owing to|"
    r"result(?:ed|ing)? from|reflect(?:s|ed|ing))\b",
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
_SAME_CHANGE = re.compile(r"^(?:this|the) (?:increase|decrease|decline|change)\b", re.I)


def question_metrics(question: str) -> list[str]:
    return [
        metric
        for metric, pattern in METRIC_PATTERNS.items()
        if re.search(pattern, question, re.I)
    ]


def attributed_sentence(
    text: str, metric: str | None, change: int | Decimal | None = None
) -> str | None:
    for sentence in _SENTENCES.split(text):
        attribution = _ATTRIBUTION.search(sentence)
        if not attribution:
            continue
        subject = sentence[: attribution.start()]
        if metric is not None and not re.search(METRIC_PATTERNS[metric], subject, re.I):
            continue
        if change is not None:
            increased = bool(_INCREASE.search(subject))
            decreased = bool(_DECREASE.search(subject))
            if (
                _FORECAST_OR_INTERIM.search(subject)
                or not change
                or increased != (change > 0)
                or decreased != (change < 0)
            ):
                continue
        return sentence
    return None


def reported_offset(passage: str, attribution: str) -> bool:
    if _OFFSET.search(attribution):
        return True
    _, found, following = passage.partition(attribution)
    next_sentence = _SENTENCES.split(following.strip(), maxsplit=1)[0]
    return bool(
        found and _SAME_CHANGE.search(next_sentence) and _OFFSET.search(next_sentence)
    )
