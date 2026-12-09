"""Adaptive research run: acceptance gates 1, 2, 3 and 5 with mocked Gemini.

The policies in agent_mocks are scripted. These tests check how the runner
feeds observations back, validates replies and enforces limits; they do not
measure how well a real model investigates.
"""

import json
from datetime import date
from decimal import Decimal

import httpx
import pytest
from agent_mocks import (
    INVESTOR_FILINGS,
    MSFT_QUESTION,
    PG_QUESTION,
    SEC_FIXTURES,
    CountingSource,
    Policy,
    change_id,
    evidence,
    msft_final,
    msft_policy,
    pg_policy,
    reply,
)

from malamo.agent import AgentConfig, current_report, start_run
from malamo.agent_store import RunStore

pytest.importorskip("google.genai")

AS_OF = date(2025, 11, 1)
MSFT_2025 = "0000950170-25-100235"
MSFT_2024 = "0000950170-24-087843"


@pytest.fixture
def store(tmp_path):
    return RunStore(tmp_path / "runs.sqlite")


def run(
    store,
    decide,
    *,
    company="MSFT",
    question=MSFT_QUESTION,
    source=None,
    fixtures=SEC_FIXTURES,
    as_of=AS_OF,
    **kwargs,
):
    policy = decide if isinstance(decide, Policy) else Policy(decide)
    source = source or CountingSource(fixtures)
    kwargs.setdefault("api_key", "test-key")
    report = start_run(
        store,
        company,
        question,
        source,
        as_of,
        "live",
        transport=policy.transport(),
        **kwargs,
    )
    return report, policy, source


def financials(years=(2024, 2025), **extra):
    return {
        "action": "annual_financials",
        "purpose": "Get the annual figures.",
        "fiscal_years": list(years),
        **extra,
    }


# Gate 1: observations reach the next request and change the next action.


def test_first_result_reaches_gemini_and_changes_the_next_action(store):
    report, policy, _ = run(store, msft_policy)
    second = policy.turns[1]
    values = {e["id"]: e["value"] for e in second["evidence"]}
    assert values[change_id("capital_expenditure")] == "20074000000"
    assert values[change_id("operating_cash_flow")] == "17614000000"
    assert second["recent_outcomes"][-1]["action"] == "annual_financials"
    assert second["recent_outcomes"][-1]["outcome"] == "ok"
    # Capex outgrew operating cash flow, so the agent pursued the lead.
    assert report.agent.actions[1].tool == "filing_search"

    # Same objective, different intermediate outcome: the financial facts are
    # unavailable, so the next action is a justified early stop.
    failed, policy_b, _ = run(
        store, msft_policy, source=CountingSource(SEC_FIXTURES, fail={"companyfacts"})
    )
    outcome = policy_b.turns[1]["recent_outcomes"][-1]
    assert outcome["outcome"] == "error" and policy_b.turns[1]["evidence"] == []
    assert policy_b.turns[1]["open_gaps"]
    assert len(policy_b.turns) == 2 and len(failed.agent.actions) == 1
    assert failed.agent.stop_reason == "abstained"
    assert failed.execution_status == "finished" and failed.status != "complete"


def test_a_follow_up_search_without_a_gap_opens_one_from_its_purpose(store):
    def decide(payload, turn):
        if turn == 1:
            return {
                "action": "filing_search",
                "purpose": "Search.",
                "query": "capital expenditures",
            }
        if turn == 2:
            return {
                "action": "filing_search",
                "purpose": "Search again.",
                "query": "cash from operations",
            }
        return {"action": "abstain", "purpose": "Stop.", "unknowns": ["capex drivers"]}

    report, policy, _ = run(store, decide)
    first, second = report.agent.actions
    assert second.arguments["query"] == "cash from operations"
    received = [
        e for e in store.events(report.agent.run_id) if e.type == "decision_received"
    ]
    assert received[1].data["gap_id"]  # opened from "Search again."


# Gate 2: simple, mixed and missing-evidence cases.


def test_simple_case_completes_with_one_tool_and_two_attempts(store):
    report, policy, _ = run(
        store, pg_policy, company="PG", question=PG_QUESTION, fixtures=INVESTOR_FILINGS
    )
    assert report.status == "complete" and report.execution_status == "finished"
    assert report.agent.usage.tool_invocations == 1
    assert report.agent.usage.generation_attempts == len(policy.turns) == 2
    assert report.agent.collection_stop == "model_finished"
    [finding] = report.agent.findings
    assert finding.kind == "management_explanation" and finding.quote


def test_microsoft_mixed_case_reproduces_deltas_with_provenance(store):
    report, policy, source = run(store, msft_policy)
    records = {r.id: r for r in report.agent.evidence}
    assert records[change_id("net_income")].value == 13_696_000_000
    assert records[change_id("operating_cash_flow")].value == 17_614_000_000
    assert records[change_id("capital_expenditure")].value == 20_074_000_000
    assert records[change_id("free_cash_flow")].value == -2_460_000_000
    fcf = records["calc:free_cash_flow:2025-06-30"]
    assert fcf.formula == "operating cash flow - cash capital expenditure"
    assert fcf.inputs == [
        f"fact:{MSFT_2025}:operating_cash_flow:2025-06-30",
        f"fact:{MSFT_2025}:capital_expenditure:2025-06-30",
    ]
    fact = records[f"fact:{MSFT_2025}:capital_expenditure:2025-06-30"]
    facts_url = "https://data.sec.gov/api/xbrl/companyfacts/CIK0000789019.json"
    assert fact.source_url == facts_url
    assert fact.source_sha256 == source.manifest.documents[facts_url].sha256
    assert (fact.issuer_cik, fact.unit, fact.accession) == (789019, "USD", MSFT_2025)
    assert "PaymentsToAcquirePropertyPlantAndEquipment" in fact.location
    passage = records[f"doc:{MSFT_2025}:P3"]
    assert passage.source_sha256 and passage.period_end == date(2025, 6, 30)
    # The capex search found nothing; the follow-up cited the gap it opened.
    first, second = report.agent.actions[1:]
    assert first.outcome == "empty" and first.gaps
    assert policy.turns[2]["open_gaps"]
    assert second.new_evidence_ids == [f"doc:{MSFT_2025}:P3"]
    kinds = {f.kind for f in report.agent.findings}
    assert kinds == {"calculation", "interpretation", "management_explanation"}
    interpretation = next(
        f for f in report.agent.findings if f.kind == "interpretation"
    )
    assert len(interpretation.evidence_ids) == 3
    assert report.agent.rejected_findings == []
    assert report.status == "complete"
    assert report.agent.limitations
    assert report.agent.usage.generation_attempts == 4
    assert report.agent.collection_stop == "attempt_reserve"


def test_passage_ids_stay_distinct_across_filings(store):
    def decide(payload, turn):
        if turn <= 2:
            year = 2025 if turn == 1 else 2024
            out = {
                "action": "filing_search",
                "purpose": f"FY{year} commentary.",
                "query": "cash from operations increased",
                "fiscal_year": year,
            }
            if turn == 2:
                out["gap_id"] = "G1"
                return out
            out["unresolved_parts"] = ["prior year commentary"]
            return out
        return {"action": "abstain", "purpose": "Stop.", "unknowns": ["drivers"]}

    report, _, _ = run(store, decide)
    ids = {r.id for r in report.agent.evidence}
    assert {f"doc:{MSFT_2025}:P3", f"doc:{MSFT_2024}:P3"} <= ids


def test_missing_evidence_finishes_as_a_qualified_partial(store):
    def decide(payload, turn):
        if turn == 1:
            return financials(metrics=["capital_expenditure"])
        if turn == 2:
            return {
                "action": "filing_search",
                "purpose": "Look for management's reason for higher capex.",
                "query": "capital expenditures increase datacenter",
                "sections": ["management_discussion"],
            }
        return {
            "action": "finish",
            "purpose": "Figures found; the explanation is not in the filing text.",
            "findings": [
                {
                    "kind": "calculation",
                    "part": "capex change",
                    "text": "Cash capital expenditure rose by $20.1 billion.",
                    "evidence_ids": [change_id("capital_expenditure")],
                }
            ],
            "parts": [
                {"part": "capex change", "status": "answered"},
                {"part": "management's reason", "status": "unknown"},
            ],
            "unknowns": ["Management's explanation of the capex increase"],
        }

    report, _, _ = run(
        store, decide, question="Why did Microsoft's capex rise in fiscal 2025?"
    )
    assert report.status == "partial" and report.execution_status == "finished"
    assert report.agent.stop_reason == "answered"
    question = [p for p in report.agent.parts if p.origin == "question"]
    model = [p for p in report.agent.parts if p.origin == "model"]
    # The capex change and management's reason come from the question itself.
    assert [(p.requirement_id, p.status) for p in question] == [
        ("R1", "answered"),
        ("R2", "unknown"),
    ]
    assert [p.status for p in model] == ["answered", "unknown"]


# Gate 3: scope, arguments, evidence IDs, duplicates and no-progress.


def test_invalid_issuer_never_reaches_gemini(store):
    report, policy, _ = run(store, msft_policy, company="NOT A REAL ISSUER ZZZ")
    assert policy.turns == []
    assert report.agent.stop_reason == "invalid_scope"
    assert report.status == "failed" and report.execution_status == "interrupted"


@pytest.mark.parametrize(
    ("arguments", "category"),
    [
        ({"fiscal_years": [2026, 2027]}, "out_of_scope"),
        ({"fiscal_years": [2023, 2025]}, "invalid_arguments"),
        # Metric names are an enum in the schema, so an unknown one makes the
        # whole reply malformed; it is still rejected before any SEC work.
        ({"metrics": ["ebitda"]}, "invalid next-action format"),
    ],
)
def test_invalid_financial_arguments_are_rejected_before_sec_work(
    store, arguments, category
):
    def decide(payload, turn):
        if turn == 1:
            return {"action": "annual_financials", "purpose": "Figures.", **arguments}
        return {"action": "abstain", "purpose": "Stop.", "unknowns": ["figures"]}

    report, policy, source = run(store, decide)
    assert not any("companyfacts" in url for url in source.reads)
    assert category in policy.turns[1]["recent_outcomes"][-1]["detail"]
    assert report.agent.actions == []


def test_filing_cutoff_limits_fiscal_years_and_accessions(store):
    def decide(payload, turn):
        if turn == 1:
            return financials()
        if turn == 2:
            return {
                "action": "filing_search",
                "purpose": "Latest 10-K.",
                "query": "cash from operations",
                "accession": MSFT_2025,
            }
        return {"action": "abstain", "purpose": "Stop.", "unknowns": ["FY2025"]}

    report, policy, source = run(store, decide, as_of=date(2025, 6, 1))
    scope = policy.turns[0]["scope"]
    assert 2025 not in scope["fiscal_years"]
    assert MSFT_2025 not in {f["accession"] for f in scope["eligible_10k_filings"]}
    assert "out_of_scope" in policy.turns[1]["recent_outcomes"][-1]["detail"]
    assert "out_of_scope" in policy.turns[2]["recent_outcomes"][-1]["detail"]
    assert not any("companyfacts" in u or "msft-2025" in u for u in source.reads)
    assert report.agent.actions == []


def test_invalid_evidence_ids_quotes_and_figures_never_produce_a_complete_answer(store):
    def decide(payload, turn):
        if turn == 1:
            return financials()
        if turn == 2:
            return {
                "action": "filing_search",
                "purpose": "Commentary.",
                "query": "cash from operations increased",
            }
        passage = evidence(payload, "filing_passage")[0]["id"]
        return {
            "action": "finish",
            "purpose": "Answer.",
            "findings": [
                {
                    "kind": "reported_fact",
                    "part": "a",
                    "text": "Invented figure.",
                    "evidence_ids": ["fact:0000000000-00-000000:net_income:2025-06-30"],
                },
                {
                    "kind": "calculation",
                    "part": "b",
                    "text": "Free cash flow fell by $9.9 billion.",
                    "evidence_ids": [change_id("free_cash_flow")],
                },
                {
                    "kind": "management_explanation",
                    "part": "c",
                    "text": "Management cited cloud demand.",
                    "evidence_ids": [passage],
                    "quote": "Cloud demand drove operating cash flow",
                },
                {
                    "kind": "calculation",
                    "part": "d",
                    "text": "Net income rose by $13.7 billion in fiscal 2023.",
                    "evidence_ids": [change_id("net_income")],
                },
            ],
            "parts": [{"part": p, "status": "answered"} for p in "abcd"],
        }

    report, _, _ = run(store, decide)
    assert report.agent.findings == []
    assert len(report.agent.rejected_findings) >= 4
    assert report.agent.stop_reason == "invalid_final"
    assert report.status == "partial" and report.execution_status == "interrupted"


def test_equivalent_duplicate_reuses_the_recorded_result(store):
    def decide(payload, turn):
        if turn == 1:
            return financials(unresolved_parts=["cash generation"])
        if turn == 2:
            return financials(gap_id="G1", metrics=["net_income"])
        return msft_final(payload)

    report, policy, source = run(store, decide)
    assert sum("companyfacts" in url for url in source.reads) == 1
    assert len(report.agent.actions) == 1
    assert (
        "recorded result is reused" in policy.turns[2]["recent_outcomes"][-1]["detail"]
    )


def test_two_no_progress_steps_stop_collection_with_a_reason(store):
    def decide(payload, turn):
        if payload["budget"]["finalize_only"]:
            return {"action": "abstain", "purpose": "Stop.", "unknowns": ["everything"]}
        return {"action": "open_shell", "purpose": "Not a tool."}

    report, policy, _ = run(store, decide)
    assert report.agent.collection_stop == "no_progress"
    assert policy.turns[-1]["budget"]["finalize_only"]
    assert len(policy.turns) == 3
    assert report.agent.stop_reason == "abstained"


def test_tool_budget_stops_collection(store):
    def decide(payload, turn):
        if payload["budget"]["finalize_only"]:
            return msft_final(payload)
        return financials()

    report, policy, _ = run(store, decide, config=AgentConfig(max_tool_invocations=1))
    assert report.agent.usage.tool_invocations == 1
    assert report.agent.collection_stop == "tool_budget"
    assert policy.turns[-1]["budget"]["tool_invocations_left"] == 0


# Gate 5: fault injection keeps limits and never reports unsupported success.


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def bad(kind):
    def decide(payload, turn):
        if kind == "malformed":
            return reply("not json at all")
        if kind == "timeout":
            return httpx.ReadTimeout("slow")
        if kind == "unavailable":
            return httpx.Response(503, json={"error": {"code": 503}})
        if kind == "schema":
            return {"action": "finish", "purpose": "No findings."}
        raise AssertionError(kind)

    return decide


@pytest.mark.parametrize("kind", ["malformed", "timeout", "unavailable", "schema"])
def test_faults_respect_caps_and_never_report_success(store, kind):
    config = AgentConfig()
    seen = []

    def watch(event):
        if event.type == "run_finished":
            return
        report = current_report(store, run_id)
        seen.append((report.status, report.execution_status))

    run_id = "f" * 64
    report, policy, _ = run(
        store,
        bad(kind),
        config=config,
        run_id=run_id,
        on_event=watch,
        sleep=lambda s: None,
    )
    usage = report.agent.usage
    assert usage.generation_attempts <= config.max_generation_attempts
    assert len(policy.requests) == usage.generation_attempts
    assert usage.tool_invocations == 0
    assert report.status != "complete" and report.agent.findings == []
    assert report.planner == "agent" and report.results == []
    assert all(status != "complete" for status, _ in seen)
    assert all(execution == "running" for _, execution in seen)
    for request in policy.requests:
        assert len(json.loads(request.content)["input"]) <= config.max_context_chars


def test_missing_credentials_stop_before_sec_or_gemini(store):
    report, policy, source = run(store, msft_policy, api_key="")
    assert policy.turns == [] and source.reads == []
    assert report.agent.stop_reason == "configuration"
    assert (
        report.interruption.stage == "configuration" and report.interruption.retryable
    )


def test_failure_after_collection_preserves_evidence(store):
    def decide(payload, turn):
        if turn == 1:
            return financials()
        return httpx.Response(503, json={"error": {"code": 503}})

    report, policy, _ = run(store, decide, sleep=lambda s: None)
    assert report.agent.evidence and report.status == "partial"
    assert report.execution_status == "interrupted"
    assert report.agent.stop_reason == "model_error"
    assert report.agent.findings == []
    assert report.agent.usage.generation_attempts <= 4


def test_deadline_discards_a_late_reply_and_clamps_timeouts(store):
    clock = FakeClock()
    timeouts = []

    def decide(payload, turn):
        timeouts.append(
            json.loads(policy.requests[-1].content).get("input") is not None
        )
        clock.now += 30 if turn == 1 else 40
        return financials() if turn == 1 else msft_final(payload)

    policy = Policy(decide)

    def request(*args, **kwargs):
        timeouts.append(kwargs["timeout_seconds"])
        from malamo.gemini import request_json

        return request_json(*args, **kwargs)

    report, _, _ = run(store, policy, clock=clock, request=request)
    seconds = [t for t in timeouts if not isinstance(t, bool)]
    assert seconds[0] == 12
    assert all(t <= 60 - 30 for t in seconds[1:])
    assert report.agent.stop_reason == "deadline"
    assert report.agent.findings == [] and report.status == "partial"
    assert report.agent.usage.time_used_ms >= 60_000


def test_context_is_capped_before_dispatch(store):
    config = AgentConfig(max_context_chars=2_000)

    def decide(payload, turn):
        return financials() if turn == 1 else msft_final(payload)

    report, policy, _ = run(store, decide, config=config)
    assert all(
        len(json.loads(r.content)["input"]) <= config.max_context_chars
        for r in policy.requests
    )
    assert report.agent.stop_reason == "context_limit"
    assert report.agent.evidence and report.status == "partial"


def test_compacted_context_keeps_ids_and_can_recall_an_excerpt(store):
    first = []

    def decide(payload, turn):
        if turn == 1:
            return {
                "action": "filing_search",
                "purpose": "Definition.",
                "query": "free cash flow definition",
                "unresolved_parts": ["capital spending detail"],
            }
        if turn == 2:
            first.extend(e["id"] for e in payload["evidence"])
            return {
                "action": "filing_search",
                "purpose": "Capital plan.",
                "query": "capital investments locomotives",
                "gap_id": "G1",
            }
        if turn == 3:
            return {
                "action": "recall_evidence",
                "purpose": "Re-read the definition.",
                "evidence_ids": first[:1],
            }
        return {"action": "abstain", "purpose": "Stop.", "unknowns": ["drivers"]}

    config = AgentConfig(max_context_chars=5_000, max_generation_attempts=5)
    _, policy, _ = run(
        store,
        decide,
        company="UNP",
        config=config,
        question="How does Union Pacific define free cash flow?",
        fixtures=SEC_FIXTURES.parents[2] / "evals" / "fixtures" / "full-filings",
    )
    assert first
    compacted = {e["id"]: e for e in policy.turns[2]["evidence"]}
    assert set(first) <= compacted.keys()
    assert all(compacted[i].get("truncated") for i in first)
    recalled = {e["id"]: e for e in policy.turns[3]["evidence"]}
    assert "truncated" not in recalled[first[0]]
    assert all(
        len(json.loads(r.content)["input"]) <= config.max_context_chars
        for r in policy.requests
    )


def test_tool_output_cannot_change_scope_or_limits(store):
    report, policy, _ = run(store, msft_policy)
    for turn in policy.turns:
        assert turn["scope"]["issuer"]["cik"] == 789019
        assert turn["scope"]["filing_cutoff"] == "2025-11-01"
    assert report.agent.usage.generation_attempt_limit == 4
    assert report.agent.usage.tool_invocation_limit == 5
    assert report.agent.usage.time_limit_ms == 60_000


def test_usage_tracks_estimated_and_reported_tokens(store):
    report, policy, _ = run(store, msft_policy)
    usage = report.agent.usage
    assert usage.estimated_input_tokens > 0
    assert usage.input_tokens == 400 * len(policy.turns)
    assert usage.thinking_tokens == 20 * len(policy.turns)
    assert usage.estimated_cost_usd == Decimal("0.0048")
    assert not usage.usage_unknown
