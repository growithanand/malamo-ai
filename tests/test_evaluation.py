import hashlib
import json
import socket
import subprocess
import sys
from datetime import date
from pathlib import Path
from statistics import median

import httpx
import pytest

from malamo.cli import main
from malamo.evaluation import EvaluationError, evaluate, gemini_first_run
from malamo.evidence import (
    Investigation,
    InvestigationClaim,
    InvestigationSynthesis,
    PlanningTrace,
)
from malamo.gemini import DEFAULT_MODEL
from malamo.investigation import filing_passages, investigate
from malamo.report_history import load_report

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "evals" / "cases" / "investigations.json"
BENCHMARK = CASES.with_name("research-benchmark.json")
FIXTURES = ROOT / "tests" / "fixtures" / "sec"
FULL_CASES = CASES.with_name("full-filing-holdout.json")
FULL_FIXTURES = ROOT / "evals" / "fixtures" / "full-filings"
SAVED_GEMINI = ROOT / "evals" / "results" / "full-filing-gemini.json"
RELEASE_RUNNER = ROOT / "scripts" / "evaluate_investigations.py"
INVESTOR_CASES = CASES.with_name("investor-release.json")
INVESTOR_FIXTURES = ROOT / "evals" / "fixtures" / "investor-filings"


def test_evaluation_cli_checks_tool_coverage_and_cited_evidence_offline(
    monkeypatch, capsys
):
    def unexpected_connection(*args, **kwargs):
        pytest.fail("The default evaluation attempted a network connection.")

    monkeypatch.setattr(socket.socket, "connect", unexpected_connection)
    monkeypatch.setenv("GEMINI_API_KEY", "unused-test-key")
    args = ["evaluate", "--cases", str(CASES), "--fixture-dir", str(FIXTURES)]
    assert main(args + ["--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    [score] = report["scores"]
    assert score["planner"] == "rules"
    assert (
        score["cases_passed"] == score["tool_matches"] == score["coverage_matches"] == 5
    )
    assert score["evidence_matches"] == score["evidence_checks"] == 7
    assert score["reported_tokens"] is None
    assert report["dataset_sha256"] == hashlib.sha256(CASES.read_bytes()).hexdigest()
    assert (
        report["fixture_manifest_sha256"]
        == hashlib.sha256((FIXTURES / "manifest.json").read_bytes()).hexdigest()
    )
    assert main(args) == 0
    assert "| rules | 5/5 | 5/5 | 5/5 | 7/7 |" in capsys.readouterr().out


def test_release_runner_grades_and_reopens_a_historical_answer_offline(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    output = tmp_path / "release"
    completed = subprocess.run(
        [
            sys.executable,
            str(RELEASE_RUNNER),
            "--planner",
            "rules",
            "--case",
            "deere-historical-cash-flow",
            "--cases",
            str(INVESTOR_CASES),
            "--fixture-dir",
            str(INVESTOR_FIXTURES),
            "--output",
            str(output),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert "rules: deere-historical-cash-flow saved" in completed.stdout
    result = json.loads((output / "run.json").read_bytes())
    [case] = result["cases"]
    assert case["evidence_passed"] is True
    report = load_report(output / "history.sqlite", case["saved_report_id"])
    assert report.metric_changes[0].absolute_change == 3_890_000_000
    assert result["totals"]["gemini_request_attempts"] == 0
    assert result["totals"]["estimated_cost_usd"] == "0"


@pytest.mark.parametrize(
    ("kind", "plan", "status", "summary", "evidence", "expected"),
    [
        ("figures", "gemini", "complete", None, True, "ready_for_review"),
        ("mixed", "gemini", "complete", "written", True, "ready_for_review"),
        ("mixed", "gemini", "complete", None, True, "summary_unavailable"),
        (
            "commentary",
            "gemini",
            "partial",
            "written_with_gaps",
            True,
            "summary_unavailable",
        ),
        ("comparison", "gemini", "partial", "written", True, "incomplete_report"),
        ("mixed", "fallback", "complete", "written", True, "planning_fallback"),
        ("figures", None, "failed", None, False, "no_gemini_plan"),
        ("figures", "gemini", "complete", None, False, "evidence_check_failed"),
        ("missing", "gemini", "partial", None, True, "ready_for_review"),
        ("missing", "gemini", "partial", "written", True, "unexpected_answer"),
    ],
)
def test_gemini_first_run_gate_distinguishes_model_answers_from_fallbacks(
    kind, plan, status, summary, evidence, expected
):
    report = Investigation(
        company_query="MSFT",
        question="What changed in the filing?",
        as_of=date(2025, 11, 1),
        mode="offline",
        status=status,
        planning_trace=PlanningTrace(outcome=plan) if plan else None,
    )
    if summary:
        claim = InvestigationClaim(
            text="Operating cash flow increased.",
            evidence_id="P1",
            quote="Operating cash flow increased.",
            url="https://www.sec.gov/",
        )
        report.synthesis = InvestigationSynthesis(
            outcome=summary, elapsed_ms=0, claims=[claim]
        )
    assert gemini_first_run(kind, report, evidence) == expected
    if kind == "mixed" and expected == "ready_for_review":
        assert (
            gemini_first_run(kind, report, evidence, synthesis_evidence_passed=False)
            == "summary_input_gap"
        )


@pytest.mark.parametrize(("retry_flag", "required"), [([], 48), (["--retry-503"], 72)])
def test_paired_release_rejects_an_underfunded_request_budget_before_running(
    tmp_path, monkeypatch, retry_flag, required
):
    monkeypatch.setenv("GEMINI_API_KEY", "unused-test-key")
    output = tmp_path / "release"
    completed = subprocess.run(
        [
            sys.executable,
            str(RELEASE_RUNNER),
            "--planner",
            "both",
            "--max-gemini-requests",
            str(required - 1),
            "--cases",
            str(INVESTOR_CASES),
            "--fixture-dir",
            str(INVESTOR_FIXTURES),
            "--output",
            str(output),
            *retry_flag,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert completed.returncode == 1
    assert f"up to {required} Gemini requests" in completed.stderr
    assert not output.exists()


def test_reviewer_omission_suite_preserves_the_evidence_in_each_pair(tmp_path):
    output = tmp_path / "omissions"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.prepare_review_omissions",
            "--output",
            str(output),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    corpus = json.loads((output / "cases.json").read_bytes())
    rubric = json.loads((output / "rubric.json").read_bytes())
    assert len(corpus["cases"]) == 13
    assert rubric["max_gemini_requests_per_model"] == 26
    assert {case["id"] for case in corpus["cases"]} == rubric["cases"].keys()

    for case_id, row in rubric["cases"].items():
        content = (output / "reports" / f"{case_id}.json").read_bytes()
        assert hashlib.sha256(content).hexdigest() == row["report_sha256"]
        control_path = output / "reports" / f"{row['source_case_id']}-control.json"
        control_bytes = control_path.read_bytes()
        assert hashlib.sha256(control_bytes).hexdigest() == row["source_report_sha256"]
        if row["variant"] == "control":
            assert row["expected_decision"] == "accept"
            continue
        control = Investigation.model_validate_json(control_bytes)
        candidate = Investigation.model_validate_json(content)
        assert candidate.synthesis is not None and control.synthesis is not None
        assert candidate.synthesis.claims != control.synthesis.claims
        if row["variant"] == "omission":
            assert row["expected_decision"] == "revise"
            assert not row["baseline_passed"]
            assert candidate.model_dump(exclude={"synthesis"}) == control.model_dump(
                exclude={"synthesis"}
            )
        else:
            assert row["expected_decision"] == "evidence_gap"
            assert candidate.status == "partial"
            withheld = row["withheld_evidence_id"]
            assert list(filing_passages(candidate.results)) == [
                (filing, passage)
                for filing, passage in filing_passages(control.results)
                if passage.id != withheld
            ]
            assert candidate.synthesis.claims == [
                claim
                for claim in control.synthesis.claims
                if claim.evidence_id != withheld
            ]


def test_saved_gemini_plan_replays_against_the_filing_without_network(
    monkeypatch, capsys
):
    def unexpected_connection(*args, **kwargs):
        pytest.fail("Saved-plan replay attempted a network connection.")

    monkeypatch.setattr(socket.socket, "connect", unexpected_connection)
    args = [
        "evaluate",
        "--cases",
        str(FULL_CASES),
        "--fixture-dir",
        str(FULL_FIXTURES),
        "--saved-plans",
        str(SAVED_GEMINI),
        "--case",
        "union-pacific-company-defined-free-cash-flow",
        "--format",
        "json",
    ]
    assert main(args) == 1  # The local planner misses this case.
    report = json.loads(capsys.readouterr().out)
    rules, replay = report["cases"]
    assert not rules["passed"]
    assert replay["planner_requested"] == replay["planner_used"] == "gemini_replay"
    assert replay["passed"] and replay["tools_used"] == ["ask"]
    original = json.loads(SAVED_GEMINI.read_bytes())
    saved = next(
        row
        for row in original["cases"]
        if row["planner_used"] == "gemini" and row["case_id"] == replay["case_id"]
    )
    assert replay["tool_focuses"] == saved["tool_focuses"]
    assert replay["planning_usage"] is None


def test_saved_gemini_plans_require_the_original_snapshot():
    with pytest.raises(EvaluationError, match="original cases and SEC snapshot"):
        evaluate(FULL_CASES, FIXTURES, saved_plans=SAVED_GEMINI)


def test_wrong_citation_anchor_is_an_evaluation_failure(tmp_path, capsys):
    dataset = json.loads(CASES.read_bytes())
    dataset["cases"][0]["passages"][0]["anchor"] = "a-different-section"
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(dataset), encoding="utf-8")

    assert (
        main(
            [
                "evaluate",
                "--cases",
                str(path),
                "--fixture-dir",
                str(FIXTURES),
                "--case",
                "apple-business",
                "--format",
                "json",
            ]
        )
        == 1
    )
    report = json.loads(capsys.readouterr().out)
    [case] = report["cases"]
    assert case["tools_match"] and case["coverage_matches"]
    assert case["evidence"][0]["matched"] is False
    assert case["passed"] is False


def test_same_period_without_the_right_metric_evidence_does_not_pass(monkeypatch):
    def with_mismatched_citation(*args, **kwargs):
        report = investigate(*args, **kwargs)
        [change] = report.metric_changes
        financial = report.results[0].result
        change.earlier_evidence_ids = (
            financial.fiscal_years[-2].metrics["revenue"].evidence_ids
        )
        return report

    monkeypatch.setattr("malamo.evaluation.investigate", with_mismatched_citation)
    report = evaluate(CASES, FIXTURES, case_ids=["microsoft-reported-cash-flow"])

    [case] = report.cases
    assert not case.passed
    assert not case.evidence[0].matched


def test_reviewed_metric_citations_check_the_accession(tmp_path):
    dataset = json.loads(CASES.read_bytes())
    reviewed = next(
        case
        for case in dataset["cases"]
        if case["id"] == "microsoft-reported-cash-flow"
    )
    dataset["cases"] = [reviewed]
    [change] = reviewed["metric_changes"]
    change["earlier_accession"] = change["later_accession"] = "0000950170-25-100235"
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(dataset), encoding="utf-8")
    assert evaluate(path, FIXTURES).cases[0].passed

    change["earlier_accession"] = "0000950170-24-087843"
    path.write_text(json.dumps(dataset), encoding="utf-8")
    [case] = evaluate(path, FIXTURES).cases
    assert case.tools_match and case.coverage_matches
    assert not case.evidence[0].matched and not case.passed


def test_fixed_baseline_scores_outcomes_without_changing_cli_status(capsys):
    args = [
        "evaluate",
        "--cases",
        str(CASES),
        "--fixture-dir",
        str(FIXTURES),
        "--case",
        "apple-business",
        "--case",
        "apple-component-supply",
        "--format",
        "json",
    ]
    assert main(args) == 0
    adaptive = json.loads(capsys.readouterr().out)
    assert main([*args, "--fixed-baseline"]) == 0
    comparison = json.loads(capsys.readouterr().out)

    fixed, rules = comparison["scores"]
    assert (fixed["planner"], rules["planner"]) == ("fixed", "rules")
    assert rules["cases_passed"] == rules["outcomes_passed"] == 2
    assert rules["cases_passed"] == adaptive["scores"][0]["cases_passed"]
    assert fixed["cases_passed"] == fixed["tool_matches"] == 0
    assert fixed["outcomes_passed"] == 1
    fixed_business, fixed_supply = [
        case for case in comparison["cases"] if case["planner_requested"] == "fixed"
    ]
    assert fixed_business["planner_used"] == "fixed"
    assert fixed_business["tools_expected"] == ["ask"]
    assert fixed_business["tools_used"] == ["research", "ask"]
    assert fixed_business["outcome_passed"]
    assert not fixed_business["passed"]
    assert not fixed_supply["outcome_passed"]

    for score in comparison["scores"]:
        times = [
            case["elapsed_ms"]
            for case in comparison["cases"]
            if case["planner_requested"] == score["planner"]
        ]
        assert score["median_ms"] == round(median(times), 3)
        assert score["p95_ms"] == max(times)


def test_case_cutoff_selects_filing_before_the_dataset_cutoff(tmp_path):
    dataset = json.loads(CASES.read_bytes())
    business, *_ = dataset["cases"]
    business["as_of"] = "2025-10-30"
    business["passages"][0].update(
        accession="0000320193-24-000123",
        anchor="i7bfbfbe54b9647b1b4ba4ff4e0aba09d_13",
    )
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(dataset), encoding="utf-8")

    report = evaluate(path, FIXTURES, case_ids=[business["id"]])

    [case] = report.cases
    assert report.as_of == date(2025, 11, 1)
    assert case.as_of == date(2025, 10, 30)
    assert case.outcome_passed and case.passed
    assert case.evidence[0].matched


def test_reviewed_development_benchmark_preserves_plans_and_evidence():
    report = evaluate(BENCHMARK, FIXTURES)
    failures = [case.case_id for case in report.cases if not case.passed]
    assert failures == []


def test_fixed_baseline_preserves_rule_failure_for_different_tool_order(
    tmp_path, capsys
):
    dataset = json.loads(BENCHMARK.read_bytes())
    reviewed = next(
        case
        for case in dataset["cases"]
        if case["id"] == "apple-total-and-regional-sales"
    )
    reviewed["tools"].reverse()
    dataset["cases"] = [reviewed]
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(dataset), encoding="utf-8")
    args = [
        "evaluate",
        "--cases",
        str(path),
        "--fixture-dir",
        str(FIXTURES),
        "--format",
        "json",
    ]

    assert main(args) == 1
    capsys.readouterr()
    assert main([*args, "--fixed-baseline"]) == 1
    report = json.loads(capsys.readouterr().out)

    for case in report["cases"]:
        assert case["tools_expected"] == ["ask", "research"]
        assert case["tools_used"] == ["research", "ask"]
        assert case["outcome_passed"]
        assert not case["tools_match"] and not case["passed"]


def test_case_cutoff_cannot_exceed_the_dataset_cutoff(tmp_path):
    dataset = json.loads(CASES.read_bytes())
    dataset["cases"][0]["as_of"] = "2025-11-02"
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(dataset), encoding="utf-8")

    with pytest.raises(EvaluationError, match="Cannot read a valid evaluation dataset"):
        evaluate(path, FIXTURES)


def test_derived_figure_requires_citations_for_all_inputs(monkeypatch):
    case_id = "apple-free-and-operating-cash-flow"
    baseline = evaluate(BENCHMARK, FIXTURES, case_ids=[case_id])
    assert baseline.cases[0].outcome_passed

    def with_missing_capex_citation(*args, **kwargs):
        report = investigate(*args, **kwargs)
        change = next(
            change
            for change in report.metric_changes
            if change.metric == "free_cash_flow"
        )
        financial = report.results[0].result
        year = next(
            year for year in financial.fiscal_years if year.end == change.earlier_end
        )
        cash_flow_ids = year.metrics["operating_cash_flow"].evidence_ids
        year.metrics["free_cash_flow"].evidence_ids = cash_flow_ids
        change.earlier_evidence_ids = cash_flow_ids
        return report

    monkeypatch.setattr("malamo.evaluation.investigate", with_missing_capex_citation)
    report = evaluate(BENCHMARK, FIXTURES, case_ids=[case_id])

    [case] = report.cases
    free_cash_flow, operating_cash_flow = case.evidence
    assert case.tools_match and case.coverage_matches
    assert not free_cash_flow.matched
    assert operating_cash_flow.matched
    assert not case.outcome_passed and not case.passed


def test_gemini_comparison_shares_the_snapshot_and_does_not_credit_fallback():
    pytest.importorskip("google.genai")
    requests = []

    def reply(request):
        assert request.url.path == "/v1/interactions"
        prompt = json.loads(json.loads(request.content)["input"])
        assert set(prompt) == {"company", "question"}
        requests.append(prompt["question"])
        steps = (
            [{"tool": "ask", "focus": "What products and services does Apple sell?"}]
            if "Apple" in prompt["company"]
            else []
        )
        return httpx.Response(
            200,
            json={
                "id": "fixture-plan",
                "object": "interaction",
                "status": "completed",
                "model": DEFAULT_MODEL,
                "steps": [
                    {
                        "type": "model_output",
                        "content": [
                            {"type": "text", "text": json.dumps({"steps": steps})}
                        ],
                    }
                ],
                "usage": {
                    "total_input_tokens": 100,
                    "total_output_tokens": 27,
                    "total_tokens": 127,
                },
            },
        )

    report = evaluate(
        CASES,
        FIXTURES,
        case_ids=["apple-business", "microsoft-reported-cash-flow"],
        model=DEFAULT_MODEL,
        api_key="test-key",
        transport=httpx.MockTransport(reply),
    )

    assert len(requests) == 2
    rules, gemini = report.scores
    assert rules.cases_passed == 2
    assert gemini.cases_passed == 1
    assert gemini.fallbacks == 1
    assert gemini.evidence_matches == 1 and gemini.evidence_checks == 2
    assert gemini.reported_tokens == 254
    apple, fallback = [
        case for case in report.cases if case.planner_requested == "gemini"
    ]
    assert apple.tool_focuses == ["What products and services does Apple sell?"]
    assert fallback.planner_used == "rules" and fallback.tools_match
    assert fallback.tool_focuses == [fallback.question]
    assert not fallback.passed
