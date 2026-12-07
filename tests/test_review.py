import json
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from malamo import review
from malamo.cli import main
from malamo.evidence import (
    Filing,
    FilingAnswer,
    FilingPassage,
    Investigation,
    InvestigationClaim,
    InvestigationSynthesis,
    ModelUsage,
    ResearchResult,
)
from malamo.gemini import DEFAULT_MODEL, GeminiReply, GeminiRequestError

pytest.importorskip("google.adk")

_NAME = "Example"
_DATE = date(2025, 11, 1)
_QUESTION = "How did demand affect operating cash flow?"
_URL = "https://www.sec.gov/example#management-discussion"
_FIRST = "Demand increased for industrial pumps."
_SECOND = "Demand increased operating cash flow by $17.6 billion."
_ISSUE = {
    "requested_part": "Effect on operating cash flow",
    "problem": "The original report omits the amount and its driver.",
    "evidence_ids": ["P2"],
}


@pytest.fixture
def draft():
    filing = Filing(
        accession="0000000001-25-000001",
        form="10-K",
        filed_on=_DATE,
        period_end=date(2025, 9, 30),
        url=_URL,
    )
    fields = {
        "company_query": _NAME,
        "question": _QUESTION,
        "as_of": _DATE,
        "mode": "live",
        "status": "complete",
    }
    return Investigation(
        **fields,
        planner="gemini",
        results=[
            ResearchResult(
                tool="ask",
                focus=_QUESTION,
                result=FilingAnswer(
                    **fields,
                    filing=filing,
                    passages=[
                        FilingPassage(
                            id=key, section="management_discussion", text=text, url=_URL
                        )
                        for key, text in [("P1", _FIRST), ("P2", _SECOND)]
                    ],
                ),
            )
        ],
        synthesis=InvestigationSynthesis(
            outcome="written",
            elapsed_ms=25,
            claims=[
                InvestigationClaim(
                    text=_FIRST,
                    evidence_id="P1",
                    quote=_FIRST,
                    url=_URL,
                    period_end=filing.period_end,
                )
            ],
            usage=_usage(DEFAULT_MODEL, "filing-answer-v7", 1536),
        ),
    )


def _usage(model, version, max_output_tokens):
    return ModelUsage(
        model=model,
        prompt_version=version,
        max_output_tokens=max_output_tokens,
        thinking_level="low",
        input_tokens=100,
        output_tokens=30,
        thinking_tokens=20,
        total_tokens=150,
    )


@pytest.fixture
def model(monkeypatch):
    def install(*replies):
        requests = []

        def fake_request(api_key, model, **kwargs):
            requests.append({"model": model, **kwargs})
            reply = replies[len(requests) - 1]
            if isinstance(reply, Exception):
                raise reply
            return GeminiReply(
                text=json.dumps(reply),
                usage=_usage(
                    model, kwargs["prompt_version"], kwargs["max_output_tokens"]
                ),
            )

        monkeypatch.setattr(review, "request_json", fake_request)
        return requests

    return install


def _review(draft):
    return review.review_report(
        draft,
        api_key="fixture",
        review_model="gemini-review-model",
        revision_model=DEFAULT_MODEL,
    )


@pytest.mark.parametrize(
    ("decision", "issues", "outcome"),
    [
        ("accept", [], "accepted"),
        ("evidence_gap", [_ISSUE], "partial"),
        ("revise", [{**_ISSUE, "evidence_ids": ["missing"]}], "review_failed"),
    ],
)
def test_review_only_routes(draft, model, decision, issues, outcome):
    requests = model({"decision": decision, "issues": issues})

    result = _review(draft)

    assert result.outcome == outcome
    assert len(requests) == 1
    assert (result.claims == draft.synthesis.claims) == (outcome == "accepted")
    assert result.original_claims == draft.synthesis.claims


@pytest.mark.parametrize(
    ("text", "outcome"),
    [(_SECOND, "revised"), (_SECOND.replace("17.6", "18.6"), "review_failed")],
)
def test_revision_uses_evidence_and_respects_request_cap(draft, model, text, outcome):
    requests = model(
        {"decision": "revise", "issues": [_ISSUE]},
        {
            "claims": [{"text": text, "evidence_id": "P2", "quote": _SECOND}],
            "unanswered": [],
        },
    )

    result = _review(draft)

    assert result.outcome == outcome
    assert [request["model"] for request in requests] == [
        "gemini-review-model",
        DEFAULT_MODEL,
    ]
    assert requests[1]["payload"]["review"]["issues"] == [_ISSUE]
    assert result.requests[1].estimated_cost_usd is not None
    assert result.original_claims == draft.synthesis.claims
    if outcome == "revised":
        assert result.claims[0].url == _URL
        assert result.claims[0].period_end == date(2025, 9, 30)
    else:
        assert result.claims is None
        assert "number or date" in result.notes[0]


def test_cli_keeps_draft_when_the_revision_times_out(
    draft, model, tmp_path, monkeypatch, capsys
):
    requests = model(
        {"decision": "revise", "issues": [_ISSUE]},
        GeminiRequestError("Gemini request timed out."),
    )
    path = tmp_path / "draft.json"
    saved = draft.model_dump_json()
    path.write_text(saved, encoding="utf-8")
    monkeypatch.setenv("GEMINI_API_KEY", "fixture")

    assert main(["review", str(path)]) == 1

    result = json.loads(capsys.readouterr().out)
    assert result["outcome"] == "review_failed"
    assert result["notes"] == ["Gemini request timed out."]
    assert result["claims"] is None
    assert result["assessment"]["decision"] == "revise"
    assert len(requests) == 2
    assert path.read_text(encoding="utf-8") == saved


def test_script_only_investigation_is_rejected_without_a_model_call(draft, model):
    requests = model()
    draft.synthesis = None

    with pytest.raises(review.ReviewError, match="Gemini-written summary"):
        _review(draft)

    assert not requests


def test_review_evaluation_applies_request_cap_before_calling_gemini(draft, tmp_path):
    saved_report = tmp_path / "example.json"
    saved_report.write_text(draft.model_dump_json(), encoding="utf-8")
    cases = tmp_path / "cases.json"
    cases.write_text(
        json.dumps(
            {
                "as_of": _DATE.isoformat(),
                "cases": [
                    {
                        "id": "example",
                        "company": _NAME,
                        "question": _QUESTION,
                        "kind": "commentary",
                        "expected": _SECOND,
                        "sources": [_URL],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    output = tmp_path / "evaluation"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.evaluate_reviews",
            "run",
            "--cases",
            str(cases),
            "--reports",
            str(tmp_path),
            "--output",
            str(output),
            "--max-gemini-requests",
            "1",
        ],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "can require 2 requests" in result.stderr
    assert not output.exists()
