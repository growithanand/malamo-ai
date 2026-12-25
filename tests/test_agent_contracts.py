"""Contract regressions for the adaptive investigation.

Each section reproduces a failure found in review and checks the invariant
behind it with related wordings, tool outcomes and crash points. Gemini replies are scripted.
"""

import threading

import httpx
import pytest
from agent_mocks import (
    MSFT_QUESTION,
    SEC_FIXTURES,
    CountingSource,
    change_id,
    msft_policy,
)
from test_agent_regressions import (
    Crash,
    CrashAfterFacts,
    FakeClock,
    billions,
    calc,
    crash_at,
    facts_reads,
    financials,
    finish,
    resume,
    start,
    value_of,
)

from malamo.agent import AgentConfig, NextAction, validate_final
from malamo.agent_claims import claim_of, render
from malamo.agent_export import export_run
from malamo.agent_requirements import question_requirements
from malamo.agent_store import RunBusy, RunStore
from malamo.agent_tools import RunScope
from malamo.sec import FixtureSecSource, LiveSecSource

pytest.importorskip("google.genai")

FY24_25 = ("2024-06-30", "2025-06-30")
MSFT_2025 = "0000950170-25-100235"
MSFT_2024 = "0000950170-24-087843"


def abstain(payload=None, turn=None):
    return {"action": "abstain", "purpose": "Stop.", "unknowns": ["n/a"]}


def metric_findings(payload, metrics, earlier="2024-06-30", later="2025-06-30"):
    findings, parts = [], []
    for metric in metrics:
        cid = change_id(metric, earlier, later)
        value = value_of(payload, cid)
        verb = "rose" if value > 0 else "fell"
        label = metric.replace("_", " ")
        findings.append(
            calc(label, f"{label.capitalize()} {verb} by {billions(value)}.", cid)
        )
        parts.append(label)
    return finish(findings, parts)


def metric_policy(metrics, years=(2024, 2025)):
    def decide(payload, turn):
        if not payload["evidence"]:
            return financials(years, metrics)
        earlier, later = {
            (2023, 2024): ("2023-06-30", "2024-06-30"),
            (2024, 2025): FY24_25,
        }[tuple(years)]
        return metric_findings(payload, metrics, earlier, later)

    return decide


def unresolved(report, words):
    return [
        p
        for p in report.agent.parts
        if p.origin == "question" and words in p.part.lower() and p.status != "answered"
    ]


# 1. The original objective is persisted and completion is conservative.

CUSTOMERS = (
    "How did Microsoft's net income change from fiscal 2024 to fiscal 2025, and "
    "who are its largest customers?"
)


def test_1_an_unrecognized_subquestion_stays_unresolved(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    report, _, _ = start(store, metric_policy(["net_income"]), question=CUSTOMERS)
    assert report.status == "partial", "the customer subquestion was dropped"
    assert unresolved(report, "customers")
    assert [f.evidence_ids for f in report.agent.findings] == [
        [change_id("net_income")]
    ]


def test_1_an_unrelated_finding_cannot_answer_a_stock_price_question(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")

    def decide(payload, turn):
        if not payload["evidence"]:
            return financials(metrics=["net_income"])
        result = metric_findings(payload, ["net_income"])
        result["parts"] = [{"part": "stock price", "status": "answered"}]
        return result

    report, _, _ = start(
        store, decide, question="What is Microsoft's current stock price?"
    )
    assert report.status != "complete"
    assert unresolved(report, "stock price")


def test_1_another_mixed_objective_stays_partial(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    question = (
        "How did Microsoft's revenue change from fiscal 2024 to fiscal 2025, "
        "and what risks does it describe?"
    )
    report, _, _ = start(store, metric_policy(["revenue"]), question=question)
    assert report.status == "partial"
    assert unresolved(report, "risks")


def test_1_a_fully_supported_objective_still_completes(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    question = (
        "How did Microsoft's net income change from fiscal 2024 to fiscal 2025, "
        "and how did its operating cash flow change?"
    )
    policy = metric_policy(["net_income", "operating_cash_flow"])
    report, _, _ = start(store, policy, question=question)
    assert report.status == "complete"


def test_1_resume_and_renamed_parts_keep_the_original_objective(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    run_id = "a1" * 32
    with pytest.raises(Crash):
        start(
            store,
            metric_policy(["net_income"]),
            question=CUSTOMERS,
            run_id=run_id,
            fault=crash_at("tool_committed"),
        )

    def renamed(payload, turn):
        result = metric_findings(payload, ["net_income"])
        result["parts"] = [{"part": "everything asked", "status": "answered"}]
        return result

    report, _, _ = resume(store, run_id, renamed)
    assert report.status == "partial"
    assert unresolved(report, "customers")
    assert store.state(run_id)["question"] == CUSTOMERS


# 2. One verified fiscal scope throughout the run.

COMMA = (
    "How did Microsoft's net income change from fiscal 2024 to fiscal 2025, and "
    "how did its operating cash flow change?"
)


def test_2_a_comma_after_the_later_year_keeps_the_requested_window(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    policy = metric_policy(["net_income", "operating_cash_flow"], years=(2023, 2024))
    report, _, source = start(store, policy, question=COMMA)
    assert facts_reads(source) == 0, "FY2023-FY2024 is not the requested window"
    assert report.status != "complete"


@pytest.mark.parametrize(
    "question",
    [
        COMMA,
        "How did Microsoft's net income change from fiscal 2024 to fiscal 2025?",
        "How did Microsoft's net income change between FY2024 and FY2025; why?",
        "How did Microsoft's net income change from FY24 to FY25?",
        "How did Microsoft's net income change in fiscal years 2024 and 2025?",
        "As of November 1, 2025, how did Microsoft's net income change from "
        "fiscal 2024 to fiscal 2025?",
        "Using 10-Ks filed by 2025-11-01, how did Microsoft's net income change "
        "in fiscal 2025?",
        "As of November 1, 2025, how did Microsoft's net income change from "
        "fiscal 2023 to fiscal 2024?",
    ],
)
def test_2_wording_punctuation_and_cutoff_dates_resolve_the_same_scope(
    tmp_path, question
):
    store = RunStore(tmp_path / "runs.sqlite")
    expected = [2023, 2024] if "2023" in question else [2024, 2025]
    commits = []

    def decide(payload, turn):
        if not payload["evidence"] and not payload["recent_outcomes"]:
            return {
                "action": "annual_financials",
                "purpose": "Figures for the requested years.",
                "metrics": ["net_income"],
            }
        commits.extend(
            e["id"] for e in payload["evidence"] if e["id"].startswith("calc:change:")
        )
        return abstain()

    report, _, _ = start(store, decide, question=question)
    ends = {"2023": "2023-06-30", "2024": "2024-06-30", "2025": "2025-06-30"}
    want = change_id("net_income", ends[str(expected[0])], ends[str(expected[1])])
    assert commits == [want]
    assert (
        RunScope.model_validate(
            store.state(report.agent.run_id)["scope"]
        ).fiscal_targets
        == expected
    )


def test_2_the_scope_survives_resume(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    run_id = "a2" * 32

    def first(payload, turn):
        return financials(metrics=["net_income"], unresolved_parts=["cash flow"])

    with pytest.raises(Crash):
        start(
            store,
            first,
            question=COMMA,
            run_id=run_id,
            fault=crash_at("attempt_reserved", 2),
        )

    def substitute(payload, turn):
        if turn == 1:
            gap = payload["open_gaps"][0]["id"]
            return financials((2023, 2024), ["operating_cash_flow"], gap_id=gap)
        return abstain()

    report, policy, source = resume(store, run_id, substitute)
    assert facts_reads(source) == 0
    assert "out_of_scope" in policy.turns[1]["recent_outcomes"][-1]["detail"]
    scope = RunScope.model_validate(store.state(run_id)["scope"])
    assert scope.fiscal_targets == [2024, 2025]


ONE_YEAR = (
    "How much of its net income did Microsoft turn into operating cash in fiscal "
    "2025, and what did Microsoft's management say drove its operating cash flow?"
)


def one_year_findings(payload, years):
    ids = {
        2024: "fact:0000950170-25-100235:net_income:2024-06-30",
        2025: "fact:0000950170-25-100235:net_income:2025-06-30",
    }
    cited = [ids[y] for y in years if y in ids]
    if "change" in years:
        cited.append(change_id("net_income"))
    return {
        "kind": "reported_fact",
        "part": "net income",
        "text": "Net income is reported in the filing.",
        "evidence_ids": cited,
        "requirement_ids": ["R1"],
    }


@pytest.mark.parametrize(
    ("years", "accepted"),
    [([2025], True), ([2025, "change"], True), ([2024, 2025], True), ([2024], False)],
)
def test_2_the_prior_year_may_support_but_not_replace_the_requested_year(
    tmp_path, years, accepted
):
    store = RunStore(tmp_path / "runs.sqlite")

    def decide(payload, turn):
        if not payload["evidence"]:
            return financials(metrics=["net_income"])
        return finish([one_year_findings(payload, years)], [])

    report, _, _ = start(store, decide, question=ONE_YEAR)
    part = next(p for p in report.agent.parts if p.requirement_id == "R1")
    assert bool(report.agent.findings) == accepted
    assert (part.status == "answered") == accepted


def test_2_an_explanation_covers_only_the_metrics_of_its_own_clause():
    explanation = question_requirements(ONE_YEAR)[-1]
    assert explanation.metrics == ["operating_cash_flow"]
    together = question_requirements("How did revenue and net income change, and why?")
    assert together[-1].metrics == ["revenue", "net_income"]


# 3. Issuer scope covers the question and the published claims.


def test_3_a_cross_company_request_cannot_complete_from_one_issuer(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    question = (
        "How did Microsoft's net income change from fiscal 2024 to fiscal 2025 "
        "compared with Apple's?"
    )
    report, _, source = start(store, metric_policy(["net_income"]), question=question)
    assert report.status == "partial"
    assert unresolved(report, "apple")
    assert report.agent.findings, "the supported Microsoft finding is kept"
    assert not any("aapl" in url.lower() or "320193" in url for url in source.reads)


def test_3_a_claim_naming_another_issuer_is_not_verified(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    question = "How did Microsoft's net income change from fiscal 2024 to fiscal 2025?"

    def decide(payload, turn):
        if not payload["evidence"]:
            return financials(metrics=["net_income"])
        return finish(
            [
                calc(
                    "net income",
                    "Apple's net income increased by $13.696 billion.",
                    change_id("net_income"),
                )
            ],
            ["net income"],
        )

    report, _, _ = start(store, decide, question=question)
    assert report.agent.findings == []
    assert report.status != "complete"
    assert any("Apple" in note for note in report.agent.rejected_findings)


@pytest.mark.parametrize(
    "subject", ["MSFT", "Microsoft Corporation", "Microsoft Corp."]
)
def test_3_aliases_of_the_resolved_issuer_are_in_scope(tmp_path, subject):
    store = RunStore(tmp_path / "runs.sqlite")
    question = f"How did {subject}'s net income change from fiscal 2024 to fiscal 2025?"
    report, _, _ = start(store, metric_policy(["net_income"]), question=question)
    assert report.status == "complete"


def test_3_a_question_about_a_different_issuer_is_unresolved(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    question = "How did Apple's net income change from fiscal 2024 to fiscal 2025?"
    report, _, source = start(store, metric_policy(["net_income"]), question=question)
    assert report.status != "complete"
    assert unresolved(report, "apple")
    assert not any("320193" in url for url in source.reads)


# 4. Financial assertions are bound to evidence; the report renders them.


@pytest.fixture(scope="module")
def msft(tmp_path_factory):
    store = RunStore(tmp_path_factory.mktemp("c4") / "runs.sqlite")
    report, _, _ = start(store, msft_policy, question=MSFT_QUESTION)
    run_id = report.agent.run_id
    return store.evidence(run_id), RunScope.model_validate(store.state(run_id)["scope"])


OCF_2024 = f"fact:{MSFT_2025}:operating_cash_flow:2024-06-30"
OCF_2025 = f"fact:{MSFT_2025}:operating_cash_flow:2025-06-30"
NI_2024 = f"fact:{MSFT_2025}:net_income:2024-06-30"
NI_2025 = f"fact:{MSFT_2025}:net_income:2025-06-30"
FCF_CHANGE = change_id("free_cash_flow")
NI_CHANGE = change_id("net_income")


@pytest.mark.parametrize("order", [1, -1], ids=["cited-in-order", "cited-reversed"])
@pytest.mark.parametrize(
    ("kind", "text", "ids", "accepted"),
    [
        (
            "reported_fact",
            "Operating cash flow was $118.5 billion in fiscal 2024 and $136.2 billion in fiscal 2025.",
            [OCF_2024, OCF_2025],
            True,
        ),
        (
            "reported_fact",
            "Operating cash flow was $136.2 billion in fiscal 2024 and $118.5 billion in fiscal 2025.",
            [OCF_2024, OCF_2025],
            False,
        ),
        (
            "reported_fact",
            "Operating cash flow was $136.2 billion in fiscal 2024.",
            [OCF_2024, OCF_2025],
            False,
        ),
        (
            "calculation",
            "Free cash flow was -$2.460 billion in fiscal 2025.",
            [FCF_CHANGE],
            False,
        ),
        (
            "calculation",
            "Microsoft's free cash flow was $2.46 billion.",
            [FCF_CHANGE],
            False,
        ),
        (
            "calculation",
            "Free cash flow fell by $2.46 billion from fiscal 2024 to fiscal 2025.",
            [FCF_CHANGE],
            True,
        ),
        (
            "calculation",
            "The change in free cash flow was -$2.5 billion.",
            [FCF_CHANGE],
            True,
        ),
        ("calculation", "Free cash flow rose by $2.46 billion.", [FCF_CHANGE], False),
        ("calculation", "Free cash flow fell by $24.6 billion.", [FCF_CHANGE], False),
        # Seen live: levels and their change in one sentence.
        (
            "calculation",
            "Free cash flow was $74.071 billion in fiscal 2024 and $71.611 billion in "
            "fiscal 2025, a decrease of -$2.460 billion.",
            [
                "calc:free_cash_flow:2024-06-30",
                "calc:free_cash_flow:2025-06-30",
                FCF_CHANGE,
            ],
            True,
        ),
        ("calculation", "Free cash flow fell by 2.46%.", [FCF_CHANGE], False),
        (
            "reported_fact",
            "Net income was $118.5 billion in fiscal 2024.",
            [NI_2024, NI_2025, OCF_2024],
            False,
        ),
        (
            "reported_fact",
            "Net income was $88.1 billion in fiscal 2024 and $101.8 billion in fiscal 2025.",
            [NI_2024, NI_2025, OCF_2024],
            True,
        ),
        (
            "interpretation",
            "Operating cash flow fell to $118.5 billion in fiscal 2025.",
            [OCF_2024, OCF_2025],
            False,
        ),
        (
            "interpretation",
            "Higher operating cash flow did not offset the larger rise in capital expenditure.",
            [change_id("operating_cash_flow"), change_id("capital_expenditure")],
            True,
        ),
        # Seen live: a cited change with its start and end values.
        (
            "calculation",
            "Net income increased by $13,696 million from $88,136 million in fiscal "
            "2024 to $101,832 million in fiscal 2025.",
            [NI_CHANGE],
            True,
        ),
        (
            "calculation",
            "Net income increased by $13,696 million from $101,832 million in fiscal "
            "2024 to $88,136 million in fiscal 2025.",
            [NI_CHANGE],
            False,
        ),
        ("calculation", "Net income was $88,136 million.", [NI_CHANGE], False),
        # Seen live: the year after "from" belongs to the change.
        (
            "interpretation",
            "Net income was $101,832 million (up $13,696 million from fiscal 2024).",
            [NI_2025, NI_CHANGE],
            True,
        ),
        (
            "interpretation",
            "Net income was $88,136 million (up $13,696 million from fiscal 2024).",
            [NI_2024, NI_CHANGE],
            False,
        ),
        # Seen live: the direction of cash conversion, not of net income.
        (
            "interpretation",
            "This indicates lower cash conversion relative to net income.",
            [NI_CHANGE, change_id("operating_cash_flow")],
            True,
        ),
        (
            "interpretation",
            "This indicates higher cash conversion relative to net income.",
            [NI_CHANGE, change_id("operating_cash_flow")],
            False,
        ),
        (
            "interpretation",
            "This indicates lower cash conversion relative to net income.",
            [NI_CHANGE],
            False,
        ),
    ],
)
def test_4_assertions_bind_period_figure_type_sign_and_metric(
    msft, kind, text, ids, accepted, order
):
    evidence, scope = msft
    final = NextAction.model_validate(
        finish([calc("figures", text, *ids[::order], kind=kind)], ["figures"])
    )
    findings, rejected, _ = validate_final(final, evidence, scope)
    assert bool(findings) is accepted, rejected
    if accepted and kind != "interpretation":
        # The published text is rendered from the cited records; Gemini's
        # validated wording is kept separately.
        [finding] = findings
        claims = [claim_of(evidence[i], evidence) for i in ids[::order]]
        assert finding.text == " ".join(render(c) for c in claims)
        assert finding.stated == text


# 5. Deadline and budget are enforced at each dispatch.


def test_5_expiry_at_the_reservation_hook_sends_nothing(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    clock = FakeClock()

    def fault(point):
        if point == "attempt_reserved":
            clock.now = 1061.0

    report, policy, _ = start(
        store, msft_policy, question=MSFT_QUESTION, clock=clock, fault=fault
    )
    assert policy.requests == [], "the request was sent after the deadline"
    assert report.agent.stop_reason == "deadline"
    attempts = store.attempts(report.agent.run_id)
    assert [a.status for a in attempts] == ["suppressed"]
    assert report.agent.usage.generation_attempts == 0


def test_5_expiry_during_progress_work_sends_nothing(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    clock = FakeClock()

    def slow_progress(event):
        if event.type == "decision_requested":
            clock.now += 61

    report, policy, _ = start(
        store, msft_policy, question=MSFT_QUESTION, clock=clock, on_event=slow_progress
    )
    assert policy.requests == []
    assert report.agent.stop_reason == "deadline"


def test_5_expiry_during_backoff_sends_no_retry(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    clock = FakeClock()

    def unavailable(payload, turn):
        return httpx.Response(503, json={"error": {"code": 503}})

    def sleep(seconds):
        clock.now += 61

    report, policy, _ = start(store, unavailable, clock=clock, sleep=sleep)
    assert len(policy.requests) == 1
    assert report.agent.stop_reason == "deadline"


def test_5_a_late_dispatch_is_clamped_to_the_time_left(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    clock = FakeClock()
    timeouts = []

    def progress(event):
        if event.type == "decision_requested" and event.data["attempt"] == 1:
            clock.now = 1049.0  # 11 seconds left, 8 reserved for the final answer

    def request(*args, **kwargs):
        timeouts.append(kwargs["timeout_seconds"])
        from malamo.gemini import request_json

        return request_json(*args, **kwargs)

    start(
        store,
        msft_policy,
        question=MSFT_QUESTION,
        clock=clock,
        on_event=progress,
        request=request,
    )
    assert timeouts and timeouts[0] <= 3.0


def test_5_an_sec_read_admitted_before_its_reservation_waits_for_the_deadline(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    clock = FakeClock()

    def progress(event):
        if event.type == "sec_read_reserved" and "companyfacts" in event.data["url"]:
            clock.now += 61

    report, _, source = start(
        store, msft_policy, question=MSFT_QUESTION, clock=clock, on_event=progress
    )
    assert facts_reads(source) == 0
    assert report.status != "complete"


def test_5_limits_hold_through_the_normal_paths(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    config = AgentConfig(
        max_generation_attempts=3, max_tool_invocations=1, max_sec_reads=5
    )

    def greedy(payload, turn):
        if payload["budget"]["finalize_only"]:
            return abstain()
        return financials(
            metrics=["net_income"], gap_id="G1", unresolved_parts=["more"]
        )

    report, policy, source = start(store, greedy, config=config)
    usage = report.agent.usage
    assert usage.generation_attempts == len(policy.requests) <= 3
    assert usage.tool_invocations <= 1
    assert len(source.reads) <= 5 and usage.sec_reads == len(source.reads)


# 6. Outbound attempts are accounted for durably.


def test_6_a_crash_after_a_request_is_recovered_as_observed_or_uncertain(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    run_id = "a6" * 32
    crashing = CrashAfterFacts(SEC_FIXTURES)
    with pytest.raises(Crash):
        start(
            store, msft_policy, question=MSFT_QUESTION, run_id=run_id, source=crashing
        )
    _, _, source = resume(store, run_id, msft_policy)
    usage = export_run(store, run_id).usage
    actual = len(crashing.reads) + len(source.reads)
    assert usage.sec_requests == actual, "an upstream request went unrecorded"
    assert usage.sec_requests_uncertain == 1
    assert usage.sec_reads == actual


def test_6_a_crash_after_a_logical_reservation_charges_no_physical_request(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    run_id = "b6" * 32

    def crash_on_facts(event):
        if event.type == "sec_read_reserved" and "companyfacts" in event.data["url"]:
            raise Crash("before dispatch")

    source = CountingSource(SEC_FIXTURES)
    with pytest.raises(Crash):
        start(
            store,
            msft_policy,
            question=MSFT_QUESTION,
            run_id=run_id,
            source=source,
            on_event=crash_on_facts,
        )
    usage = export_run(store, run_id).usage
    assert usage.sec_reads == len(source.reads) + 1
    assert usage.sec_requests == len(source.reads)
    assert usage.sec_requests_uncertain == 0


class FixtureTransport:
    """Serve frozen fixture bytes over HTTP; fail or crash on chosen URLs."""

    def __init__(self, directory, script=None):
        self.fixtures = FixtureSecSource(directory)
        self.script = script or {}
        self.sent = []

    def __call__(self, request):
        url = str(request.url)
        self.sent.append(url)
        for part, outcomes in self.script.items():
            if part in url and outcomes:
                outcome = outcomes.pop(0)
                if outcome == "crash":
                    raise Crash(url)
                return httpx.Response(outcome)
        return httpx.Response(200, content=self.fixtures.get_raw(url).content)


def live_source(transport):
    client = httpx.Client(transport=httpx.MockTransport(transport), timeout=10)
    return LiveSecSource(client, sleep=lambda seconds: None)


def test_6_a_crash_across_an_sec_retry_keeps_both_physical_requests(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    run_id = "c6" * 32
    transport = FixtureTransport(SEC_FIXTURES, {"companyfacts": [503, "crash"]})
    with pytest.raises(Crash):
        start(
            store,
            msft_policy,
            question=MSFT_QUESTION,
            run_id=run_id,
            source=live_source(transport),
        )
    usage = export_run(store, run_id).usage
    assert usage.sec_requests == len(transport.sent)
    assert usage.sec_requests_uncertain == 1
    assert usage.sec_reads == len(set(transport.sent))

    healthy = FixtureTransport(SEC_FIXTURES)
    resume_run_live = resume(store, run_id, msft_policy, source=live_source(healthy))
    report = resume_run_live[0]
    usage = export_run(store, run_id).usage
    assert usage.sec_requests == len(transport.sent) + len(healthy.sent)
    assert usage.sec_requests_uncertain == 1
    assert report.execution_status == "finished"


def test_6_concurrent_resumes_do_not_double_charge(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    run_id = "d6" * 32
    with pytest.raises(Crash):
        start(
            store,
            msft_policy,
            question=MSFT_QUESTION,
            run_id=run_id,
            source=CrashAfterFacts(SEC_FIXTURES),
        )
    holding, released = threading.Event(), threading.Event()
    sources = [CountingSource(SEC_FIXTURES), CountingSource(SEC_FIXTURES)]
    errors = []

    def slow(payload, turn):
        holding.set()
        released.wait(10)
        return msft_policy(payload, turn)

    def first():
        resume(store, run_id, slow, source=sources[0])

    def second():
        holding.wait(10)
        try:
            resume(store, run_id, msft_policy, source=sources[1])
        except RunBusy as exc:
            errors.append(exc)
        finally:
            released.set()

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert len(errors) == 1 and sources[1].reads == []
    usage = export_run(store, run_id).usage
    assert usage.sec_reads == len(store.dispatches(run_id, "sec_read"))


# 7. Reuse is decided from the committed outcome and evidence.


class Recovering(CountingSource):
    """Company Facts is down until ``recover()`` is called."""

    def __init__(self, directory):
        super().__init__(directory, fail={"companyfacts"})

    def recover(self):
        self.fail = set()


def outage_policy(source):
    def decide(payload, turn):
        recent = payload["recent_outcomes"]
        if not recent:
            return financials(metrics=["net_income", "capital_expenditure"])
        if recent[-1]["outcome"] == "error" and len(recent) == 1:
            source.recover()
            return financials(
                metrics=["capital_expenditure"],
                gap_id=payload["open_gaps"][-1]["id"],
            )
        return abstain()

    return decide


def test_7_an_outage_does_not_suppress_a_later_lookup(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    source = Recovering(SEC_FIXTURES)
    report, policy, _ = start(store, outage_policy(source), source=source)
    assert change_id("capital_expenditure") in {r.id for r in report.agent.evidence}
    assert [a.outcome for a in report.agent.actions] == ["error", "ok"]


def test_7_a_complete_superset_is_reused_and_a_subset_is_not(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")

    def superset(payload, turn):
        if turn == 1:
            return financials(unresolved_parts=["capex"])
        if turn == 2:
            return financials(metrics=["capital_expenditure"], gap_id="G1")
        return abstain()

    report, policy, source = start(store, superset)
    assert facts_reads(source) == 1
    assert (
        "recorded result is reused" in policy.turns[2]["recent_outcomes"][-1]["detail"]
    )

    def subset(payload, turn):
        if turn == 1:
            return financials(metrics=["net_income"], unresolved_parts=["capex"])
        if turn == 2:
            return financials(metrics=["capital_expenditure"], gap_id="G1")
        return abstain()

    report, _, _ = start(store, subset)
    assert change_id("capital_expenditure") in {r.id for r in report.agent.evidence}


def test_7_failure_handling_survives_reopening_the_store(tmp_path):
    path = tmp_path / "runs.sqlite"
    run_id = "a7" * 32
    source = Recovering(SEC_FIXTURES)

    def first(payload, turn):
        return financials(
            metrics=["net_income", "capital_expenditure"], unresolved_parts=["x"]
        )

    with pytest.raises(Crash):
        start(
            RunStore(path),
            first,
            source=source,
            run_id=run_id,
            fault=crash_at("tool_committed"),
        )
    source.recover()

    def retry(payload, turn):
        if turn == 1:
            return financials(metrics=["capital_expenditure"], gap_id="G1")
        if turn == 2:
            gap = payload["open_gaps"][-1]["id"]
            return financials(metrics=["capital_expenditure"], gap_id=gap)
        return abstain()

    report, policy, healthy = resume(RunStore(path), run_id, retry)
    assert change_id("capital_expenditure") in {r.id for r in report.agent.evidence}
    assert facts_reads(healthy) == 1, "the second, equivalent lookup reuses the first"
    assert (
        "recorded result is reused" in policy.turns[2]["recent_outcomes"][-1]["detail"]
    )


# Spending limits apply before each outbound Gemini request.


def test_the_spend_cap_refuses_a_request_before_it_is_sent(tmp_path):
    from decimal import Decimal

    from malamo.gemini import GeminiBudget, gemini_budget

    store = RunStore(tmp_path / "runs.sqlite")
    budget = GeminiBudget(40, Decimal("0.02"))
    with gemini_budget(budget):
        report, policy, _ = start(store, msft_policy, question=MSFT_QUESTION)
    # A request's worst case (input plus the output cap, about $0.035
    # here) could pass $0.02, so it is refused before reaching the transport.
    assert policy.requests == []
    assert budget.snapshot()["attempted"] == 0
    assert report.agent.stop_reason == "model_error"

    roomy = GeminiBudget(40, Decimal("0.05"))
    with gemini_budget(roomy):
        _, policy, _ = start(store, msft_policy, question=MSFT_QUESTION)
    # Reported usage (thinking tokens included) replaces each reservation.
    assert roomy.snapshot()["attempted"] == len(policy.requests) > 1
    assert Decimal(0) < roomy.spent < Decimal("0.05")


def test_a_filing_search_without_a_query_uses_its_purpose(tmp_path):
    # Seen live: Gemini asked for filing_search with no query three times.
    store = RunStore(tmp_path / "runs.sqlite")

    def decide(payload, turn):
        if turn == 1:
            return {
                "action": "filing_search",
                "purpose": "Search the 2025 10-K for cash from operations commentary.",
                "fiscal_year": 2025,
            }
        return abstain()

    report, _, _ = start(store, decide, question=MSFT_QUESTION)
    [action] = report.agent.actions
    assert action.outcome != "error" and action.arguments["query"].startswith("Search")
