"""Replay saved Gemini answers through the finding checks, without any request.

Two numbers matter. The first is how many statements of the saved answers are
removed, because most of them are correct. The second is how many wrong
statements get through. Those are made from the saved answers by exchanging two
figures, changing a digit, reversing a direction word or exchanging the years.
A few of them happen to stay true, so the second number is an upper bound.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

from malamo.agent_claims import (
    QUANTITATIVE,
    Finding,
    FindingDraft,
    accept,
    finding_issue,
    summary_issue,
)
from malamo.agent_tools import RunScope
from malamo.evidence import EvidenceRecord

CASES = Path(__file__).parents[1] / "evals/cases"
ANSWERS = CASES / "live-answers.json"
NEW_ANSWERS = CASES / "live-answers-new.json"

_FIGURE = re.compile(r"-?\+?\$?\d[\d,]*\.?\d*(?: (?:billion|million))?%?")
_DIGITS = re.compile(r"\d[\d,]*\.?\d*")
_FISCAL = re.compile(r"(fiscal(?: year)? )(20\d\d)")
_OPPOSITE = {
    "increased": "decreased",
    "decreased": "increased",
    "increase": "decrease",
    "decrease": "increase",
    "decline": "increase",
    "declined": "grew",
    "grew": "shrank",
    "rose": "fell",
    "fell": "rose",
    "dropped": "rose",
    "up": "down",
    "down": "up",
}


def wrong_versions(text: str) -> Iterator[tuple[str, str]]:
    figures = [m for m in _FIGURE.finditer(text) if re.search(r"[$%]", m[0])]
    for index, first in enumerate(figures):
        for second in figures[index + 1 : index + 4]:
            if first[0] != second[0] and ("%" in first[0]) == ("%" in second[0]):
                between = text[first.end() : second.start()]
                yield (
                    "figures exchanged",
                    text[: first.start()]
                    + second[0]
                    + between
                    + first[0]
                    + text[second.end() :],
                )
    for figure in figures:
        digits = _DIGITS.search(figure[0])
        assert digits is not None
        start = figure.start() + digits.start()
        yield (
            "digit changed",
            text[:start] + ("4" if text[start] == "9" else "9") + text[start + 1 :],
        )
    for match in re.finditer(rf"\b(?:{'|'.join(_OPPOSITE)})\b", text):
        yield (
            "direction reversed",
            text[: match.start()] + _OPPOSITE[match[0]] + text[match.end() :],
        )
    years = sorted({match[2] for match in _FISCAL.finditer(text)})
    if len(years) == 2:
        other = dict(zip(years, reversed(years)))
        yield "years exchanged", _FISCAL.sub(lambda m: m[1] + other[m[2]], text)


def replay(answers: list[dict]) -> dict:
    checked: Counter[str] = Counter()
    removed: list[tuple[str, int, str]] = []
    made: Counter[tuple[str, str]] = Counter()
    passed: Counter[tuple[str, str]] = Counter()
    for answer in answers:
        scope = RunScope.model_validate(answer["scope"])
        evidence = {
            record_id: EvidenceRecord.model_validate(record)
            for record_id, record in answer["evidence"].items()
        }
        accepted: list[Finding] = []
        for number, data in enumerate(answer["findings"], 1):
            draft = FindingDraft.model_validate(data)
            checked["findings"] += 1
            issue = finding_issue(draft, evidence, scope)
            if issue:
                removed.append((answer["ticker"], number, issue))
            else:
                accepted.append(accept(draft, evidence))
            if draft.kind in QUANTITATIVE:
                # Published in words written from the records, not Gemini's.
                continue
            for change, text in wrong_versions(draft.text):
                made[draft.kind, change] += 1
                changed = draft.model_copy(update={"text": text})
                if not finding_issue(changed, evidence, scope):
                    passed[draft.kind, change] += 1
        if answer["summary"]:
            checked["summaries"] += 1
            issue = summary_issue(answer["summary"], accepted, evidence, scope)
            if issue:
                removed.append((answer["ticker"], 0, issue))
            for change, text in wrong_versions(answer["summary"]):
                made["summary", change] += 1
                if not summary_issue(text, accepted, evidence, scope):
                    passed["summary", change] += 1
    return {"checked": checked, "removed": removed, "made": made, "passed": passed}


def report(path: Path) -> None:
    print(path.name)
    result = replay(json.loads(path.read_text(encoding="utf-8"))["answers"])
    for name, number in (("findings", False), ("summaries", True)):
        removed = [r for r in result["removed"] if (r[1] == 0) is number]
        print(
            f"{name.capitalize()} removed: {len(removed)} of {result['checked'][name]}"
        )
        for ticker, position, issue in removed:
            print(f"  {ticker} {position or 'summary'}: {issue}")
    print("Wrong versions that pass:")
    for kind, change in sorted(result["made"]):
        key = (kind, change)
        print(f"  {kind}, {change}: {result['passed'][key]} of {result['made'][key]}")


def main() -> None:
    report(ANSWERS)
    print()
    report(NEW_ANSWERS)


if __name__ == "__main__":
    main()
