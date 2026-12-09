import hashlib
import json
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from malamo.checkpoint import Checkpoint, CheckpointError
from malamo.cli import main
from malamo.evidence import (
    Investigation,
    InvestigationProgress,
    Issuer,
    ModelUsage,
    PlanStep,
    ResearchPlan,
)
from malamo.gemini import DEFAULT_MODEL, GeminiReply
from malamo.investigation import investigate, resume_investigation
from malamo.sec import FixtureSecSource, company_facts_url, submissions_url

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sec"
AS_OF = date(2025, 11, 1)
QUESTION = "Did Microsoft's operating cash flow improve, and what did management say drove the change?"


def test_resume_keeps_completed_evidence_and_reuses_the_saved_gemini_plan(
    tmp_path, monkeypatch
):
    path = tmp_path / "saved research" / "investigation.sqlite"
    original_source = FixtureSecSource(FIXTURES)
    original_get = original_source.get_raw
    planning_calls = []

    def plan(*args, **kwargs):
        planning_calls.append(kwargs["payload"])
        return GeminiReply(
            text=json.dumps(
                {
                    "steps": [
                        {
                            "tool": "research",
                            "focus": "How did operating cash flow change?",
                        },
                        {
                            "tool": "ask",
                            "focus": "What drove the change in cash from operations?",
                        },
                    ]
                }
            ),
            usage=ModelUsage(
                model=DEFAULT_MODEL,
                prompt_version="research-plan-v1",
                max_output_tokens=512,
                thinking_level="low",
                total_tokens=120,
            ),
        )

    def interrupted(url):
        if url.endswith(".htm"):
            raise KeyboardInterrupt
        return original_get(url)

    monkeypatch.setattr("malamo.investigation.request_json", plan)
    monkeypatch.setattr(original_source, "get_raw", interrupted)
    with Checkpoint.create(path) as checkpoint:
        with pytest.raises(KeyboardInterrupt):
            investigate(
                "Microsoft",
                QUESTION,
                original_source,
                AS_OF,
                "live",
                model=DEFAULT_MODEL,
                api_key="local-only-test-key",
                checkpoint=checkpoint,
            )
        before = checkpoint.read()
        assert not before.tools_finished
        assert [step.tool for step in before.report.results] == ["research"]
        assert before.report.planner == "gemini"

    assert b"local-only-test-key" not in path.read_bytes()
    resume_source = FixtureSecSource(FIXTURES)
    resume_get = resume_source.get_raw
    requests = []

    def source_with_new_metadata(url):
        requests.append(url)
        raw = resume_get(url)
        if url == submissions_url(789019):
            content = raw.content + b"\n"
            source = raw.source.model_copy(
                update={"sha256": hashlib.sha256(content).hexdigest()}
            )
            return replace(raw, source=source, content=content)
        return raw

    monkeypatch.setattr(resume_source, "get_raw", source_with_new_metadata)
    with Checkpoint.open(path) as checkpoint:
        report = resume_investigation(checkpoint, resume_source)
        persisted = checkpoint.read()
        assert persisted.tools_finished
        assert persisted.report == report

    assert len(planning_calls) == 1
    assert report.planning_usage.total_tokens == 120
    assert [step.tool for step in report.results] == ["research", "ask"]
    assert report.results[0] == before.report.results[0]
    assert report.metric_changes[0].absolute_change == 17_614_000_000
    assert report.status == "partial"
    assert report.execution_status == "interrupted"
    assert company_facts_url(789019) not in requests
    assert len(requests) == 2
    variants = {
        record.sha256
        for record in report.sources
        if record.url == submissions_url(789019)
    }
    assert len(variants) == 2
    assert any("source changed between steps" in note for note in report.notes)


def test_cli_resumes_from_the_saved_offline_snapshot(tmp_path, monkeypatch, capsys):
    path = tmp_path / "investigation.sqlite"

    def stop_during_commentary(*args, **kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as interrupted:
        interrupted.setattr(
            "malamo.investigation.answer_question", stop_during_commentary
        )
        assert (
            main(
                [
                    "investigate",
                    "Microsoft",
                    QUESTION,
                    "--offline",
                    "--fixture-dir",
                    str(FIXTURES),
                    "--checkpoint",
                    str(path),
                ]
            )
            == 130
        )
        assert "malamo resume" in capsys.readouterr().err

    def unexpected_financial_research(*args, **kwargs):
        pytest.fail("The already completed research step was repeated.")

    monkeypatch.setattr("malamo.investigation.research", unexpected_financial_research)
    monkeypatch.chdir(tmp_path)
    assert main(["resume", str(path), "--format", "json"]) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["as_of"] == AS_OF.isoformat()
    assert [step["tool"] for step in report["results"]] == ["research", "ask"]


def test_completed_checkpoint_returns_the_same_report_without_opening_a_source(
    tmp_path, monkeypatch, capsys
):
    path = tmp_path / "investigation.sqlite"
    assert (
        main(
            [
                "investigate",
                "Apple",
                "What does Apple sell?",
                "--offline",
                "--fixture-dir",
                str(FIXTURES),
                "--checkpoint",
                str(path),
                "--format",
                "json",
            ]
        )
        == 0
    )
    original = capsys.readouterr().out

    def unexpected_source(*args, **kwargs):
        pytest.fail("Resuming a finished report opened a source.")

    monkeypatch.setattr("malamo.cli._open_source", unexpected_source)
    assert main(["resume", str(path), "--format", "json"]) == 0
    assert capsys.readouterr().out == original


def test_legacy_live_rules_plan_is_not_executed_on_resume(tmp_path):
    with Checkpoint.create(tmp_path / "legacy.sqlite") as checkpoint:
        checkpoint.initialize(
            InvestigationProgress(
                report=Investigation(
                    company_query="Microsoft",
                    question="What was Microsoft's revenue?",
                    as_of=AS_OF,
                    mode="live",
                    issuer=Issuer(ticker="MSFT", cik=789019, name="Microsoft"),
                ),
                plan=ResearchPlan(steps=[PlanStep(tool="research", focus="Revenue")]),
            )
        )
        report = resume_investigation(checkpoint)
        assert report.execution_status == "interrupted"
        assert report.interruption.stage == "planning"
        assert not report.interruption.retryable
        assert report.results == []
        assert checkpoint.read().report == report
        assert resume_investigation(checkpoint) == report


def test_create_does_not_replace_an_existing_file(tmp_path):
    path = tmp_path / "existing.sqlite"
    path.write_bytes(b"existing user data")

    with pytest.raises(CheckpointError, match="already exists"):
        Checkpoint.create(path)

    assert path.read_bytes() == b"existing user data"


def test_concurrent_resume_cannot_advance_a_locked_checkpoint(tmp_path):
    path = tmp_path / "investigation.sqlite"
    progress = InvestigationProgress(
        report=Investigation(
            company_query="Apple",
            question="What does it sell?",
            as_of=AS_OF,
            mode="offline",
        ),
    )
    with Checkpoint.create(path) as first:
        first.initialize(progress)
        with Checkpoint.open(path) as second, first.edit() as saved:
            saved.report.notes.append("Saved by the first run.")
            with pytest.raises(CheckpointError, match="in use"), second.edit():
                pytest.fail("A second run acquired a write lock.")
            assert second.read() == progress
        assert first.read().report.notes == ["Saved by the first run."]
