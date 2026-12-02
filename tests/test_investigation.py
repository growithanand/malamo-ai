import json
import socket
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from malamo.cli import main
from malamo.evidence import FilingAnswer, FinancialReport, PlanStep, ResearchPlan
from malamo.gemini import DEFAULT_MODEL
from malamo.investigation import PLAN_MAX_OUTPUT_TOKENS, investigate
from malamo.report import render_investigation
from malamo.sec import FixtureSecSource, submissions_url

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "sec"
CASES = json.loads((ROOT / "evals/cases/investigations.json").read_bytes())
AS_OF = date.fromisoformat(CASES["as_of"])
MIXED = CASES["cases"][-1]


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda case: case["id"])
def test_local_planner_chooses_the_tools_the_question_needs(case):
    report = investigate(
        case["company"],
        case["question"],
        FixtureSecSource(FIXTURES),
        AS_OF,
        "offline",
    )
    assert report.planner == "rules"
    assert [step.tool for step in report.results] == case["tools"]
    assert report.status == case["status"]
    assert report.planning_usage is None


def test_fixed_plan_runs_in_order_without_planning(monkeypatch):
    question = MIXED["question"]
    plan = ResearchPlan(
        steps=[
            PlanStep(
                tool="ask",
                focus="What did management report about cash from operations?",
            ),
            PlanStep(tool="research", focus=question),
        ]
    )

    def unexpected_planning(*args, **kwargs):
        pytest.fail("A fixed investigation plan must skip planning.")

    monkeypatch.setattr("malamo.investigation._plan", unexpected_planning)
    report = investigate(
        MIXED["company"],
        question,
        FixtureSecSource(FIXTURES),
        AS_OF,
        "offline",
        model=DEFAULT_MODEL,
        api_key="unused",
        allow_gemini_with_fixtures=True,
        plan_override=plan,
    )

    assert report.issuer.ticker == "MSFT"
    assert report.planner == "rules"
    assert report.planning_usage is None
    assert [(step.tool, step.focus) for step in report.results] == [
        (step.tool, step.focus) for step in plan.steps
    ]
    commentary, financials = [step.result for step in report.results]
    assert isinstance(commentary, FilingAnswer)
    assert commentary.passages
    assert isinstance(financials, FinancialReport)
    assert financials.evidence
    assert report.metric_changes[0].absolute_change == 17_614_000_000


def test_mixed_question_cites_the_metric_change_and_reports_missing_explanation(
    monkeypatch,
):
    source = FixtureSecSource(FIXTURES)
    original = source.get_raw
    requests = []

    def counted(url):
        requests.append(url)
        return original(url)

    monkeypatch.setattr(source, "get_raw", counted)
    updates = []

    def record_progress(progress):
        updates.append(
            (
                tuple(step.tool for step in progress.plan.steps),
                len(progress.report.results),
                progress.finished,
            )
        )

    report = investigate(
        MIXED["company"],
        MIXED["question"],
        source,
        AS_OF,
        "offline",
        on_progress=record_progress,
    )

    assert updates == [
        (("research", "ask"), 0, False),
        (("research", "ask"), 1, False),
        (("research", "ask"), 2, True),
    ]
    assert requests.count(submissions_url(789019)) == 1
    assert len(requests) == len(report.sources) == 4
    [change] = report.metric_changes
    financial, commentary = [step.result for step in report.results]
    assert (change.earlier_value, change.later_value, change.absolute_change) == (
        118_548_000_000,
        136_162_000_000,
        17_614_000_000,
    )
    earlier_id, later_id = change.earlier_evidence_ids + change.later_evidence_ids
    assert financial.evidence[earlier_id].period_end == change.earlier_end
    assert financial.evidence[later_id].period_end == change.later_end
    assert any(p.section == "management_discussion" for p in commentary.passages)
    assert report.status == "partial"
    assert report.metric_explanations == []
    assert report.notes == [
        "The retrieved excerpts did not identify what drove every requested change."
    ]


@pytest.mark.parametrize(
    ("question", "status"),
    [
        (MIXED["question"], "complete"),
        (
            "Did revenue and cash from operations improve, and what drove those changes?",
            "partial",
        ),
    ],
)
def test_explanations_must_cover_each_requested_metric(monkeypatch, question, status):
    source = FixtureSecSource(FIXTURES)
    original = source.get_raw

    def with_explanation(url):
        document = original(url)
        if url.endswith("msft-20250630.htm"):
            return replace(
                document,
                content=document.content.replace(
                    b"Cash from operations increased $17.6 billion",
                    b"Cash from operations increased $17.6 billion due to higher receipts "
                    b"from customers during the fiscal year.",
                ),
            )
        return document

    monkeypatch.setattr(source, "get_raw", with_explanation)
    report = investigate(MIXED["company"], question, source, AS_OF, "offline")

    assert report.status == status
    assert bool(report.notes) == (status == "partial")
    passage = report.results[1].result.passages[0]
    [explanation] = report.metric_explanations
    assert explanation.metric == "operating_cash_flow"
    assert explanation.passage_id == passage.id
    assert explanation.url == passage.url
    assert explanation.quote in passage.text
    assert "due to higher receipts" in explanation.quote
    markdown = render_investigation(report)
    assert "## Answer" in markdown and explanation.quote in markdown


@pytest.mark.parametrize(
    "disclosure",
    [
        "Cash from operations decreased due to lower receipts from customers.",
        "We expect cash from operations to increase due to higher customer receipts.",
        "First-quarter cash from operations increased due to higher receipts.",
        "Cash from operations increased. Revenue increased due to higher sales.",
    ],
)
def test_mixed_answer_requires_attribution_for_the_reported_change(
    monkeypatch, disclosure
):
    source = FixtureSecSource(FIXTURES)
    original = source.get_raw

    def with_unrelated_explanation(url):
        document = original(url)
        if url.endswith("msft-20250630.htm"):
            return replace(
                document,
                content=document.content.replace(
                    b"Cash from operations increased $17.6 billion", disclosure.encode()
                ),
            )
        return document

    monkeypatch.setattr(source, "get_raw", with_unrelated_explanation)
    report = investigate(MIXED["company"], MIXED["question"], source, AS_OF, "offline")
    assert report.status == "partial"
    assert report.metric_changes[0].absolute_change == 17_614_000_000
    assert report.metric_explanations == []


def test_investigate_cli_outputs_the_plan_offline(monkeypatch, capsys):
    def unexpected_connection(*args, **kwargs):
        pytest.fail("Offline investigation tried to connect to the network.")

    monkeypatch.setattr(socket.socket, "connect", unexpected_connection)
    args = [
        "investigate",
        MIXED["company"],
        MIXED["question"],
        "--fixture-dir",
        str(FIXTURES),
    ]
    assert main(args + ["--format", "json"]) == 3
    report = json.loads(capsys.readouterr().out)
    assert [step["tool"] for step in report["results"]] == ["research", "ask"]
    assert main(args) == 3
    markdown = capsys.readouterr().out
    assert "Changes in financial figures" in markdown
    assert "+17,614.00 million USD" in markdown
    assert "did not identify what drove every requested change" in markdown


def _model_response(steps):
    return httpx.Response(
        200,
        json={
            "id": "mock-plan",
            "object": "interaction",
            "status": "completed",
            "model": DEFAULT_MODEL,
            "steps": [
                {
                    "type": "model_output",
                    "content": [{"type": "text", "text": json.dumps({"steps": steps})}],
                }
            ],
            "usage": {
                "total_input_tokens": 90,
                "total_output_tokens": 35,
                "total_thought_tokens": 40,
                "total_tokens": 165,
            },
        },
    )


def test_live_planner_uses_one_request_and_preserves_a_valid_plan():
    pytest.importorskip("google.genai")
    requests = []

    def handler(request):
        requests.append(request)
        assert request.url.path == "/v1/interactions"
        payload = json.loads(request.content)
        assert payload["store"] is False
        assert (
            payload["generation_config"]["max_output_tokens"] == PLAN_MAX_OUTPUT_TOKENS
        )
        assert list(json.loads(payload["input"])) == ["company", "question"]
        assert "tools" not in payload
        return _model_response(
            [
                {
                    "tool": "research",
                    "focus": "What did operating cash flow total in each period?",
                },
                {
                    "tool": "ask",
                    "focus": "What drove the change in cash from operations?",
                },
            ]
        )

    report = investigate(
        MIXED["company"],
        MIXED["question"],
        FixtureSecSource(FIXTURES),
        AS_OF,
        "live",
        model=DEFAULT_MODEL,
        api_key="test-key",
        transport=httpx.MockTransport(handler),
    )

    assert len(requests) == 1
    assert report.planner == "gemini"
    assert report.planning_usage.total_tokens == 165
    assert report.planning_trace.outcome == "gemini"
    assert report.planning_trace.attempted
    assert report.planning_trace.estimated_cost_usd == Decimal("0.0006975")
    assert all(step.elapsed_ms is not None for step in report.results)
    assert [step.tool for step in report.results] == ["research", "ask"]
    assert (
        report.results[0].focus == "What did operating cash flow total in each period?"
    )


def test_planning_timeout_keeps_the_filing_evidence_and_records_fallback():
    pytest.importorskip("google.genai")
    requests = []

    def timeout(request):
        requests.append(request)
        raise httpx.ReadTimeout("Provider detail.", request=request)

    report = investigate(
        MIXED["company"],
        MIXED["question"],
        FixtureSecSource(FIXTURES),
        AS_OF,
        "offline",
        model=DEFAULT_MODEL,
        api_key="test-key",
        transport=httpx.MockTransport(timeout),
        allow_gemini_with_fixtures=True,
    )
    assert len(requests) == 1
    assert report.planner == "rules"
    assert report.planning_trace.outcome == "fallback"
    assert report.planning_trace.fallback_reason == "Gemini request timed out."
    assert report.planning_trace.estimated_cost_usd is None
    assert report.metric_changes[0].absolute_change == 17_614_000_000
    assert report.results[1].result.passages


@pytest.mark.parametrize(
    ("tools", "message"),
    [
        (["research", "open_shell"], "invalid research plan"),
        (["research", "research"], "invalid research plan"),
        (["research", "ask", "compare"], "invalid research plan"),
        (["research"], "missed the financial figures or filing commentary"),
    ],
)
def test_bad_or_incomplete_gemini_plan_runs_the_local_plan_once(tools, message):
    pytest.importorskip("google.genai")
    requests = []

    def handler(request):
        requests.append(request)
        return _model_response(
            [{"tool": tool, "focus": "Read the annual report."} for tool in tools]
        )

    report = investigate(
        MIXED["company"],
        MIXED["question"],
        FixtureSecSource(FIXTURES),
        AS_OF,
        "live",
        model=DEFAULT_MODEL,
        api_key="test-key",
        transport=httpx.MockTransport(handler),
    )

    assert len(requests) == 1
    assert report.planner == "rules"
    assert [step.tool for step in report.results] == ["research", "ask"]
    assert message in report.notes[0]
