import hashlib
import json
import socket
from pathlib import Path

import httpx
import pytest

from malamo.cli import main
from malamo.evaluation import evaluate
from malamo.gemini import DEFAULT_MODEL
from malamo.investigation import investigate

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "evals" / "cases" / "investigations.json"
FIXTURES = ROOT / "tests" / "fixtures" / "sec"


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


def test_gemini_comparison_shares_the_snapshot_and_does_not_credit_fallback():
    pytest.importorskip("google.genai")
    requests = []

    def reply(request):
        assert request.url.path == "/v1/interactions"
        prompt = json.loads(json.loads(request.content)["input"])
        assert set(prompt) == {"company", "question"}
        requests.append(prompt["question"])
        steps = (
            [{"tool": "ask", "focus": "What does Apple sell?"}]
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
    _, fallback = [case for case in report.cases if case.planner_requested == "gemini"]
    assert fallback.planner_used == "rules" and fallback.tools_match
    assert not fallback.passed
