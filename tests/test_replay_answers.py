"""The finding checks on saved live answers, and the corrections they led to."""

import importlib.util
import json
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from malamo.agent import FinalAction
from malamo.agent_claims import _STATES_CAUSE, Claim, bind_text
from malamo.agent_requirements import question_requirements
from malamo.agent_tools import RunScope, ScopedFiling, ToolRejected, validate_arguments
from malamo.evidence import Issuer
from malamo.published_text import not_offered

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "replay_answers", ROOT / "scripts" / "replay_answers.py"
)
replay_answers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(replay_answers)

ACCESSION = "0001326801-25-000017"
SCOPE = RunScope(
    issuer=Issuer(ticker="META", cik=1326801, name="Meta Platforms, Inc."),
    as_of=date(2025, 11, 1),
    mode="live",
    filings=[
        ScopedFiling(
            accession=ACCESSION,
            form="10-K",
            filed_on=date(2025, 1, 30),
            period_end=date(2024, 12, 31),
            url="https://www.sec.gov/Archives/edgar/data/1326801/",
        )
    ],
)


def claim(metric, figure, value, start, end, unit="USD"):
    return Claim(
        id=f"{metric}:{figure}:{end}:{unit}",
        cik=1,
        metric=metric,
        figure=figure,
        unit=unit,
        value=Decimal(value),
        start=frozenset({start}),
        end=frozenset({end}),
        period_start=date(start, 12, 31),
        period_end=date(end, 12, 31),
    )


CLAIMS = [
    claim("operating_cash_flow", "level", 11_599_000_000, 2023, 2023),
    claim("operating_cash_flow", "level", 6_805_000_000, 2024, 2024),
    claim("operating_cash_flow", "change", -4_794_000_000, 2023, 2024),
    claim("net_income", "level", 10_714_000_000, 2023, 2023),
    claim("net_income", "level", 10_631_000_000, 2024, 2024),
    claim("net_income", "change", -83_000_000, 2023, 2024),
]


@pytest.fixture(scope="module")
def result():
    data = json.loads(replay_answers.ANSWERS.read_text(encoding="utf-8"))
    return replay_answers.replay(data["answers"])


def test_only_uncited_figures_are_removed_from_the_saved_answers(result):
    findings = [issue for _, number, issue in result["removed"] if number]
    assert result["checked"]["findings"] == 135
    # Each names the $6.0 billion deposit without citing the passage it is in.
    assert len(findings) == 6
    assert all("$6.000 billion" in issue for issue in findings)
    assert len(result["removed"]) - len(findings) == 2


def test_wrong_versions_of_the_saved_answers_stay_rare(result):
    passed: Counter = Counter()
    for (kind, change), count in result["passed"].items():
        group = "explanation" if kind == "management_explanation" else "other"
        passed[group, change] += count
    assert passed["other", "digit changed"] == 0
    assert passed["explanation", "digit changed"] == 0
    # Ceilings, so that a change that loosens the checks is noticed.
    assert passed["other", "figures exchanged"] <= 10
    assert passed["other", "direction reversed"] <= 17
    assert passed["other", "years exchanged"] <= 3
    assert passed["explanation", "direction reversed"] <= 24


def test_correct_answers_to_the_new_questions_are_kept():
    data = json.loads(replay_answers.NEW_ANSWERS.read_text(encoding="utf-8"))
    result = replay_answers.replay(data["answers"])
    assert result["checked"] == {"findings": 51, "summaries": 15}
    assert result["removed"] == []
    passed = result["passed"]
    assert sum(n for (_, change), n in passed.items() if change == "digit changed") == 0


@pytest.mark.parametrize(
    "text",
    [
        "Operating cash flow fell from $11,599 million in fiscal 2023 to "
        "$6,805 million in fiscal 2024.",
        "In fiscal 2024, operating cash flow was $6,805 million vs. net income of "
        "$10,631 million.",
        "Operating cash flow fell by $4,794 million ($4.79 billion) in fiscal 2024.",
        "The cash flow decline was not driven by higher net income.",
        "Net income was nearly flat, so the drop reflects the deposit rather than an "
        "increase in core earnings.",
        "Operating cash flow fell from $11,599 million to $6,805 million.",
        "The company generated $6,805 million in operating cash flow in fiscal 2024.",
        "Management attributed the decline in operating cash flow in fiscal 2024 to "
        "higher tax payments.",
        "Operating cash flow fell. This decline was driven by higher tax payments.",
        "The filing does not break down the decline in operating cash flow.",
    ],
)
def test_correct_wording_from_live_answers_binds(text):
    assert bind_text(text, CLAIMS, "") is None


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (
            "In fiscal 2023 and 2024, operating cash flow fell from $6,805 million to "
            "$11,599 million.",
            "reverses the start and end",
        ),
        (
            "Operating cash flow changed from fiscal 2024 to fiscal 2023.",
            "with the earlier fiscal 2023",
        ),
        (
            "In fiscal 2023, operating cash flow was $6,805 million.",
            "assigns",
        ),
        (
            "Operating cash flow fell from $6.0 billion in fiscal 2023.",
            "start or end value",
        ),
        ("Net income was $6,805 million in fiscal 2024.", "belongs to"),
    ],
)
def test_wrong_statements_are_refused(text, problem):
    passage = "The decrease was driven by the $6.0 billion deposit."
    assert problem in (bind_text(text, CLAIMS, passage) or "")


def test_a_passage_does_not_vouch_for_more_digits_than_it_prints():
    passage = "Operating cash flow decreased 10%."
    assert bind_text("The decrease was 10%.", CLAIMS, passage) is None
    assert bind_text("The decrease was 9.59%.", CLAIMS, passage)


@pytest.mark.parametrize(
    "text",
    [
        "Management attributed the rise in operating cash flow to higher sales.",
        "Operating cash flow increased due to higher tax payments.",
        "Net income rose, driven by higher sales.",
    ],
)
def test_a_reason_does_not_excuse_a_wrong_direction(text):
    assert "wrong direction" in (bind_text(text, CLAIMS, "") or "")


def test_cents_of_each_dollar_are_read_as_a_margin():
    margin = claim("net_margin", "level", "11.6085", 2024, 2024, "percent")
    kept = "It kept {} cents of each dollar of revenue as {} income in fiscal 2024."
    assert bind_text(kept.format("11.61", "net"), [margin], "") is None
    assert bind_text(kept.format("11.91", "net"), [margin], "")
    assert bind_text(kept.format("11.61", "operating"), [margin], "")


@pytest.mark.parametrize("years", [[2024], [2023, 2024]])
def test_a_year_without_its_own_filing_can_be_requested_with_the_next(years):
    args = validate_arguments("annual_financials", {"fiscal_years": years}, SCOPE)
    assert args.fiscal_years == [2023, 2024]


@pytest.mark.parametrize("years", [[2022, 2023], [2024, 2025], [2022]])
def test_years_without_a_filing_stay_out_of_scope(years):
    with pytest.raises(ToolRejected):
        validate_arguments("annual_financials", {"fiscal_years": years}, SCOPE)


def test_a_filing_may_be_named_together_with_its_own_year():
    query = {"query": "capital expenditure", "accession": ACCESSION}
    args = validate_arguments("filing_search", {**query, "fiscal_year": 2024}, SCOPE)
    assert (args.accession, args.fiscal_year) == (ACCESSION, None)
    with pytest.raises(ToolRejected, match="different filings"):
        validate_arguments("filing_search", {**query, "fiscal_year": 2023}, SCOPE)


def test_growth_in_one_year_is_one_requirement():
    question = "What was Oracle's revenue growth in fiscal 2025?"
    assert [r.metric for r in question_requirements(question)] == ["revenue"]
    # Growth in two years needs both rates, which one change cannot show.
    question = "How did revenue growth change from fiscal 2024 to fiscal 2025?"
    assert "revenue_growth" in [r.metric for r in question_requirements(question)]


def test_a_company_called_management_is_not_a_request_for_commentary():
    question = "What was Waste Management's net income in 2024?"
    assert [r.kind for r in question_requirements(question)] == ["metric"]
    question = "What did Waste Management's management say about net income?"
    assert "explanation" in [r.kind for r in question_requirements(question)]


@pytest.mark.parametrize(
    ("question", "answer"),
    [
        ("Should I buy Visa shares?", "investment advice"),
        ("Is Visa a good investment?", "investment advice"),
        ("Will Netflix grow its revenue faster?", "forecasts"),
        (
            "What is Adobe's expected revenue growth over the next two years?",
            "forecast",
        ),
        ("What does management say it will earn next year?", None),
        ("What was Visa's net income in fiscal 2024?", None),
    ],
)
def test_a_request_for_advice_or_a_forecast_is_declined(question, answer):
    declined = not_offered(question)
    assert (answer in declined) if answer else declined is None
    gaps = [r.gap for r in question_requirements(question)]
    assert gaps == [declined] or (declined is None and not any(gaps))


@pytest.mark.parametrize(
    "cause",
    [
        "driven primarily by",
        "due to",
        "attributable mainly to",
        "resulted largely from",
    ],
)
def test_a_cause_is_recognized_with_an_adverb_inside(cause):
    assert _STATES_CAUSE.search(f"The decrease was {cause} higher inventories.")


def test_the_final_reply_schema_requires_findings():
    assert "findings" in FinalAction.model_json_schema()["required"]
