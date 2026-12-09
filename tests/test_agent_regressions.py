"""Regressions for the eight Milestone 1 review findings.

Each test reproduces a defect seen on the first Milestone 1 tree through the
normal runner, resume or export path, and stays as an ordinary test after the
fix. Gemini replies are scripted; they test orchestration and validation,
not model quality.
"""

import json
import subprocess
import sys
from contextlib import nullcontext
from datetime import date

import httpx
import pytest
from agent_mocks import (
    MSFT_QUESTION,
    SEC_FIXTURES,
    CountingSource,
    Policy,
    change_id,
    msft_policy,
)

from malamo.agent import AgentConfig, resume_run, start_run, validate_final
from malamo.agent_export import export_run
from malamo.agent_store import RunBusy, RunStore
from malamo.agent_tools import BoundedSource
from malamo.sec import LiveSecSource, SecError

pytest.importorskip("google.genai")

AS_OF = date(2025, 11, 1)
ROOT = SEC_FIXTURES.parents[2]
WALMART = ROOT / "tests" / "fixtures" / "sec-walmart"
NI_CAPEX = (
    "How did Microsoft's net income and cash capital expenditure change from "
    "fiscal 2024 to fiscal 2025?"
)


class Crash(Exception):
    pass


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


def crash_at(point, occurrence=1):
    seen = {"count": 0}

    def fault(name):
        if name == point:
            seen["count"] += 1
            if seen["count"] == occurrence:
                raise Crash(name)

    return fault


def start(store, decide, *, question=NI_CAPEX, company="MSFT", source=None, **kw):
    policy = decide if isinstance(decide, Policy) else Policy(decide)
    source = source or CountingSource(SEC_FIXTURES)
    kw.setdefault("api_key", "test-key")
    kw.setdefault("sleep", lambda s: None)
    as_of = kw.pop("as_of", AS_OF)
    report = start_run(
        store,
        company,
        question,
        source,
        as_of,
        "live",
        transport=policy.transport(),
        **kw,
    )
    return report, policy, source


def resume(store, run_id, decide, source=None, **kw):
    policy = decide if isinstance(decide, Policy) else Policy(decide)
    source = source or CountingSource(SEC_FIXTURES)
    kw.setdefault("sleep", lambda s: None)
    report = resume_run(
        store,
        run_id,
        lambda: nullcontext(source),
        api_key="test-key",
        transport=policy.transport(),
        **kw,
    )
    return report, policy, source


def financials(years=(2024, 2025), metrics=None, **extra):
    out = {
        "action": "annual_financials",
        "purpose": "Get the annual figures.",
        "fiscal_years": list(years),
        **extra,
    }
    if metrics:
        out["metrics"] = list(metrics)
    return out


def value_of(payload, evidence_id):
    return next(int(e["value"]) for e in payload["evidence"] if e["id"] == evidence_id)


def billions(value):
    return f"${abs(value) / 1e9:.1f} billion"


def calc(part, text, *ids, kind="calculation"):
    return {"kind": kind, "part": part, "text": text, "evidence_ids": list(ids)}


def finish(findings, parts, **extra):
    return {
        "action": "finish",
        "purpose": "Answer.",
        "findings": findings,
        "parts": [{"part": p, "status": "answered"} for p in parts],
        **extra,
    }


def facts_reads(source):
    return sum("companyfacts" in url for url in source.reads)


# P1-1: coverage is judged against the original question.


def ni_capex_policy(cover_capex, *, ni_part="net income"):
    def decide(payload, turn):
        if not payload["evidence"]:
            return financials(metrics=["net_income", "capital_expenditure"])
        ni = value_of(payload, change_id("net_income"))
        findings = [
            calc(
                ni_part, f"Net income rose by {billions(ni)}.", change_id("net_income")
            )
        ]
        parts = [ni_part]
        if cover_capex:
            capex = value_of(payload, change_id("capital_expenditure"))
            findings.append(
                calc(
                    "capex",
                    f"Cash capital expenditure rose by {billions(capex)}.",
                    change_id("capital_expenditure"),
                )
            )
            parts.append("capex")
        return finish(findings, parts)

    return decide


def unresolved(report, metric_words):
    return [
        p
        for p in report.agent.parts
        if metric_words in p.part.lower() and p.status != "answered"
    ]


def test_p1_1_an_omitted_question_part_keeps_the_answer_partial(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    report, _, _ = start(store, ni_capex_policy(cover_capex=False))
    assert report.status == "partial", "a dropped capex part must not complete"
    [finding] = report.agent.findings
    assert finding.evidence_ids == [change_id("net_income")]
    assert unresolved(report, "capital expenditure")
    assert report.execution_status == "finished"

    control, _, _ = start(store, ni_capex_policy(cover_capex=True))
    assert control.status == "complete"
    assert not unresolved(control, "capital expenditure")


def test_p1_1_requirements_survive_resume_and_a_renamed_part(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    run_id = "1" * 64
    with pytest.raises(Crash):
        start(
            store,
            ni_capex_policy(cover_capex=True),
            run_id=run_id,
            fault=crash_at("tool_committed"),
        )
    report, _, _ = resume(
        store, run_id, ni_capex_policy(cover_capex=False, ni_part="earnings")
    )
    assert report.status == "partial"
    assert unresolved(report, "capital expenditure")
    assert [f.part for f in report.agent.findings] == ["earnings"]
    metrics = {r["metric"] for r in store.state(run_id)["requirements"]}
    assert {"net_income", "capital_expenditure"} <= metrics


# P1-2: issuer, cutoff and requested fiscal periods are binding.

FY23_24 = "How did Microsoft's net income change from fiscal 2023 to fiscal 2024?"


def test_p1_2_a_substituted_comparison_window_is_rejected_before_sec_work(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")

    def decide(payload, turn):
        if turn == 1:
            return financials((2024, 2025), ["net_income"])
        return finish(
            [
                calc(
                    "net income",
                    "Net income rose by $13.7 billion.",
                    change_id("net_income"),
                )
            ],
            ["net income"],
        )

    report, policy, source = start(store, decide, question=FY23_24)
    assert facts_reads(source) == 0, "the substituted window must not run"
    detail = policy.turns[1]["recent_outcomes"][-1]["detail"]
    assert "out_of_scope" in detail and "2023" in detail
    assert report.status != "complete"
    assert report.agent.actions == []


def test_p1_2_the_requested_window_still_works(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    earlier, later = "2023-06-30", "2024-06-30"

    def decide(payload, turn):
        if not payload["evidence"]:
            return financials((2023, 2024), ["net_income"])
        cid = change_id("net_income", earlier, later)
        ni = value_of(payload, cid)
        verb = "rose" if ni > 0 else "fell"
        return finish(
            [calc("net income", f"Net income {verb} by {billions(ni)}.", cid)],
            ["net income"],
        )

    report, _, source = start(store, decide, question=FY23_24)
    assert report.status == "complete"
    assert facts_reads(source) == 1


def test_p1_2_a_reply_naming_another_issuer_is_rejected(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")

    def decide(payload, turn):
        if turn == 1:
            return {**financials(metrics=["net_income"]), "company": "AAPL"}
        return {"action": "abstain", "purpose": "Stop.", "unknowns": ["Apple"]}

    report, policy, source = start(
        store, decide, question="How did Microsoft's net income compare with Apple's?"
    )
    assert facts_reads(source) == 0
    assert "out_of_scope" in json.dumps(policy.turns[1]["recent_outcomes"])
    assert report.agent.actions == []


def test_p1_2_a_filing_after_the_cutoff_is_out_of_scope(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")

    def decide(payload, turn):
        if turn == 1:
            return {
                "action": "filing_search",
                "purpose": "FY2025 commentary.",
                "query": "cash from operations",
                "fiscal_year": 2025,
            }
        return {"action": "abstain", "purpose": "Stop.", "unknowns": ["FY2025"]}

    report, policy, source = start(
        store, decide, question=MSFT_QUESTION, as_of=date(2025, 6, 1)
    )
    assert "out_of_scope" in policy.turns[1]["recent_outcomes"][-1]["detail"]
    assert not any("msft-2025" in url for url in source.reads)
    assert report.status != "complete"


def walmart_policy(cite_end):
    def decide(payload, turn):
        if not payload["evidence"]:
            return financials((2025, 2026), ["revenue"])
        record = next(
            e
            for e in payload["evidence"]
            if e["kind"] == "reported_fact" and e["period_end"] == cite_end
        )
        amount = f"${int(record['value']) / 1e9:.1f} billion"
        return finish(
            [
                calc(
                    "fiscal 2025 revenue",
                    f"Walmart's total revenue in fiscal 2025 was {amount}.",
                    record["id"],
                    kind="reported_fact",
                )
            ],
            ["fiscal 2025 revenue"],
        )

    return decide


def test_p1_2_a_non_calendar_fiscal_label_is_not_the_period_end_year(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    question = "What was Walmart's total revenue in fiscal 2025?"
    kwargs = dict(
        company="WMT",
        question=question,
        source=CountingSource(WALMART),
        as_of=date(2026, 3, 13),
    )
    # Walmart's fiscal 2026 ended on 2026-01-31; it is not fiscal 2025.
    wrong, _, _ = start(store, walmart_policy("2026-01-31"), **kwargs)
    assert wrong.status != "complete"
    assert wrong.agent.findings == []

    kwargs["source"] = CountingSource(WALMART)
    right, _, _ = start(store, walmart_policy("2025-01-31"), **kwargs)
    assert right.status == "complete"
    [finding] = right.agent.findings
    assert "$681.0 billion" in finding.stated
    assert finding.text == "Revenue was $680.985 billion in fiscal 2025."


def test_p1_2_requested_periods_survive_resume(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    run_id = "2" * 64

    def first(payload, turn):
        return financials((2023, 2024), ["net_income"], unresolved_parts=["check"])

    with pytest.raises(Crash):
        start(
            store,
            first,
            question=FY23_24,
            run_id=run_id,
            fault=crash_at("tool_committed"),
        )

    def substitute(payload, turn):
        if turn == 1:
            return financials((2024, 2025), ["net_income"], gap_id="G1")
        return {"action": "abstain", "purpose": "Stop.", "unknowns": ["n/a"]}

    report, policy, source = resume(store, run_id, substitute)
    assert facts_reads(source) == 0
    assert "out_of_scope" in policy.turns[1]["recent_outcomes"][-1]["detail"]
    assert store.state(run_id)["requested_years"] == [2023, 2024]


# P1-3: direction, magnitude and meaning are validated against signed values.

FCF_QUESTION = (
    "How did Microsoft's free cash flow change from fiscal 2024 to fiscal 2025?"
)


def test_p1_3_a_reversed_direction_cannot_complete(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")

    def decide(payload, turn):
        if not payload["evidence"]:
            return financials(metrics=["free_cash_flow"])
        return finish(
            [
                calc(
                    "free cash flow",
                    "Free cash flow increased by $2.460 billion.",
                    change_id("free_cash_flow"),
                )
            ],
            ["free cash flow"],
        )

    report, _, _ = start(store, decide, question=FCF_QUESTION)
    assert report.status != "complete"
    assert report.agent.findings == []
    assert any("direction" in note for note in report.agent.rejected_findings)


@pytest.fixture(scope="module")
def msft_records(tmp_path_factory):
    store = RunStore(tmp_path_factory.mktemp("p13") / "runs.sqlite")
    report, _, _ = start(store, msft_policy, question=MSFT_QUESTION)
    from malamo.agent_tools import RunScope

    run_id = report.agent.run_id
    state = store.state(run_id)
    return store.evidence(run_id), RunScope.model_validate(state["scope"])


@pytest.mark.parametrize(
    ("kind", "text", "ids", "accepted"),
    [
        ("calculation", "Free cash flow increased by $2.460 billion.", ["fcf"], False),
        (
            "calculation",
            "The change in free cash flow was +$2.460 billion.",
            ["fcf"],
            False,
        ),
        ("calculation", "Free cash flow fell by $2.460 billion.", ["fcf"], True),
        (
            "calculation",
            "The change in free cash flow was -$2.460 billion.",
            ["fcf"],
            True,
        ),
        ("calculation", "Free cash flow fell by $2.5 billion.", ["fcf"], True),
        (
            "calculation",
            "Free cash flow declined by about $2.46 billion.",
            ["fcf"],
            True,
        ),
        ("calculation", "Free cash flow fell by $3.1 billion.", ["fcf"], False),
        (
            "calculation",
            "Cash capital expenditure fell by $2.460 billion.",
            ["fcf"],
            False,
        ),
        ("calculation", "Free cash flow fell by 2.46%.", ["fcf"], False),
        ("calculation", "Free cash flow fell by $64.6 billion.", ["fcf"], False),
        ("calculation", "Net income rose by $17.6 billion.", ["ni", "ocf"], False),
        (
            "interpretation",
            "Free cash flow improved because capital expenditure fell.",
            ["fcf", "capex"],
            False,
        ),
        (
            "interpretation",
            "Capital expenditure rose by more than operating cash flow, so free cash flow declined.",
            ["fcf", "capex", "ocf"],
            True,
        ),
    ],
)
def test_p1_3_signed_values_bind_metric_unit_and_direction(
    msft_records, kind, text, ids, accepted
):
    from malamo.agent import NextAction

    evidence, scope = msft_records
    names = {
        "fcf": change_id("free_cash_flow"),
        "capex": change_id("capital_expenditure"),
        "ocf": change_id("operating_cash_flow"),
        "ni": change_id("net_income"),
    }
    final = NextAction.model_validate(
        finish([calc("change", text, *[names[i] for i in ids], kind=kind)], ["change"])
    )
    findings, rejected, _ = validate_final(final, evidence, scope)
    assert bool(findings) is accepted, rejected


# P1-4: the original deadline holds across work and recovery.


def crash_after_first_tool(store, run_id, clock):
    with pytest.raises(Crash):
        start(
            store,
            msft_policy,
            question=MSFT_QUESTION,
            run_id=run_id,
            clock=clock,
            fault=crash_at("attempt_reserved", 2),
        )


def test_p1_4_a_resume_after_the_deadline_makes_no_calls(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    clock, run_id = FakeClock(), "4" * 64
    crash_after_first_tool(store, run_id, clock)
    evidence = len(store.evidence(run_id))
    clock.now = 1125.0  # 125 seconds after a 60-second run started
    report, policy, source = resume(store, run_id, msft_policy, clock=clock)
    assert policy.turns == [] and source.reads == []
    assert report.agent.stop_reason == "deadline"
    assert len(report.agent.evidence) == evidence
    assert report.status == "partial"


def test_p1_4_a_resume_before_the_deadline_keeps_the_original_allowance(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    clock, run_id = FakeClock(), "5" * 64
    crash_after_first_tool(store, run_id, clock)
    clock.now = 1050.0
    timeouts = []

    def request(*args, **kwargs):
        timeouts.append((clock.now, kwargs["timeout_seconds"]))
        from malamo.gemini import request_json

        return request_json(*args, **kwargs)

    report, policy, _ = resume(store, run_id, msft_policy, clock=clock, request=request)
    assert timeouts, "time remained, so the run continues"
    assert all(timeout <= 1060.0 - now for now, timeout in timeouts)
    assert report.agent.collection_stop == "time_reserve"
    assert report.execution_status == "finished"


def test_p1_4_sec_retries_stop_at_the_run_deadline():
    clock = FakeClock(0.0)
    seen = []

    def handler(request):
        seen.append((clock.now, request.extensions["timeout"]["read"]))
        return httpx.Response(503)

    def sleep(seconds):
        clock.now += seconds

    client = httpx.Client(transport=httpx.MockTransport(handler), timeout=10)
    live = LiveSecSource(client, sleep=sleep)
    bounded = BoundedSource(live, 0, 16, lambda: 0.6 - clock.now)
    with pytest.raises(SecError):
        bounded.get_raw("https://www.sec.gov/Archives/edgar/data/1/doc.htm")
    assert seen and all(started < 0.6 for started, _ in seen)
    assert all(timeout <= 0.6 - started + 1e-9 for started, timeout in seen)


# P2-1: SEC read reservations are durable.


class CrashAfterFacts(CountingSource):
    def get(self, url):
        document = super().get(url)
        if "companyfacts" in url:
            raise Crash("after Company Facts")
        return document


def test_p2_1_a_crash_after_a_read_leaves_the_read_charged(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    run_id = "6" * 64
    crashing = CrashAfterFacts(SEC_FIXTURES)
    with pytest.raises(Crash):
        start(
            store, msft_policy, question=MSFT_QUESTION, run_id=run_id, source=crashing
        )
    assert store.state(run_id)["sec_reads"] == len(crashing.reads)

    report, _, source = resume(store, run_id, msft_policy)
    assert report.agent.usage.sec_reads == len(crashing.reads) + len(source.reads)


def test_p2_1_repeated_crashes_cannot_restart_the_read_allowance(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    run_id = "7" * 64
    config = AgentConfig(max_sec_reads=8)
    sources = [CrashAfterFacts(SEC_FIXTURES)]
    with pytest.raises(Crash):
        start(
            store,
            msft_policy,
            question=MSFT_QUESTION,
            run_id=run_id,
            source=sources[0],
            config=config,
        )
    report = None
    for _ in range(4):
        sources.append(CrashAfterFacts(SEC_FIXTURES))
        try:
            report, _, _ = resume(store, run_id, msft_policy, source=sources[-1])
            break
        except Crash:
            continue
    actual = sum(len(s.reads) for s in sources)
    assert actual <= config.max_sec_reads
    assert store.state(run_id)["sec_reads"] == actual
    assert report is not None and report.status != "complete"


def test_p2_1_cached_reads_take_no_slot_and_the_ceiling_holds(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    report, _, source = start(store, msft_policy, question=MSFT_QUESTION)
    assert len(set(source.reads)) == len(source.reads)
    assert report.agent.usage.sec_reads == len(source.reads)

    bounded = BoundedSource(CountingSource(SEC_FIXTURES), 2, 2, lambda: 60)
    with pytest.raises(SecError):
        bounded.get("https://data.sec.gov/submissions/CIK0000789019.json")
    assert bounded.source.reads == []


# P2-2: only equivalent tool calls are deduplicated.


def test_p2_2_a_different_metric_for_the_same_years_is_not_a_duplicate(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")

    def decide(payload, turn):
        if turn == 1:
            return financials(metrics=["net_income"], unresolved_parts=["capex"])
        if turn == 2:
            return financials(metrics=["capital_expenditure"], gap_id="G1")
        return {"action": "abstain", "purpose": "Stop.", "unknowns": ["n/a"]}

    report, _, _ = start(store, decide)
    ids = {r.id for r in report.agent.evidence}
    assert change_id("capital_expenditure") in ids
    assert [a.outcome for a in report.agent.actions] == ["ok", "ok"]


def test_p2_2_reordered_equivalent_requests_reuse_after_reopening(tmp_path):
    path = tmp_path / "runs.sqlite"
    run_id = "8" * 64

    def first(payload, turn):
        return financials(
            (2024, 2025),
            ["net_income", "capital_expenditure"],
            unresolved_parts=["check"],
        )

    with pytest.raises(Crash):
        start(RunStore(path), first, run_id=run_id, fault=crash_at("tool_committed"))

    def reordered(payload, turn):
        if turn == 1:
            return financials(
                (2025, 2024), ["capital_expenditure", "net_income"], gap_id="G1"
            )
        return {"action": "abstain", "purpose": "Stop.", "unknowns": ["n/a"]}

    report, policy, source = resume(RunStore(path), run_id, reordered)
    assert facts_reads(source) == 0
    assert (
        "recorded result is reused" in policy.turns[1]["recent_outcomes"][-1]["detail"]
    )
    assert len(report.agent.actions) == 1


# P2-3: the reserved finalization attempt only accepts finish or abstain.


def reserved_policy(final):
    def decide(payload, turn):
        if not payload["budget"]["finalize_only"]:
            return financials(metrics=["net_income"])
        return final(payload)

    return decide


@pytest.mark.parametrize(
    "final",
    [
        lambda p: {
            "action": "recall_evidence",
            "purpose": "Re-read.",
            "evidence_ids": [p["evidence"][0]["id"]],
        },
        lambda p: financials((2023, 2024), ["revenue"]),
        lambda p: {"action": "filing_search", "purpose": "More.", "query": "capex"},
    ],
    ids=["recall", "financials", "search"],
)
def test_p2_3_the_reserved_attempt_rejects_non_terminal_actions(tmp_path, final):
    store = RunStore(tmp_path / "runs.sqlite")
    config = AgentConfig(max_generation_attempts=2)
    report, policy, _ = start(store, reserved_policy(final), config=config)
    assert len(policy.turns) == 2
    assert report.agent.stop_reason == "invalid_final"
    assert report.agent.evidence and report.status != "complete"
    run_id = report.agent.run_id
    received = [
        e.data["action"] for e in store.events(run_id) if e.type == "decision_received"
    ]
    assert received == ["annual_financials"]
    assert len(report.agent.actions) == 1
    schema = json.loads(policy.requests[-1].content)["response_format"]["schema"]
    assert schema["properties"]["action"]["enum"] == ["finish", "abstain"]


@pytest.mark.parametrize("terminal", ["finish", "abstain"])
def test_p2_3_a_valid_terminal_reply_works_on_the_reserved_attempt(tmp_path, terminal):
    store = RunStore(tmp_path / "runs.sqlite")
    config = AgentConfig(max_generation_attempts=2)

    def final(payload):
        if terminal == "abstain":
            return {"action": "abstain", "purpose": "Stop.", "unknowns": ["capex"]}
        ni = value_of(payload, change_id("net_income"))
        return finish(
            [
                calc(
                    "net income",
                    f"Net income rose by {billions(ni)}.",
                    change_id("net_income"),
                )
            ],
            ["net income"],
        )

    report, policy, _ = start(
        store,
        reserved_policy(final),
        config=config,
        question="How did Microsoft's net income change from fiscal 2024 to fiscal 2025?",
    )
    assert len(policy.turns) == 2 and report.execution_status == "finished"
    assert report.agent.stop_reason == (
        "answered" if terminal == "finish" else "abstained"
    )
    assert report.status == ("complete" if terminal == "finish" else "partial")


# P2-4: one consistent export during recovery.


def test_p2_4_export_matches_the_phase_while_a_resume_advances(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    run_id = "3" * 64
    question = "How did Microsoft's net income change from fiscal 2024 to fiscal 2025?"

    def refused(payload, turn):
        return httpx.Response(400, json={"error": {"code": 400}})

    interrupted, _, _ = start(store, refused, question=question, run_id=run_id)
    assert interrupted.interruption.retryable
    still = export_run(store, run_id)
    assert still.execution_status == "interrupted"
    assert still.usage.generation_attempts == len(still.decisions) == 1

    captured = []

    def watch(event):
        if event.type == "tool_completed":
            captured.append(export_run(store, run_id))

    def answer(payload, turn):
        if not payload["evidence"]:
            return financials(metrics=["net_income"])
        ni = value_of(payload, change_id("net_income"))
        return finish(
            [
                calc(
                    "net income",
                    f"Net income rose by {billions(ni)}.",
                    change_id("net_income"),
                )
            ],
            ["net income"],
        )

    report, policy, source = resume(store, run_id, answer, on_event=watch)
    [during] = captured
    assert during.execution_status == "running"
    assert during.phase == "collecting"
    assert during.usage.generation_attempts == len(during.decisions) == 2
    assert during.usage.tool_invocations == len(during.actions) == 1
    assert change_id("net_income") in {r.id for r in during.evidence}

    turns, reads = len(policy.turns), len(source.reads)
    final = export_run(store, run_id)
    assert final.execution_status == "finished" and final.status == report.status
    assert final.usage.generation_attempts == len(final.decisions) == 3
    again, _, _ = resume(store, run_id, lambda *_: pytest.fail("Called Gemini"))
    assert again == report
    assert (len(policy.turns), len(source.reads)) == (turns, reads)


# Separate processes share the lease; an expired lease meets the deadline.


def test_a_lease_held_by_another_process_blocks_until_it_expires(tmp_path):
    path = tmp_path / "runs.sqlite"
    clock, run_id = FakeClock(), "0" * 64
    with pytest.raises(Crash):
        start(
            RunStore(path),
            msft_policy,
            question=MSFT_QUESTION,
            run_id=run_id,
            clock=clock,
            fault=crash_at("attempt_reserved", 2),
        )
    script = (
        "import sys; from pathlib import Path; from malamo.agent_store import RunStore; "
        "RunStore(Path(sys.argv[1])).acquire(sys.argv[2], 'dead-process')"
    )
    subprocess.run([sys.executable, "-c", script, str(path), run_id], check=True)
    with pytest.raises(RunBusy):
        resume(RunStore(path), run_id, msft_policy, clock=clock)

    import time

    later = RunStore(path, clock=lambda: time.time() + 121)
    clock.now += 121  # the lease outlives the 60-second run deadline
    report, policy, source = resume(later, run_id, msft_policy, clock=clock)
    assert policy.turns == [] and source.reads == []
    assert report.agent.stop_reason == "deadline"
