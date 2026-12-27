"""Adaptive run durability (gate 4) and the CLI and Starlette entry points."""

import json
import sqlite3
import threading
from contextlib import nullcontext
from datetime import date

import httpx
import pytest
from agent_mocks import (
    MSFT_QUESTION,
    SEC_FIXTURES,
    CountingSource,
    Policy,
    msft_policy,
)
from visitor import VisitorClient

from malamo import cli, web
from malamo.agent import open_run, resume_run, start_run
from malamo.agent_export import EXPORT_VERSION, export_run
from malamo.agent_store import RunBusy, RunStore, RunStoreError
from malamo.gemini import request_json

pytest.importorskip("google.genai")

AS_OF = date(2025, 11, 1)


class Crash(Exception):
    pass


def crash_at(point, occurrence=1):
    seen = {"count": 0}

    def fault(name):
        if name == point:
            seen["count"] += 1
            if seen["count"] == occurrence:
                raise Crash(name)

    return fault


def start(store, policy, source, run_id, **kwargs):
    return start_run(
        store,
        "MSFT",
        MSFT_QUESTION,
        source,
        AS_OF,
        "live",
        api_key="test-key",
        transport=policy.transport(),
        run_id=run_id,
        **kwargs,
    )


def resume(store, run_id, policy, source):
    return resume_run(
        store,
        run_id,
        lambda: nullcontext(source),
        api_key="test-key",
        transport=policy.transport(),
    )


def facts_reads(source):
    return sum("companyfacts" in url for url in source.reads)


def test_crash_after_a_committed_tool_resumes_without_redoing_it(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    policy, source, run_id = Policy(msft_policy), CountingSource(SEC_FIXTURES), "a" * 64
    with pytest.raises(Crash):
        start(store, policy, source, run_id, fault=crash_at("tool_committed"))
    assert [a.status for a in store.actions(run_id)] == ["committed"]
    assert facts_reads(source) == 1
    turns_before = len(policy.turns)

    report = resume(store, run_id, policy, source)
    assert facts_reads(source) == 1  # the committed tool was not re-executed
    assert report.status == "complete" and report.execution_status == "finished"
    assert [a.action_id for a in report.agent.actions] == ["A1", "A2", "A3"]
    assert report.agent.usage.generation_attempts == 4
    assert len(policy.turns) == turns_before + 3
    # The resumed request was rebuilt from saved evidence.
    assert policy.turns[turns_before]["evidence"]


def test_crash_after_reserving_an_attempt_keeps_budget_and_deadline(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    policy, source, run_id = Policy(msft_policy), CountingSource(SEC_FIXTURES), "b" * 64
    with pytest.raises(Crash):
        start(store, policy, source, run_id, fault=crash_at("attempt_reserved", 2))
    attempts = store.attempts(run_id)
    assert [a.status for a in attempts] == ["completed", "reserved"]
    used_before = store.state(run_id)["time_used_ms"]

    report = resume(store, run_id, policy, source)
    statuses = [a.status for a in store.attempts(run_id)]
    assert statuses[:2] == ["completed", "unknown"]
    assert len(statuses) == 4  # the unknown attempt still counts against the cap
    usage = report.agent.usage
    assert usage.generation_attempts == 4 and usage.generation_attempts_unknown == 1
    assert usage.usage_unknown and usage.input_tokens is not None
    # The reserved call's timeout is charged, so a restart cannot refresh time.
    assert usage.time_used_ms >= used_before + 12_000
    assert facts_reads(source) == 1
    assert report.execution_status == "finished"


def test_concurrent_resumes_run_each_action_once(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    source, run_id = CountingSource(SEC_FIXTURES), "c" * 64
    with pytest.raises(Crash):
        start(
            store, Policy(msft_policy), source, run_id, fault=crash_at("tool_committed")
        )
    holding, second_done = threading.Event(), threading.Event()

    def slow(payload, turn):
        holding.set()
        second_done.wait(10)
        return msft_policy(payload, turn + 1)

    policy = Policy(slow)
    results, errors = [], []

    def first():
        results.append(resume(store, run_id, policy, source))

    def second():
        holding.wait(10)
        try:
            results.append(resume(store, run_id, Policy(msft_policy), source))
        except RunBusy as exc:
            errors.append(exc)
        finally:
            second_done.set()

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert len(errors) == 1 and len(results) == 1
    actions = store.actions(run_id)
    assert [a.action_id for a in actions] == ["A1", "A2", "A3"]
    assert facts_reads(source) == 1
    assert len(store.attempts(run_id)) == 4


def test_a_locked_store_is_reported_as_a_store_error(tmp_path, monkeypatch):
    path = tmp_path / "runs.sqlite"
    store = RunStore(path)
    monkeypatch.setattr("malamo.agent_store.LOCK_TIMEOUT_SECONDS", 0)
    other = sqlite3.connect(path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    with pytest.raises(RunStoreError, match="Cannot update the run store"):
        store.create("a" * 64, {"phase": "collecting"}, "owner")
    other.execute("ROLLBACK")
    other.close()
    store.create("a" * 64, {"phase": "collecting"}, "owner")


def test_the_last_attempt_answers_after_two_timeouts(tmp_path):
    def slow(payload, turn):
        if turn in {2, 3}:
            raise httpx.ReadTimeout("slow")
        return msft_policy(payload, turn)

    policy = Policy(slow)
    store = RunStore(tmp_path / "runs.sqlite")
    source = CountingSource(SEC_FIXTURES)
    report = start(store, policy, source, "a" * 64, sleep=lambda seconds: None)
    assert report.agent.stop_reason == "answered"
    assert report.agent.collection_stop == "attempt_reserve"
    assert report.agent.findings
    assert len(policy.turns) == 4


def test_reopening_a_finished_run_makes_no_calls(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    policy, source, run_id = Policy(msft_policy), CountingSource(SEC_FIXTURES), "d" * 64
    report = start(store, policy, source, run_id)
    turns, reads, events = (
        len(policy.turns),
        len(source.reads),
        len(store.events(run_id)),
    )

    def no_source():
        pytest.fail("Reopening a finished run must not open an SEC source.")

    again = resume_run(
        store,
        run_id,
        no_source,
        api_key="test-key",
        transport=Policy(lambda *_: pytest.fail("Called Gemini")).transport(),
    )
    assert again == report == open_run(store, run_id)
    assert (len(policy.turns), len(source.reads)) == (turns, reads)
    assert len(store.events(run_id)) == events


def test_an_expired_lease_from_a_dead_process_can_be_taken_over(tmp_path):
    now = [1000.0]
    store = RunStore(tmp_path / "runs.sqlite", clock=lambda: now[0])
    store.create("e" * 64, {"phase": "collecting"}, "dead-owner")
    with pytest.raises(RunBusy):
        store.acquire("e" * 64, "new-owner")
    now[0] += 121
    store.acquire("e" * 64, "new-owner")


def test_a_late_reply_after_losing_the_lease_is_discarded(tmp_path):
    from malamo.agent_store import LeaseLost

    now = [1000.0]
    store = RunStore(tmp_path / "runs.sqlite", clock=lambda: now[0])
    run_id = "9" * 64

    def stalled(payload, turn):
        if turn == 2:
            # The process looks dead: its lease expires and another worker
            # takes the run over while this reply is still in flight.
            now[0] += 500
            store.acquire(run_id, "other-worker")
        return msft_policy(payload, turn)

    policy = Policy(stalled)
    with pytest.raises(LeaseLost):
        start(store, policy, CountingSource(SEC_FIXTURES), run_id)
    types = [event.type for event in store.events(run_id)]
    assert types.count("decision_received") == 1  # the late reply was not used
    assert [a.status for a in store.attempts(run_id)] == ["completed", "reserved"]
    assert [a.status for a in store.actions(run_id)] == ["committed"]


def test_a_run_saved_before_deadlines_and_requirements_still_resumes(tmp_path):
    import sqlite3

    store = RunStore(tmp_path / "runs.sqlite")
    policy, source, run_id = Policy(msft_policy), CountingSource(SEC_FIXTURES), "8" * 64
    with pytest.raises(Crash):
        start(store, policy, source, run_id, fault=crash_at("tool_committed"))
    state = store.state(run_id)
    for key in ("deadline_at", "started_at", "requirements", "requested_years"):
        state.pop(key)
    state["schema"] = 1
    with sqlite3.connect(store.path) as connection:
        connection.execute(
            "UPDATE runs SET state = ? WHERE run_id = ?", (json.dumps(state), run_id)
        )
    report = resume(store, run_id, policy, source)
    assert report.execution_status == "finished" and report.status == "complete"
    assert store.state(run_id)["deadline_at"] is not None
    assert facts_reads(source) == 1


def test_export_records_visible_evidence_and_excludes_prompts(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    policy, run_id = Policy(msft_policy), "f" * 64
    start(store, policy, CountingSource(SEC_FIXTURES), run_id, case_id="msft-capex")
    exported = export_run(store, run_id)
    assert exported.export_version == EXPORT_VERSION
    assert exported.case_id == "msft-capex" and exported.workflow == "adaptive"
    first, second = exported.decisions[:2]
    assert first.visible_evidence_ids == [] and first.action == "annual_financials"
    assert set(exported.actions[0].output_evidence_ids) <= set(
        second.visible_evidence_ids
    )
    assert exported.actions[1].input_evidence_ids == second.visible_evidence_ids
    assert exported.actions[2].arguments["query"] == "cash from operations increased"
    assert [e.seq for e in exported.events] == sorted(e.seq for e in exported.events)
    text = exported.model_dump_json()
    assert "test-key" not in text and "You direct a bounded investigation" not in text
    assert exported.usage.generation_attempts == 4 and exported.usage.input_tokens


# Entry points


def mock_gemini(monkeypatch, policy):
    transport = policy.transport()
    monkeypatch.setattr(
        "malamo.agent.request_json",
        lambda *a, **k: request_json(*a, **{**k, "transport": transport}),
    )


def test_cli_runs_resumes_and_exports_an_adaptive_investigation(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    source = CountingSource(SEC_FIXTURES)
    monkeypatch.setattr(cli, "_open_source", lambda mode, path: nullcontext(source))
    calls = {"count": 0}
    policy = Policy(msft_policy)
    transport = policy.transport()

    def interrupted(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 2:
            raise KeyboardInterrupt
        return request_json(*args, **{**kwargs, "transport": transport})

    monkeypatch.setattr("malamo.agent.request_json", interrupted)
    store = tmp_path / "runs.sqlite"
    args = [
        "investigate",
        "MSFT",
        MSFT_QUESTION,
        "--live",
        "--as-of",
        "2025-11-01",
        "--run-store",
        str(store),
    ]
    assert cli.main(args + ["--format", "json"]) == 130
    captured = capsys.readouterr()
    run_id = captured.err.split("Research run ", 1)[1].split(".", 1)[0]
    assert "malamo resume --run" in captured.err

    assert (
        cli.main(
            ["resume", "--run", run_id, "--run-store", str(store), "--format", "json"]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["planner"] == "agent" and report["status"] == "complete"
    assert report["agent"]["usage"]["generation_attempts_unknown"] == 1
    assert facts_reads(source) == 1

    count = calls["count"]
    assert cli.main(["resume", "--run", run_id, "--run-store", str(store)]) == 0
    assert "## Findings" in capsys.readouterr().out
    assert calls["count"] == count

    assert cli.main(["export-run", run_id, "--run-store", str(store)]) == 0
    assert json.loads(capsys.readouterr().out)["export_version"] == EXPORT_VERSION


def test_cli_plan_orchestration_stays_available(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    source = CountingSource(SEC_FIXTURES)
    monkeypatch.setattr(cli, "_open_source", lambda mode, path: nullcontext(source))
    args = [
        "investigate",
        "MSFT",
        MSFT_QUESTION,
        "--live",
        "--format",
        "json",
        "--orchestration",
        "plan",
    ]
    assert cli.main(args) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["planner"] == "rules" and report["agent"] is None
    assert report["interruption"]["stage"] == "configuration"
    with pytest.raises(SystemExit):
        cli.main(
            [
                "investigate",
                "MSFT",
                MSFT_QUESTION,
                "--live",
                "--checkpoint",
                str(tmp_path / "x.sqlite"),
            ]
        )


def test_web_streams_committed_progress_and_resumes_after_restart(
    tmp_path, monkeypatch
):

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(web, "_gemini_configured", lambda: True)
    source = CountingSource(SEC_FIXTURES)
    monkeypatch.setattr(web, "open_source", lambda mode, path: nullcontext(source))
    monkeypatch.setattr("malamo.agent.time.sleep", lambda seconds: None)

    def unavailable_after_first(payload, turn):
        if turn == 1:
            return msft_policy(payload, turn)
        return httpx.Response(503, json={"error": {"code": 503}})

    mock_gemini(monkeypatch, Policy(unavailable_after_first))
    database = tmp_path / "history.sqlite"
    request = {
        "workflow": "investigate",
        "company": "MSFT",
        "cik": 789019,
        "question": MSFT_QUESTION,
        "mode": "live",
    }
    with VisitorClient(
        web.create_app(SEC_FIXTURES, database), base_url="http://127.0.0.1"
    ) as app:
        events = [
            json.loads(line)
            for line in app.post("/api/research", json=request).iter_lines()
        ]
        token = app.headers["x-malamo-session"]
    activity = [e for e in events if e["type"] == "activity" and "run_id" in e]
    run_id = activity[0]["run_id"]
    assert all(e.get("planner") == "agent" for e in activity)
    assert any(e.get("steps") for e in activity)
    result = events[-1]
    assert result["type"] == "result" and result["saved"]
    assert "review" not in result  # automatic review stays out of this path
    report = result["report"]
    assert report["execution_status"] == "interrupted" and report["status"] == "partial"
    assert report["interruption"]["retryable"]
    assert report["interruption"]["recovery_id"] == run_id
    assert report["agent"]["stop_reason"] == "model_error"
    assert report["agent"]["evidence"]

    policy = Policy(msft_policy)
    mock_gemini(monkeypatch, policy)
    route = f"/api/runs/{run_id}/resume"
    with VisitorClient(
        web.create_app(SEC_FIXTURES, database), base_url="http://127.0.0.1"
    ) as app:
        # The same browser tab, after the server restarted.
        app.headers["x-malamo-session"] = token
        output = app.post(route, json={})
        assert output.status_code == 200
        finished = output.json()
        assert finished["saved"]
        assert finished["report"]["execution_status"] == "finished"
        assert finished["report"]["agent"]["stop_reason"] == "answered"
        assert finished["report"]["agent"]["usage"]["generation_attempts"] == 4
        turns = len(policy.turns)
        assert app.post(route, json={}).json()["report"] == finished["report"]
        assert len(policy.turns) == turns
        trace = app.get(f"/api/runs/{run_id}").json()
        assert trace["export_version"] == EXPORT_VERSION
        assert app.post(f"/api/runs/{'0' * 64}/resume", json={}).status_code == 404
    assert facts_reads(source) == 1
