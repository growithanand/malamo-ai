"""Limits on free text that Gemini writes for a report.

A filing or another agent's reply can carry text written to steer the model.
Instructions alone do not stop that, so links and investment advice are also
refused in Python, whatever the model was told. The advice check reads common
wordings only.
"""

import re

_LINK = re.compile(
    r"\b[a-z][a-z0-9+.-]*://|\bmailto:|\bwww\.|\]\(|"
    r"\b[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}/\S",
    re.I,
)
_TRADE = r"(?:buy|sell|hold|short|invest)"
_ADVICE = re.compile(
    rf"\b(?:strong|clear|good|great|better|best|solid|attractive)\s+"
    rf"(?:buy|sell|investment)\b|"
    rf"\b{_TRADE}\s+(?:rating|recommendation)\b|"
    rf"\b(?:investors?|readers?|shareholders?|you|we|i)\s+(?:should|must|ought to)\s+"
    rf"(?:\w+\s+)?{_TRADE}\b|"
    rf"\b(?:recommend|advis|suggest)\w*\s+(?:\w+\s+)?"
    rf"(?:(?:to\s+)?{_TRADE}|buying|selling|holding|investing)\b|"
    rf"\btime to {_TRADE}\b|"
    rf"(?:^|[.!:]\s+){_TRADE}\s+(?:in\s+)?(?:the|this|these|its|their|more)?\s*"
    rf"(?:[\w.]+\s+)?(?:stock|shares?)\b|"
    rf"\b(?:stock|shares?)\s+(?:is|are|looks?)\s+(?:\w+\s+)?(?:under|over)valued\b",
    re.I,
)
_DECLINED = re.compile(r"\b(?:not|cannot|whether|if|no)\b|n't\b", re.I)


def text_issue(text: str, *, may_decline: bool = False) -> str | None:
    """Why ``text`` cannot be published, or None.

    ``may_decline`` allows a gap to name the advice it does not give, as in
    "whether the shares are a good investment".
    """
    if _LINK.search(text):
        return "contains a link"
    match = _ADVICE.search(text)
    if match and not (may_decline and _DECLINED.search(text[: match.start()])):
        return "gives investment advice"
    return None
