"""Live investigations require Gemini and never substitute local research rules.

Gemini replies are mocked; these tests check the workflow, not model quality.
"""

import json
from contextlib import nullcontext
from pathlib import Path

import httpx
import pytest

from malamo import cli, web
from malamo.checkpoint import Checkpoint
from malamo.evidence import FilingAnswer
from malamo.gemini import DEFAULT_MODEL, request_json
from malamo.investigation import (
    _require_live_synthesis,
    investigate,
    summary_evidence,
)
from malamo.sec import FixtureSecSource

ROOT = Path(__file__).resolve().parents[1]
INVESTOR_FILINGS = ROOT / "evals" / "fixtures" / "investor-filings"
QUESTION = (
    "Which five reportable segments does Procter & Gamble list in the Business "
    "section of its fiscal 2025 10-K?"
)


def _reply(output):
    return httpx.Response(
        200,
        json={
            "id": "mock",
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
                "total_input_tokens": 100,
                "total_output_tokens": 40,
                "total_tokens": 140,
            },
        },
    )


PLAN = {"steps": [{"tool": "ask", "focus": QUESTION}]}


def _gemini(synthesis, requests):
    """Plan with one filing question, then answer the summary request."""

    def handler(request):
        prompt = json.loads(json.loads(request.content)["input"])
        requests.append("synthesis" if "excerpts" in prompt else "planning")
        if "excerpts" not in prompt:
            return _reply(PLAN)
        return synthesis(request, prompt)

    return httpx.MockTransport(handler)


def _cited(request, prompt):
    excerpt = prompt["excerpts"][0]
    quote = excerpt["text"][:90]
    return _reply(
        {
            "claims": [{"text": quote, "evidence_id": excerpt["id"], "quote": quote}],
            "unanswered": [],
        }
    )


def _run(transport=None, api_key="test-key", mode="live"):
    pytest.importorskip("google.genai")
    source = FixtureSecSource(INVESTOR_FILINGS)
    return investigate(
        "PG",
        QUESTION,
        source,
        source.manifest.as_of,
        mode,
        model=DEFAULT_MODEL,
        api_key=api_key,
        transport=transport,
    )


def _passages(report):
    return [
        passage.id
        for step in report.results
        if isinstance(step.result, FilingAnswer)
        for passage in step.result.passages
    ]


def test_successful_gemini_investigation_plans_and_summarizes():
    requests = []
    report = _run(_gemini(_cited, requests))
    assert requests == ["planning", "synthesis"]
    assert report.planner == "gemini"
    assert report.planning_trace.outcome == "gemini"
    assert report.synthesis.outcome == "written"
    assert report.interruption is None
    assert report.status == "complete"
    assert report.execution_status == "finished"


def test_live_investigation_without_gemini_stops_before_research():
    def unexpected(request):
        pytest.fail("No request should be made without a key.")

    report = _run(httpx.MockTransport(unexpected), api_key="")
    assert report.status == "failed"
    assert report.results == []  # the local rules plan was not run
    assert report.interruption.stage == "configuration"
    assert report.interruption.retryable
    assert report.planner == "rules" and report.planning_trace is None


@pytest.mark.parametrize(
    "failure",
    [
        lambda request: (_ for _ in ()).throw(
            httpx.ReadTimeout("Provider detail.", request=request)
        ),
        lambda request: httpx.Response(503, json={"error": {"code": 503}}),
        lambda request: _reply({"steps": [{"tool": "open_shell", "focus": "x"}]}),
    ],
    ids=["timeout", "unavailable", "invalid-plan"],
)
def test_planning_failure_interrupts_without_a_local_plan(failure):
    requests = []

    def handler(request):
        requests.append(request)
        return failure(request)

    report = _run(httpx.MockTransport(handler))
    assert len(requests) >= 1
    assert all("excerpts" not in r.content.decode() for r in requests)
    assert report.status == "failed"
    assert report.results == []
    assert report.interruption.stage == "planning"
    assert report.planning_trace.outcome == "interrupted"
    assert "Using the local research plan" not in " ".join(report.notes)


@pytest.mark.parametrize(
    ("synthesis", "outcome"),
    [
        (
            lambda request, prompt: (_ for _ in ()).throw(
                httpx.ReadTimeout("Provider detail.", request=request)
            ),
            "provider_error",
        ),
        (
            lambda request, prompt: _reply(
                {
                    "claims": [
                        {
                            "text": "An invented claim.",
                            "evidence_id": prompt["excerpts"][0]["id"],
                            "quote": "Text that is not in the excerpt at all.",
                        }
                    ],
                    "unanswered": [],
                }
            ),
            "invalid_citations",
        ),
    ],
    ids=["provider-error", "invalid-citations"],
)
def test_synthesis_failure_keeps_evidence_and_is_partial(synthesis, outcome):
    requests = []
    report = _run(_gemini(synthesis, requests))
    offline = _run(mode="offline", api_key="")
    assert requests[0] == "planning" and "synthesis" in requests
    assert report.synthesis.outcome == outcome
    assert report.synthesis.claims == []
    assert report.interruption.stage == "synthesis"
    assert report.status == "partial"
    # The collected SEC evidence is preserved for the reader and a retry.
    assert _passages(report) == _passages(offline) != []
    assert report.synthesis.evidence_ids
    assert any("evidence is preserved" in note for note in report.notes)


def test_abstention_is_gemini_s_decision_not_an_interruption():
    requests = []
    report = _run(
        _gemini(
            lambda request, prompt: _reply(
                {"claims": [], "unanswered": ["The five segments."]}
            ),
            requests,
        )
    )
    assert report.synthesis.outcome == "abstained"
    assert report.interruption is None
    assert report.status == "partial"
    assert report.execution_status == "finished"
    assert _passages(report)


def test_unsummarized_live_evidence_is_never_complete():
    # A resumed live checkpoint runs the remaining tools without Gemini.
    offline = _run(mode="offline", api_key="")
    assert offline.status == "complete" and summary_evidence(offline)[0]
    resumed = offline.model_copy(update={"mode": "live"}, deep=True)
    _require_live_synthesis(resumed)
    assert resumed.status == "partial"
    assert resumed.interruption.stage == "synthesis"
    assert _passages(resumed) == _passages(offline)


@pytest.mark.parametrize("legacy", [False, True], ids=["pending", "legacy"])
def test_cli_resumes_synthesis_from_checkpoint(tmp_path, monkeypatch, capsys, legacy):
    class ProcessStopped(Exception):
        pass

    def stop():
        raise ProcessStopped

    calls = []
    path = tmp_path / "investigation.sqlite"
    transport = _gemini(_cited, calls)
    source = FixtureSecSource(INVESTOR_FILINGS)
    with Checkpoint.create(path) as checkpoint:
        with pytest.raises(ProcessStopped):
            investigate(
                "PG",
                QUESTION,
                source,
                source.manifest.as_of,
                "live",
                model=DEFAULT_MODEL,
                api_key="mock",
                transport=transport,
                checkpoint=checkpoint,
                on_synthesis=stop,
            )
        draft = checkpoint.read().report
        assert draft.execution_status == "awaiting_synthesis"
        assert draft.status == "partial"
        if legacy:
            with checkpoint.edit() as saved:
                saved.report.execution_status = None
                saved.report.status = "complete"
                saved.tool_status = None
                saved.tool_note_count = None

    def unexpected_source(*args, **kwargs):
        pytest.fail("The saved evidence should be sufficient for resuming synthesis.")

    monkeypatch.setattr(cli, "_open_source", unexpected_source)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    args = ["resume", str(path), "--format", "json"]
    assert cli.main(args) == 3
    interrupted = json.loads(capsys.readouterr().out)
    assert interrupted["execution_status"] == "interrupted"
    assert interrupted["interruption"]["stage"] == "synthesis"
    assert interrupted["status"] == "partial"
    assert calls == ["planning"]

    def synthesize(*args, **kwargs):
        return request_json(*args, **{**kwargs, "transport": transport})

    monkeypatch.setattr("malamo.synthesis.request_json", synthesize)
    monkeypatch.setenv("GEMINI_API_KEY", "mock")
    assert cli.main(args) == 0
    output = capsys.readouterr().out
    restored = json.loads(output)
    assert calls == ["planning", "synthesis"]
    assert restored["execution_status"] == "finished"
    assert restored["status"] == "complete"
    assert restored["interruption"] is None
    assert restored["notes"] == draft.notes
    assert restored["sources"] == draft.model_dump(mode="json")["sources"]
    assert restored["results"] == draft.model_dump(mode="json")["results"]
    assert cli.main(args) == 0
    assert capsys.readouterr().out == output
    assert calls == ["planning", "synthesis"]


def test_offline_investigations_are_unchanged():
    report = _run(mode="offline", api_key="")
    assert report.status == "complete"
    assert report.interruption is None and report.synthesis is None


def test_cli_live_investigation_without_a_key_reports_the_interruption(
    monkeypatch, capsys
):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    source = FixtureSecSource(INVESTOR_FILINGS)
    monkeypatch.setattr(cli, "_open_source", lambda mode, path: nullcontext(source))
    args = ["investigate", "PG", QUESTION, "--live", "--as-of", "2025-11-01"]
    assert cli.main(args + ["--format", "json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["interruption"]["stage"] == "configuration"
    assert report["results"] == []
    assert cli.main(args) == 1
    assert "Interrupted at configuration" in capsys.readouterr().out


def test_web_live_investigation_requires_gemini(client, monkeypatch):
    request = {
        "workflow": "investigate",
        "company": "Apple",
        "question": "What does Apple sell?",
        "mode": "live",
    }
    response = client.post("/api/research", json={**request, "use_gemini": False})
    assert response.status_code == 422
    monkeypatch.setattr(web, "_gemini_configured", lambda: False)
    response = client.post("/api/research", json=request)
    events = [json.loads(line) for line in response.iter_lines()]
    assert events[-1]["type"] == "error"
    assert "Live investigations require Gemini" in events[-1]["message"]


@pytest.mark.parametrize("crash", [False, True], ids=["provider-error", "crash"])
def test_web_retries_synthesis_after_restart(tmp_path, monkeypatch, crash):
    from starlette.testclient import TestClient

    calls = []
    transport = _gemini(_cited, calls)

    def gemini(*args, **kwargs):
        return request_json(*args, **{**kwargs, "transport": transport})

    def interrupted(*args, **kwargs):
        if crash:
            raise RuntimeError("Simulated shutdown before the summary was committed.")
        return request_json(
            *args,
            **{
                **kwargs,
                "transport": _gemini(
                    lambda request, prompt: httpx.Response(400), calls
                ),
            },
        )

    monkeypatch.setenv("GEMINI_API_KEY", "mock")
    monkeypatch.setattr("malamo.investigation.request_json", gemini)
    monkeypatch.setattr("malamo.synthesis.request_json", interrupted)
    source = FixtureSecSource(INVESTOR_FILINGS)
    monkeypatch.setattr(web, "open_source", lambda mode, path: nullcontext(source))
    database = tmp_path / "history.sqlite"
    base_url = "http://127.0.0.1"
    with TestClient(
        web.create_app(INVESTOR_FILINGS, database), base_url=base_url
    ) as app:
        response = app.post(
            "/api/research",
            json={
                "workflow": "investigate",
                "company": "PG",
                "question": QUESTION,
                "mode": "live",
                "orchestration": "plan",
            },
        )
    events = [json.loads(line) for line in response.iter_lines()]
    recovery_id = next(
        event["recovery_id"] for event in events if "recovery_id" in event
    )
    if crash:
        assert events[-1]["type"] == "error"
    else:
        saved = events[-1]["report"]
        assert saved["status"] == "partial"
        assert saved["interruption"]["recovery_id"] == recovery_id
    expected_calls = calls + ["synthesis"]

    def unexpected_source(*args, **kwargs):
        pytest.fail("Retrying synthesis should not reopen the SEC source.")

    monkeypatch.setattr(web, "open_source", unexpected_source)
    monkeypatch.setattr("malamo.synthesis.request_json", gemini)
    route = f"/api/investigations/{recovery_id}/synthesis"
    with TestClient(
        web.create_app(INVESTOR_FILINGS, database), base_url=base_url
    ) as app:
        response = app.post(route, json={})
        assert response.status_code == 200
        output = response.json()
        assert output["saved"]
        assert output["report"]["status"] == "complete"
        assert output["report"]["execution_status"] == "finished"
        assert output["report"]["interruption"] is None
        if not crash:
            assert output["report"]["sources"] == saved["sources"]
            assert output["report"]["results"] == saved["results"]
        assert app.post(route, json={}).json() == output
    assert calls == expected_calls


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    from starlette.testclient import TestClient

    app = web.create_app(ROOT / "tests/fixtures/sec", tmp_path / "history.sqlite")
    with TestClient(app, base_url="http://127.0.0.1") as test_client:
        yield test_client
