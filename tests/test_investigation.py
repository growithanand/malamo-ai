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
from malamo.synthesis import COMPARISON_OUTPUT_TOKENS

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "sec"
FULL_FILINGS = ROOT / "evals" / "fixtures" / "full-filings"
UNSEEN_FILINGS = ROOT / "evals" / "fixtures" / "unseen-filings"
INVESTOR_FILINGS = ROOT / "evals" / "fixtures" / "investor-filings"
RELEASE_FILINGS = ROOT / "evals" / "fixtures" / "release-filings"
FIRST_RUN_FILINGS = ROOT / "evals" / "fixtures" / "gemini-first-run-filings"
FIRST_RUN_CASES = {
    case["id"]: case
    for case in json.loads((ROOT / "evals/cases/gemini-first-run.json").read_bytes())[
        "cases"
    ]
}
REVIEW_HOLDOUT_CASES = {
    case["id"]: case
    for case in json.loads((ROOT / "evals/cases/adk-review-holdout.json").read_bytes())[
        "cases"
    ]
}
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


def test_ups_cash_flow_keeps_short_bullets_with_their_attribution():
    source = FixtureSecSource(UNSEEN_FILINGS)
    report = investigate(
        "UPS",
        "How much did UPS's operating cash flow change in 2024, and what two factors did management list as reducing it?",
        source,
        source.manifest.as_of,
        "offline",
    )

    assert report.status == "complete"
    [change] = report.metric_changes
    assert change.absolute_change == -116_000_000
    [explanation] = report.metric_explanations
    assert "reduction in net income" in explanation.quote
    assert "Increased 401(k) plan contributions" in explanation.quote
    assert "Hurricane Helene" not in explanation.quote
    answer = report.results[1].result
    assert explanation.url == next(
        p.url for p in answer.passages if p.id == explanation.passage_id
    )


def test_starbucks_cash_flow_links_the_change_and_offsets_across_sentences():
    source = FixtureSecSource(RELEASE_FILINGS)
    report = investigate(
        "SBUX",
        "How much did Starbucks' operating cash flow change from fiscal 2024 to fiscal 2025, and what two drivers and two offsets did management identify?",
        source,
        source.manifest.as_of,
        "offline",
    )

    assert report.status == "complete"
    [change] = report.metric_changes
    assert change.absolute_change == -1_348_100_000
    [explanation] = report.metric_explanations
    assert "increase of $451.2 million in inventories" in explanation.quote
    assert "accelerated amortization of assets" in explanation.quote
    assert "increase in accounts payable" in explanation.quote
    answer = report.results[1].result
    [passage] = [p for p in answer.passages if p.id == explanation.passage_id]
    assert explanation.quote in passage.text


@pytest.mark.parametrize("cover_matches_issuer", [True, False])
def test_oracle_incorporation_falls_back_to_the_matching_filing_cover(
    monkeypatch, cover_matches_issuer
):
    source = FixtureSecSource(RELEASE_FILINGS)
    original = source.get_raw
    cover = "orcl-20250531.htm"

    def get_raw(url):
        document = original(url)
        if not cover_matches_issuer and url.endswith(cover):
            return replace(
                document,
                content=document.content.replace(b"0001341439", b"0000000001"),
            )
        return document

    monkeypatch.setattr(source, "get_raw", get_raw)
    report = investigate(
        "ORCL",
        "How much did Oracle's operating cash flow change from fiscal 2024 to fiscal 2025?",
        source,
        source.manifest.as_of,
        "offline",
    )
    assert any(item.url.endswith(cover) for item in report.sources)
    if cover_matches_issuer:
        assert report.status == "complete"
        assert report.metric_changes[0].absolute_change == 2_148_000_000
    else:
        assert report.status == "failed" and report.issuer is None
        assert "Could not verify a U.S. incorporation" in report.notes[0]


def test_oracle_filing_search_reads_the_tagged_year_inside_markup():
    source = FixtureSecSource(RELEASE_FILINGS)
    report = investigate(
        "ORCL",
        "What drove Oracle's fiscal 2025 cloud services revenue growth, according to Management's Discussion and Analysis?",
        source,
        source.manifest.as_of,
        "offline",
    )
    assert report.status == "complete"
    assert report.metric_changes == []
    [step] = report.results
    assert step.tool == "ask" and step.result.filing.period_end == date(2025, 5, 31)
    assert any(
        "renewed their related cloud contracts" in p.text for p in step.result.passages
    )


def test_investigation_status_uses_requested_figures_and_explanation():
    case = FIRST_RUN_CASES["fedex-operating-income-drivers"]
    source = FixtureSecSource(FIRST_RUN_FILINGS)
    report = investigate(
        case["company"], case["question"], source, source.manifest.as_of, "offline"
    )

    assert report.results[0].result.status == "partial"
    assert report.status == "complete"
    [change] = report.metric_changes
    assert change.absolute_change == -342_000_000
    [explanation] = report.metric_explanations
    assert "lower shipments and fuel surcharges at FedEx Freight" in explanation.quote


@pytest.mark.parametrize(
    ("fixture_dir", "ticker", "question", "periods", "change"),
    [
        (
            UNSEEN_FILINGS,
            "UPS",
            "How did operating cash flow change from 2022 to 2023?",
            (date(2022, 12, 31), date(2023, 12, 31)),
            -3_866_000_000,
        ),
        (
            FULL_FILINGS,
            "HD",
            "How did net earnings change from fiscal 2022 to fiscal 2023?",
            (date(2023, 1, 29), date(2024, 1, 28)),
            -1_962_000_000,
        ),
        (
            FULL_FILINGS,
            "NVDA",
            "How much did revenue increase from fiscal 2023 to fiscal 2024?",
            (date(2023, 1, 29), date(2024, 1, 28)),
            33_948_000_000,
        ),
    ],
)
def test_financial_change_uses_the_requested_fiscal_periods(
    fixture_dir, ticker, question, periods, change
):
    source = FixtureSecSource(fixture_dir)
    report = investigate(ticker, question, source, source.manifest.as_of, "offline")

    [metric] = report.metric_changes
    assert (metric.earlier_end, metric.later_end) == periods
    assert metric.absolute_change == change
    financial = report.results[0].result
    for period, ids in zip(
        periods, (metric.earlier_evidence_ids, metric.later_evidence_ids), strict=True
    ):
        assert ids and {financial.evidence[key].period_end for key in ids} == {period}


def test_financial_investigation_leaves_unavailable_periods_unanswered():
    source = FixtureSecSource(UNSEEN_FILINGS)
    report = investigate(
        "UPS",
        "How did operating cash flow change from 2013 to 2014, and why?",
        source,
        source.manifest.as_of,
        "offline",
    )

    assert report.status == "partial"
    assert report.metric_changes == []
    financial = report.results[0].result
    assert financial.fiscal_years == []
    assert "2013, 2014" in financial.notes[0]
    assert all(not step.result.passages for step in report.results[1:])


def test_historical_change_searches_for_management_explanation_in_that_year():
    source = FixtureSecSource(UNSEEN_FILINGS)
    report = investigate(
        "UPS",
        "How did operating cash flow change in 2023, and what did management say drove the change?",
        source,
        source.manifest.as_of,
        "offline",
    )

    assert report.status == "complete"
    [metric] = report.metric_changes
    assert metric.later_end == date(2023, 12, 31)
    assert report.results[1].result.filing.period_end == metric.later_end
    assert len(report.metric_explanations) == 1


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
                progress.tools_finished,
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
        "Cash provided by operating activities was $8 billion for fiscal 2025, compared to $10 billion for fiscal 2024. The change was due to lower receipts.",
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


def _model_response(steps=None, **output):
    if steps is not None:
        output["steps"] = steps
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
                    "content": [{"type": "text", "text": json.dumps(output)}],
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


@pytest.mark.parametrize(
    "case_id",
    [
        "adobe-digital-media-growth",
        "cisco-observability-drivers",
        "fedex-postal-contract",
    ],
)
def test_gemini_keeps_filing_search_for_dated_business_commentary(case_id):
    pytest.importorskip("google.genai")
    case = FIRST_RUN_CASES[case_id]

    def reply(request):
        return _model_response([{"tool": "ask", "focus": case["question"]}])

    source = FixtureSecSource(FIRST_RUN_FILINGS)
    report = investigate(
        case["company"],
        case["question"],
        source,
        source.manifest.as_of,
        "offline",
        model=DEFAULT_MODEL,
        api_key="test-key",
        transport=httpx.MockTransport(reply),
        allow_gemini_with_fixtures=True,
    )

    assert report.planner == "gemini" and report.planning_trace.outcome == "gemini"
    assert report.metric_changes == []
    [step] = report.results
    assert step.tool == "ask"
    [expected] = case["passages"]
    assert step.result.filing.accession == expected["accession"]
    assert any(expected["contains"] in p.text for p in step.result.passages)


@pytest.mark.parametrize(
    "case_id", ["adobe-firefly-capabilities", "cisco-security-splunk-comparison"]
)
def test_comparison_synthesis_receives_required_passages_from_both_filings(case_id):
    pytest.importorskip("google.genai")
    case = FIRST_RUN_CASES[case_id]
    sent = []

    def reply(request):
        body = json.loads(request.content)
        prompt = json.loads(body["input"])
        if "excerpts" not in prompt:
            return _model_response([{"tool": "compare", "focus": case["question"]}])
        sent.extend(excerpt["id"] for excerpt in prompt["excerpts"])
        claims = []
        for expected in case["passages"]:
            quote = expected["contains"]
            support = next(
                excerpt for excerpt in prompt["excerpts"] if quote in excerpt["text"]
            )
            claims.append({"text": quote, "quote": quote, "evidence_id": support["id"]})
        if case_id == "adobe-firefly-capabilities":
            assert (
                "state named features or concrete actions" in body["system_instruction"]
            )
            assert {claim["evidence_id"] for claim in claims} <= set(sent[:4])
        return _model_response(claims=claims, unanswered=[])

    source = FixtureSecSource(FIRST_RUN_FILINGS)
    report = investigate(
        case["company"],
        case["question"],
        source,
        source.manifest.as_of,
        "offline",
        model=DEFAULT_MODEL,
        api_key="test-key",
        transport=httpx.MockTransport(reply),
        allow_gemini_with_fixtures=True,
        synthesize=True,
    )

    assert report.synthesis.outcome == "written"
    assert report.synthesis.evidence_ids == sent
    assert len(sent) == 8


@pytest.mark.parametrize("tool", ["ask", "research"])
def test_scoped_revenue_preserves_filing_search_without_company_totals(tool):
    pytest.importorskip("google.genai")
    question = (
        "What drove Visa's international transaction revenue growth in fiscal 2025, "
        "and what partially offset that growth?"
    )

    def reply(request):
        return _model_response([{"tool": tool, "focus": question}])

    source = FixtureSecSource(RELEASE_FILINGS)
    report = investigate(
        "V",
        question,
        source,
        source.manifest.as_of,
        "offline",
        model=DEFAULT_MODEL,
        api_key="test-key",
        transport=httpx.MockTransport(reply),
        allow_gemini_with_fixtures=True,
    )

    assert report.status == "complete"
    assert report.metric_changes == []
    assert report.planner == ("gemini" if tool == "ask" else "rules")
    [step] = report.results
    assert step.tool == "ask"
    assert step.result.filing.period_end == date(2025, 9, 30)
    assert any(
        "partially offset by business mix" in p.text for p in step.result.passages
    )


def test_summary_accepts_the_same_offset_from_a_second_passage_in_the_filing():
    pytest.importorskip("google.genai")
    question = (
        "How much did Visa's net revenue change from fiscal 2024 to fiscal 2025, "
        "and what drivers and offset did management identify?"
    )
    quote = (
        "Net revenue increased in fiscal 2025 over the prior year primarily due to the growth in "
        "processed transactions, nominal cross-border volume, and nominal payments volume, "
        "partially offset by higher client incentives."
    )

    def reply(request):
        prompt = json.loads(json.loads(request.content)["input"])
        if "excerpts" not in prompt:
            return _model_response(
                [
                    {"tool": "research", "focus": question},
                    {"tool": "ask", "focus": "What drove the change in net revenue?"},
                ]
            )
        support = next(
            excerpt for excerpt in prompt["excerpts"] if quote in excerpt["text"]
        )
        return _model_response(
            claims=[
                {
                    "text": "Net revenue growth came from processed transactions, cross-border volume, and payments volume, partly offset by higher client incentives.",
                    "evidence_id": support["id"],
                    "quote": quote,
                }
            ],
            unanswered=[],
        )

    source = FixtureSecSource(RELEASE_FILINGS)
    report = investigate(
        "V",
        question,
        source,
        source.manifest.as_of,
        "offline",
        model=DEFAULT_MODEL,
        api_key="test-key",
        transport=httpx.MockTransport(reply),
        allow_gemini_with_fixtures=True,
        synthesize=True,
    )

    assert report.status == "complete" and report.synthesis.outcome == "written"
    [explanation] = report.metric_explanations
    [claim] = report.synthesis.claims
    assert claim.evidence_id != explanation.passage_id


def test_gemini_filing_search_retries_an_empty_rewrite_before_synthesis():
    pytest.importorskip("google.genai")
    question = (
        "How much did net earnings attributable to Procter & Gamble change from fiscal "
        "2024 to fiscal 2025, and what operating improvement and offset did management "
        "mention when explaining the rise in overall net earnings?"
    )
    rewrite = (
        "What operating improvement and offset did management mention when explaining "
        "the rise in overall net earnings in fiscal 2025?"
    )
    quote = (
        "increase in operating income, partially offset by higher restructuring charges"
    )
    calls = []

    def reply(request):
        prompt = json.loads(json.loads(request.content)["input"])
        calls.append(prompt)
        if "excerpts" not in prompt:
            return _model_response(
                [
                    {"tool": "research", "focus": question},
                    {"tool": "ask", "focus": rewrite},
                ]
            )
        assert prompt["question"] == question.split(", and ", maxsplit=1)[1]
        assert (
            prompt["calculated_change_question"]
            == question.split(", and ", maxsplit=1)[0]
        )
        assert prompt["calculations_provided_separately"] is False
        assert {excerpt["period_end"] for excerpt in prompt["excerpts"]} == {
            "2025-06-30"
        }
        support = next(
            excerpt for excerpt in prompt["excerpts"] if quote in excerpt["text"]
        )
        return _model_response(
            claims=[
                {
                    "text": "Overall net earnings rose because operating income increased, partly offset by higher restructuring charges.",
                    "evidence_id": support["id"],
                    "quote": quote,
                }
            ],
            unanswered=[],
        )

    source = FixtureSecSource(INVESTOR_FILINGS)
    report = investigate(
        "PG",
        question,
        source,
        source.manifest.as_of,
        "offline",
        model=DEFAULT_MODEL,
        api_key="test-key",
        transport=httpx.MockTransport(reply),
        allow_gemini_with_fixtures=True,
        synthesize=True,
    )

    assert len(calls) == 2
    assert report.planner == "gemini" and report.status == "complete"
    [change] = report.metric_changes
    assert change.absolute_change == 1_095_000_000
    assert report.results[1].focus == rewrite
    assert "What did management report about net income?" in render_investigation(
        report
    )
    assert report.synthesis.outcome == "written"
    [claim] = report.synthesis.claims
    assert claim.period_end == date(2025, 6, 30) and claim.quote == quote


def test_comparison_keeps_both_requested_risk_sections_through_a_rewrite():
    pytest.importorskip("google.genai")
    question = (
        "Compare customer concentration in NVIDIA's fiscal 2024 and fiscal 2025 10-K Risk Factors. "
        "What shares of total revenue did it report for its large customers?"
    )
    earlier = "Sales to one customer, Customer A, represented 13% of total revenue for fiscal year 2024"
    later = "represented 12%, 11% and 11% of total revenue"
    calls = []

    def reply(request):
        body = json.loads(request.content)
        prompt = json.loads(body["input"])
        calls.append(prompt)
        if "excerpts" not in prompt:
            return _model_response(
                [
                    {
                        "tool": "compare",
                        "focus": "What was the customer concentration as a share of total revenue?",
                    }
                ]
            )
        excerpts = prompt["excerpts"]
        assert (
            body["generation_config"]["max_output_tokens"] == COMPARISON_OUTPUT_TOKENS
        )
        assert {item["section"] for item in excerpts} == {"risk_factors"}
        assert {item["period_end"] for item in excerpts} == {"2024-01-28", "2025-01-26"}
        assert any(later in item["text"] for item in excerpts)
        supported = next(item for item in excerpts if earlier in item["text"])
        return _model_response(
            claims=[
                {
                    "text": "One customer accounted for 13% of total revenue in fiscal year 2024.",
                    "evidence_id": supported["id"],
                    "quote": earlier,
                }
            ],
            unanswered=[],
        )

    source = FixtureSecSource(FULL_FILINGS)
    report = investigate(
        "NVDA",
        question,
        source,
        source.manifest.as_of,
        "offline",
        model=DEFAULT_MODEL,
        api_key="test-key",
        transport=httpx.MockTransport(reply),
        allow_gemini_with_fixtures=True,
        synthesize=True,
    )
    assert len(calls) == 2 and report.planner == "gemini"
    assert [step.tool for step in report.results] == ["compare"]
    assert report.status == "partial"
    assert report.synthesis.outcome == "written_with_gaps"
    assert report.synthesis.claims[0].period_end == date(2024, 1, 28)
    assert "every filing" in report.notes[-1]


def test_business_causes_comparison_displays_each_cited_period_without_a_financial_gap():
    pytest.importorskip("google.genai")
    question = (
        "Compare what Texas Instruments says causes surplus inventory "
        "in the Business sections of its fiscal 2023 and fiscal 2024 10-Ks."
    )
    quote = "surplus inventory caused by weakening demand and/or excess manufacturing capacity"

    def reply(request):
        prompt = json.loads(json.loads(request.content)["input"])
        if "excerpts" not in prompt:
            return _model_response([{"tool": "compare", "focus": question}])
        supporting = [item for item in prompt["excerpts"] if quote in item["text"]]
        assert {item["period_end"] for item in supporting} == {
            "2023-12-31",
            "2024-12-31",
        }
        return _model_response(
            claims=[
                {
                    "text": "Weakening demand or excess manufacturing capacity can cause surplus inventory.",
                    "evidence_id": item["id"],
                    "quote": quote,
                }
                for item in supporting
            ],
            unanswered=[],
        )

    source = FixtureSecSource(ROOT / "evals/fixtures/investor-filings")
    report = investigate(
        "TXN",
        question,
        source,
        source.manifest.as_of,
        "offline",
        model=DEFAULT_MODEL,
        api_key="test-key",
        transport=httpx.MockTransport(reply),
        allow_gemini_with_fixtures=True,
        synthesize=True,
    )
    assert report.status == "complete"
    assert report.synthesis.outcome == "written"
    assert {claim.period_end for claim in report.synthesis.claims} == {
        date(2023, 12, 31),
        date(2024, 12, 31),
    }
    assert not any("requested change" in note for note in report.notes)


def test_financing_summary_cannot_omit_a_disclosed_funding_source():
    pytest.importorskip("google.genai")
    question = (
        "What sources did Home Depot use to fund the acquisition of SRS Distribution?"
    )
    quote = "we raised commercial paper borrowings of over $15.0 billion to fund the transaction"

    def reply(request):
        prompt = json.loads(json.loads(request.content)["input"])
        if "excerpts" not in prompt:
            return _model_response([{"tool": "ask", "focus": question}])
        excerpts = prompt["excerpts"]
        assert any("together with cash on hand" in item["text"] for item in excerpts)
        supported = next(item for item in excerpts if quote in item["text"])
        return _model_response(
            claims=[
                {
                    "text": "Home Depot used commercial paper borrowings to fund the acquisition.",
                    "evidence_id": supported["id"],
                    "quote": quote,
                }
            ],
            unanswered=[],
        )

    source = FixtureSecSource(FULL_FILINGS)
    report = investigate(
        "HD",
        question,
        source,
        source.manifest.as_of,
        "offline",
        model=DEFAULT_MODEL,
        api_key="test-key",
        transport=httpx.MockTransport(reply),
        allow_gemini_with_fixtures=True,
        synthesize=True,
    )
    assert report.status == "partial" and report.planner == "gemini"
    assert report.synthesis.outcome == "written_with_gaps"
    assert "cash on hand" in report.notes[-1]
    assert report.synthesis.claims[0].quote == quote


def test_comparison_does_not_substitute_the_latest_filing_for_a_requested_fiscal_year():
    source = FixtureSecSource(FULL_FILINGS)
    report = investigate(
        "HD",
        "Compare store counts in the Business sections of Home Depot's fiscal 2022 and fiscal 2024 10-Ks.",
        source,
        source.manifest.as_of,
        "offline",
    )
    [step] = report.results
    assert step.tool == "compare"
    assert report.status == "partial"
    assert [review.filing.period_end for review in step.result.filings] == [
        date(2025, 2, 2)
    ]
    assert "2022" in step.result.notes[0]


def test_live_planner_uses_one_request_and_preserves_a_valid_plan():
    pytest.importorskip("google.genai")
    requests = []

    def handler(request):
        payload = json.loads(request.content)
        if "excerpts" in json.loads(payload["input"]):
            # Live investigations always summarize; this test checks planning.
            return _model_response(claims=[], unanswered=["Not checked here."])
        requests.append(request)
        assert request.url.path == "/v1/interactions"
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
def test_bad_or_incomplete_gemini_plan_interrupts_a_live_investigation(tools, message):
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

    # Python still validates the plan, but no local plan replaces it.
    assert len(requests) == 1
    assert report.status == "failed" and report.results == []
    assert report.interruption.stage == "planning"
    assert message in report.interruption.reason
    assert report.planning_trace.outcome == "interrupted"
    assert "No local plan was substituted" in report.notes[0]


@pytest.mark.parametrize(
    ("tools", "message"),
    [
        (["research", "open_shell"], "invalid research plan"),
        (["research"], "missed the financial figures or filing commentary"),
    ],
)
def test_offline_experiments_keep_the_recorded_local_plan_fallback(tools, message):
    # Planner evaluations replay Gemini on fixtures and rely on this fallback.
    pytest.importorskip("google.genai")

    def handler(request):
        return _model_response(
            [{"tool": tool, "focus": "Read the annual report."} for tool in tools]
        )

    report = investigate(
        MIXED["company"],
        MIXED["question"],
        FixtureSecSource(FIXTURES),
        AS_OF,
        "offline",
        model=DEFAULT_MODEL,
        api_key="test-key",
        transport=httpx.MockTransport(handler),
        allow_gemini_with_fixtures=True,
    )
    assert report.planner == "rules"
    assert report.interruption is None
    assert [step.tool for step in report.results] == ["research", "ask"]
    assert message in report.notes[0]


@pytest.mark.parametrize("allow_gemini", [False, True])
def test_filing_search_can_feed_gemini_after_the_local_plan_is_used(allow_gemini):
    pytest.importorskip("google.genai")
    case = REVIEW_HOLDOUT_CASES["visa-gaap-expense-drivers"]
    question = case["question"]
    requests = []

    def handler(request):
        prompt = json.loads(json.loads(request.content)["input"])
        requests.append(prompt)
        if "excerpts" not in prompt:
            return _model_response(
                [
                    {"tool": "research", "focus": question},
                    {"tool": "ask", "focus": question},
                ]
            )
        claims = []
        for expected in case["passages"]:
            quote = expected["contains"]
            excerpt = next(item for item in prompt["excerpts"] if quote in item["text"])
            claims.append({"text": quote, "quote": quote, "evidence_id": excerpt["id"]})
        return _model_response(claims=claims, unanswered=[])

    source = FixtureSecSource(RELEASE_FILINGS)
    report = investigate(
        case["company"],
        question,
        source,
        source.manifest.as_of,
        "offline",
        model=DEFAULT_MODEL,
        api_key="fixture",
        transport=httpx.MockTransport(handler),
        allow_gemini_with_fixtures=allow_gemini,
        synthesize=True,
    )
    assert report.planner == "rules"
    assert [step.tool for step in report.results] == ["compare"]
    if allow_gemini:
        assert report.planning_trace.outcome == "fallback"
        assert "did not preserve the requested filing comparison" in (
            report.planning_trace.fallback_reason
        )
        assert len(requests) == 2
        assert report.synthesis.outcome == "written"
        assert report.synthesis.claims
    else:
        assert not requests
        assert report.synthesis is None


@pytest.mark.parametrize(
    ("case_id", "tool"),
    [
        ("starbucks-consolidated-margin-drivers", "compare"),
        ("starbucks-license-store-economics", "ask"),
        ("oracle-cloud-warehouse-price", "ask"),
        ("starbucks-new-york-latte-price", "ask"),
    ],
)
def test_review_holdout_routes_disclosures_and_price_gaps(case_id, tool):
    case = REVIEW_HOLDOUT_CASES[case_id]
    source = FixtureSecSource(RELEASE_FILINGS)
    report = investigate(
        case["company"], case["question"], source, source.manifest.as_of, "offline"
    )
    [step] = report.results
    assert step.tool == tool
    if case["kind"] == "missing":
        assert report.status == "partial"
        assert not step.result.passages
        assert any(
            "did not establish the requested price" in note
            for note in step.result.notes
        )
