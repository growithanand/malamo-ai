"""Four adaptive demonstrations, checked through their exported traces.

Scripted tests of orchestration and validation: they show what the runner
does with what a policy observed, not how well a real model investigates.
"""

import pytest
from agent_demos import run_demo

from malamo.agent_store import RunStore

pytest.importorskip("google.genai")

KO_2024 = "0000021344-25-000011"
KO_CHANGE = "calc:change:operating_cash_flow:2023-12-31:2024-12-31"
KO_DRIVER = f"doc:{KO_2024}:P515"


@pytest.fixture
def store(tmp_path):
    return RunStore(tmp_path / "runs.sqlite")


def part(trace, requirement_id):
    return next(p for p in trace.parts if p.requirement_id == requirement_id)


def test_demo_1_evidence_recovery_adds_a_finding_the_control_lacks(store):
    _, _, _, trace = run_demo("evidence-recovery", store)
    _, _, _, control = run_demo("evidence-recovery-control", store)

    # Both runs see the same figures first; the explanation is unsupported.
    for run in (trace, control):
        first = run.actions[0]
        assert (
            first.tool == "annual_financials" and KO_CHANGE in first.output_evidence_ids
        )
        assert part(run, "R1").status == "answered"
    assert [r for r in control.evidence if r.id == KO_CHANGE][0].value == -4_794_000_000

    # The follow-up commits a passage the figures did not provide ...
    follow_up = trace.actions[1]
    assert follow_up.tool == "filing_search"
    assert KO_CHANGE in follow_up.input_evidence_ids
    assert KO_DRIVER in follow_up.output_evidence_ids
    assert KO_DRIVER not in {r.id for r in control.evidence}
    # ... and the report uses it for a quoted management explanation.
    explanation = next(f for f in trace.findings if f.kind == "management_explanation")
    assert explanation.evidence_ids == [KO_DRIVER]
    assert "IRS Tax Litigation Deposit" in explanation.quote
    assert part(trace, "R2").status == "answered"
    assert trace.status == "complete"

    assert len(control.actions) == 1
    assert part(control, "R2").status == "unknown"
    assert control.status == "partial"
    assert not any(f.kind == "management_explanation" for f in control.findings)


def test_demo_2_an_observation_changes_the_next_query(store):
    _, _, _, normal = run_demo("evidence-recovery", store)
    _, _, source, degraded = run_demo("changed-direction-figures-unavailable", store)

    seen_normal, seen_degraded = normal.decisions[1], degraded.decisions[1]
    assert KO_CHANGE in seen_normal.visible_evidence_ids
    assert seen_degraded.visible_evidence_ids == []
    assert normal.actions[0].outcome == "ok"
    assert degraded.actions[0].outcome == "error"
    assert degraded.actions[0].error_category == "sec_unavailable"

    query_normal = normal.actions[1].arguments["query"]
    query_degraded = degraded.actions[1].arguments["query"]
    # The observed decline sets the query's direction word; the missing
    # figures send the agent to management's own statement of them.
    assert query_normal.endswith("decreased")
    assert query_degraded.endswith("for the years ended")
    assert query_normal != query_degraded

    # Different observations lead to different, honest conclusions.
    assert normal.status == "complete"
    assert degraded.status == "partial"
    assert part(degraded, "R1").status == "unknown"
    assert part(degraded, "R2").status == "answered"
    assert any("companyfacts" in url for url in source.reads)


def test_demo_3_a_routine_lookup_stops_after_one_tool(store):
    report, policy, _, trace = run_demo("early-stop", store)
    assert trace.usage.tool_invocations == 1
    assert trace.usage.generation_attempts == len(policy.turns) <= 2
    assert trace.status == "complete" and trace.collection_stop == "model_finished"
    [finding] = trace.findings
    for name in (
        "Beauty",
        "Grooming",
        "Health Care",
        "Fabric & Home Care",
        "Baby, Feminine & Family Care",
    ):
        assert name in finding.text and name in finding.quote
    assert finding.evidence_ids == ["doc:0000080424-25-000076:P132"]


def test_demo_4_missing_evidence_ends_unresolved_without_extra_calls(store):
    _, policy, _, trace = run_demo("honest-unresolved", store)
    assert [a.tool for a in trace.actions] == ["annual_financials", "filing_search"]
    assert trace.actions[1].outcome == "empty"
    assert len(policy.turns) == trace.usage.generation_attempts == 3
    assert trace.stop_reason == "answered" and trace.execution_status == "finished"
    assert trace.status == "partial"
    [finding] = trace.findings
    assert finding.evidence_ids == [
        "calc:change:capital_expenditure:2024-06-30:2025-06-30"
    ]
    assert part(trace, "R1").status == "answered"
    assert part(trace, "R2").status == "unknown"
    assert trace.unknowns
