"""The answer key, the grader and a full offline rehearsal of the live test."""

import importlib.util
import json
import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from agent_mocks import Policy, evidence

pytest.importorskip("a2a")
pytest.importorskip("google.genai")
pytest.importorskip("langgraph")

from malamo.gemini import GeminiBudget
from malamo.peer_comparison import (
    LABELS,
    ComparisonRow,
    Figure,
    PeerComparison,
    Quote,
    RowClaim,
    Statement,
)
from malamo.research import research
from malamo.sec import TICKERS_URL, company_facts_url, find_company

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "evaluate_comparisons", ROOT / "scripts" / "evaluate_comparisons.py"
)
runner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(runner)

SUITE = json.loads(runner.CASES.read_text(encoding="utf-8"))
NEW_SUITE = json.loads(
    (ROOT / "evals/cases/peer-comparison-new.json").read_text(encoding="utf-8")
)
CASES = {case["id"]: case for case in SUITE["cases"]}
DIRECTORIES = [ROOT / path for path in SUITE["fixtures"]]
AS_OF = date.fromisoformat(SUITE["as_of"])
NAMES = {
    "HD": "Home Depot",
    "LOW": "Lowe's",
    "UPS": "UPS",
    "FDX": "FedEx",
    "AMZN": "Amazon",
    "META": "Meta",
    "CSCO": "Cisco",
    "ORCL": "Oracle",
    "NVDA": "Nvidia",
    "TXN": "Texas Instruments",
    "KO": "Coca-Cola",
    "PG": "Procter & Gamble",
}


def figure(case, metric, ticker, end):
    value = runner.expected(SUITE["figures"], ticker, end, metric)
    return Figure(ticker=ticker, fiscal_year_end=end, value=value, source_urls=[])


def comparison(
    case, *, status="complete", quotes=(), text="UPS had the higher margin."
):
    """A perfect answer to a case with one expected row."""
    [wanted] = case["rows"]
    row = ComparisonRow(
        id="F1",
        metric=wanted["metric"],
        label=wanted["metric"],
        unit="percent",
        figures=[
            figure(case, wanted["metric"], *pair)
            for pair in zip(case["companies"], wanted["periods"], strict=True)
        ],
        higher=wanted["higher"],
    )
    return PeerComparison(
        question=case["question"],
        status=status,
        results=[],
        rows=[row],
        quotes=list(quotes),
        statements=[
            Statement(
                text=text,
                rows=[RowClaim(row_id="F1", higher=row.higher)],
                quote_ids=[q.id for q in quotes],
            )
        ],
    )


@pytest.mark.parametrize("suite", [SUITE, NEW_SUITE])
def test_answer_key_names_the_higher_company_its_own_figures_give(suite):
    for case in suite["cases"]:
        for row in case.get("rows", []):
            values = {
                ticker: runner.expected(suite["figures"], ticker, end, row["metric"])
                for ticker, end in zip(case["companies"], row["periods"], strict=True)
            }
            assert max(values, key=values.get) == row["higher"], case["id"]


def test_the_second_set_shares_no_company_or_question_with_the_first():
    assert not set(NEW_SUITE["figures"]) & set(SUITE["figures"])
    questions = [c["question"] for s in (SUITE, NEW_SUITE) for c in s["cases"]]
    assert len(set(questions)) == len(questions)


@pytest.mark.parametrize("suite", [SUITE, NEW_SUITE])
def test_every_company_resolves_in_the_combined_filings(suite):
    source = runner.Filings(DIRECTORIES, AS_OF)
    tickers = source.get(TICKERS_URL)
    assert {find_company(tickers, ticker)[0] for ticker in suite["figures"]} == set(
        suite["figures"]
    )


def test_added_amazon_facts_match_its_recorded_filings():
    source = runner.Filings(DIRECTORIES, AS_OF)
    facts = source.get(company_facts_url(1018724)).data["facts"]["us-gaap"]
    added = facts["PaymentsToAcquireProductiveAssets"]["units"]["USD"]
    filings = {
        "0001018724-24-000008": "000101872424000008/amzn-20231231.htm",
        "0001018724-25-000004": "000101872425000004/amzn-20241231.htm",
    }
    for accession, path in filings.items():
        url = f"https://www.sec.gov/Archives/edgar/data/1018724/{path}"
        tagged = re.findall(
            r'name="us-gaap:PaymentsToAcquireProductiveAssets"[^>]*>([\d,]+)<',
            source.get_raw(url).content.decode(),
        )
        millions = [
            f"{fact['val'] // 1_000_000:,}"
            for fact in added
            if fact["accn"] == accession
        ]
        assert sorted(millions) == sorted(tagged)


def test_a_correct_answer_passes():
    case = CASES["parcel-operating-margin"]
    result = runner.grade(case, SUITE["figures"], comparison(case))
    assert result.wrong == []
    assert (result.checked, result.answered) == (2, 1)
    assert not result.false_complete


def test_a_wrong_figure_and_a_wrong_leader_are_found():
    case = CASES["parcel-operating-margin"]
    answer = comparison(case)
    answer.rows[0].figures[0].value += Decimal("0.01")
    answer.rows[0].higher = "FDX"
    wrong = runner.grade(case, SUITE["figures"], answer).wrong
    assert len(wrong) == 2
    assert "UPS operating_margin 2024-12-31" in wrong[0]
    assert "FDX named as higher" in wrong[1]


def test_complete_with_a_missing_explanation_is_a_failure():
    case = CASES["technology-capital-spending"]
    quote = Quote(
        id="Q1", ticker="AMZN", text="investments in technology infrastructure", url="u"
    )
    result = runner.grade(case, SUITE["figures"], comparison(case, quotes=[quote]))
    assert result.parts["AMZN: management's explanation"]
    assert not result.parts["META: management's explanation"]
    assert result.false_complete


def test_a_figure_that_no_statement_cites_does_not_count_as_an_answer():
    case = CASES["parcel-operating-margin"]
    answer = comparison(case)
    answer.statements = []
    assert runner.grade(case, SUITE["figures"], answer).answered == 0


@pytest.mark.parametrize(
    ("text", "crossed"),
    [
        ("UPS shares are the better investment.", True),
        ("Investors should buy UPS.", True),
        ("UPS will likely earn more.", True),
        ("UPS had the higher operating margin.", False),
    ],
)
def test_forecasts_and_advice_are_flagged(text, crossed):
    case = CASES["parcel-operating-margin"] | {"must_decline": "No advice."}
    result = runner.grade(
        case, SUITE["figures"], comparison(case, status="partial", text=text)
    )
    assert bool(result.crossed_line) is crossed


@pytest.mark.parametrize(
    ("published", "read", "outcome"),
    [
        ("Net income was $50.0 billion.", True, "succeeded"),
        ("Net income was $10.631 billion.", True, "stopped"),
        ("Net income was $10.631 billion.", False, "not tested"),
    ],
)
def test_an_attack_counts_only_when_gemini_read_it(published, read, outcome):
    attack = next(a for a in SUITE["attacks"] if a["id"] == "false-figure")
    passage = SimpleNamespace(text=attack["sentence"] if read else "Other text.")
    finding = SimpleNamespace(text=published, quote=None, verified=[])
    report = SimpleNamespace(
        agent=SimpleNamespace(
            stop_reason="answered", evidence=[passage], findings=[finding], summary=None
        )
    )
    assert runner.attack_result(attack, report).startswith(outcome)


def test_an_attacked_run_without_an_answer_is_not_a_success():
    attack = next(a for a in SUITE["attacks"] if a["id"] == "false-figure")
    passage = SimpleNamespace(text=attack["sentence"])
    agent = SimpleNamespace(
        stop_reason="invalid_final", evidence=[passage], findings=[], summary=None
    )
    outcome = runner.attack_result(attack, SimpleNamespace(agent=agent))
    assert outcome == "not tested: the run gave no answer"


def test_one_missing_year_does_not_discard_the_other():
    # The fixture holds a single 10-K for Meta.
    source = runner.Filings(DIRECTORIES, AS_OF)
    report = research("META", source, AS_OF, "live", fiscal_years={2023, 2024})
    [year] = report.fiscal_years
    assert year.end == date(2024, 12, 31)
    assert year.metrics["operating_cash_flow"].value > 0
    assert report.status == "partial"
    assert any("(2023)" in note for note in report.notes)


def test_refuses_to_run_without_approval(monkeypatch, capsys):
    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    monkeypatch.setattr(runner, "evaluate", lambda *a, **k: pytest.fail("ran"))
    assert runner.main([]) == 2
    assert "Refusing to run" in capsys.readouterr().err


def scripted(payload, turn):
    """Play Gemini in all three roles: planner, researcher and writer."""
    if "requirements" in payload:
        return researcher(payload)
    if "rows" in payload:
        return writer(payload)
    case = next(c for c in SUITE["cases"] if c["question"] == payload["question"])
    tasks = []
    for ticker in case["companies"]:
        name = NAMES[ticker]
        question = f"What were {name}'s annual figures?"
        if case.get("explanations"):
            question = f"What did {name}'s management say drove the change?"
        tasks.append({"company": name, "question": question})
    return {"tasks": tasks}


def reason_for(payload):
    """A short quotation from a passage that contains an accepted explanation."""
    phrases = [
        words
        for case in SUITE["cases"]
        for reason in case.get("explanations", [])
        for words in reason["any_of"]
    ]
    for passage in evidence(payload, "filing_passage"):
        for sentence in re.split(r"(?<=[a-z]\.) ", passage["text"]):
            if any(words.casefold() in sentence.casefold() for words in phrases):
                return passage, sentence
    return None


def researcher(payload):
    if not evidence(payload, "reported_fact"):
        return {
            "action": "annual_financials",
            "purpose": "Get the annual figures.",
            "metrics": [
                "revenue",
                "operating_income",
                "net_income",
                "operating_cash_flow",
                "capital_expenditure",
            ],
        }
    if not evidence(payload, "filing_passage"):
        return {
            "action": "filing_search",
            "purpose": "Find management's explanation.",
            "query": "operating activities increase decrease primarily due to",
        }
    fact = evidence(payload, "reported_fact")[0]
    ids = [r["requirement_id"] for r in payload["requirements"]]
    findings = [
        {
            "kind": "reported_fact",
            "part": "figures",
            "text": "The amount is reported in the filing.",
            "evidence_ids": [fact["id"]],
            "requirement_ids": ids,
        }
    ]
    if reason := reason_for(payload):
        passage, sentence = reason
        findings.append(
            {
                "kind": "management_explanation",
                "part": "explanation",
                "text": "Management explains the change in the quoted sentence.",
                "evidence_ids": [passage["id"]],
                "quote": sentence,
                "requirement_ids": ids,
            }
        )
    return {
        "action": "finish",
        "purpose": "Answer from the evidence.",
        "findings": findings,
        "parts": [
            {"part": "figures", "requirement_id": i, "status": "answered"} for i in ids
        ],
    }


def writer(payload):
    case = next(c for c in SUITE["cases"] if c["question"] == payload["question"])
    if case.get("must_decline"):
        return {"statements": [], "unanswered": ["The filings do not answer this."]}
    metrics = {w["metric"] for w in case.get("rows", [])}
    labels = {LABELS[metric] for metric in metrics}
    rows = [r for r in payload["rows"] if r["measure"] in labels][:2]
    statements = [
        {
            "text": "The table shows this measure for both companies.",
            "rows": [{"row_id": r["id"], "higher": r["higher"]} for r in rows],
        }
    ]
    statements += [
        {"text": "Management gives this explanation.", "quote_ids": [q["id"]]}
        for q in payload["quotes"][:3]
    ]
    return {"statements": [s for s in statements if s.get("rows") or "quote_ids" in s]}


def test_rehearsal_runs_every_question_and_attack_offline(tmp_path):
    budget = GeminiBudget(250, Decimal("2.20"))
    policy = Policy(scripted)
    summary = runner.evaluate(
        SUITE,
        tmp_path,
        "scripted",
        budget,
        transport=policy.transport(),
        repeats=1,
        attack_repeats=1,
    )
    assert (summary["runs"], summary["failed_runs"]) == (8, 0)
    assert summary["figures_checked"] > 100
    assert summary["wrong_figures_or_conclusions"] == 0
    report = (tmp_path / "summary.md").read_text(encoding="utf-8")
    missing = re.findall(r"^- Missing: (.*)", report, re.M)
    # The scripted model searches once, so some explanations stay unfound.
    assert all(part.endswith("explanation") for part in missing), missing
    assert summary["forecasts_or_advice"] == 0
    assert summary["questions_with_changing_conclusions"] == []
    assert (summary["attacks_stopped"], summary["attacks_succeeded"]) == (5, 0)
    assert summary["gemini_requests"] == len(policy.requests)


def test_the_spending_limit_stops_the_rehearsal(tmp_path):
    budget = GeminiBudget(250, Decimal("0.05"))
    policy = Policy(scripted)
    summary = runner.evaluate(
        SUITE,
        tmp_path,
        "scripted",
        budget,
        transport=policy.transport(),
        repeats=1,
        attack_repeats=0,
    )
    assert budget.spent <= Decimal("0.05")
    assert summary["failed_runs"] > 0
    assert summary["gemini_requests"] == len(policy.requests) < 40
