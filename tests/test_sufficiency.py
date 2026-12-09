"""Mocked tests of the experimental evidence-sufficiency contract.

These tests check the workflow: schema, label derivation, status handling and
that retrieval is untouched. The model replies are scripted, so they say
nothing about whether Gemini classifies real evidence reliably. That needs the
live protocol in scripts/evaluate_sufficiency.py.
"""

import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import httpx
import pytest

from malamo.evidence import CitedClaim, FilingAnswer, FilingPassage, RequestedPart
from malamo.gemini import DEFAULT_MODEL
from malamo.investigation import investigate, rule_plan, summary_evidence
from malamo.sec import FixtureSecSource
from malamo.synthesis import (
    PROMPT_VERSION,
    SUFFICIENCY_PROMPT_VERSION,
    add_gemini_synthesis,
    classify_sufficiency,
)

ROOT = Path(__file__).resolve().parents[1]
INVESTOR_FILINGS = ROOT / "evals" / "fixtures" / "investor-filings"
PG_SEGMENTS = (
    "Which five reportable segments does Procter & Gamble list in the Business "
    "section of its fiscal 2025 10-K?"
)

PRO = (
    "Our professional customers are primarily renovators and remodelers, general "
    "contractors, handymen, property managers, installers and specialty tradesmen."
)
WATER = "We sell water heaters and offer installation services in most stores."


def _answer(question, *texts):
    return FilingAnswer(
        company_query="Example",
        question=question,
        as_of=date(2025, 11, 1),
        mode="live",
        status="complete",
        passages=[
            FilingPassage(
                id=f"P{index}",
                section="business",
                url=f"https://www.sec.gov/example#p{index}",
                text=text,
            )
            for index, text in enumerate(texts, 1)
        ],
    )


def _reply(body, seen=None):
    def handler(request):
        if seen is not None:
            seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "mock-interaction",
                "object": "interaction",
                "status": "completed",
                "model": DEFAULT_MODEL,
                "steps": [
                    {
                        "type": "model_output",
                        "content": [{"type": "text", "text": json.dumps(body)}],
                    }
                ],
                "usage": {
                    "total_input_tokens": 300,
                    "total_output_tokens": 60,
                    "total_tokens": 360,
                },
            },
        )

    return httpx.MockTransport(handler)


def _synthesize(answer, body, seen=None, **options):
    pytest.importorskip("google.genai")
    return add_gemini_synthesis(
        answer, "test-key", DEFAULT_MODEL, transport=_reply(body, seen), **options
    )


def _part(part, status, *ids):
    return RequestedPart(part=part, status=status, evidence_ids=list(ids))


def _claim(evidence_id, quote):
    return {"text": quote, "evidence_id": evidence_id, "quote": quote}


@pytest.mark.parametrize(
    ("claims", "parts", "label"),
    [
        (["P1"], [("who", "supported", "P1")], "sufficient"),
        (["P1"], [("who", "supported", "P1"), ("price", "not_in_evidence")], "partial"),
        ([], [("who", "not_in_evidence")], "insufficient"),
        # Claims about the topic with no supported part are not an answer.
        (["P1"], [("who", "not_in_evidence")], "unassessed"),
        # A part may only cite evidence that a verified claim quotes.
        (["P1"], [("who", "supported", "P2")], "unassessed"),
        (["P1"], [("who", "supported")], "unassessed"),
        ([], [("who", "not_in_evidence", "P1")], "unassessed"),
    ],
)
def test_label_is_derived_from_verified_claims(claims, parts, label):
    claimed = [_claim(evidence_id, "A quote long enough.") for evidence_id in claims]

    result, _ = classify_sufficiency(
        [CitedClaim(**claim) for claim in claimed],
        [_part(*part) for part in parts],
    )
    assert result == label


def test_unsupported_question_with_topical_evidence_is_not_complete():
    # Retrieval found a passage about the topic; it does not answer the question.
    answer = _answer(
        "How much free installation labor comes with an electric water heater?", WATER
    )
    outcome = _synthesize(
        answer,
        {
            "claims": [],
            "unanswered": ["The amount of free installation labor."],
            "requested_parts": [
                {"part": "Free installation labor amount", "status": "not_in_evidence"}
            ],
        },
        assess_sufficiency=True,
    )
    assert outcome == "abstained"
    assert answer.evidence_sufficiency == "insufficient"
    assert answer.status == "partial"
    assert [passage.id for passage in answer.passages] == ["P1"]


def test_topical_claims_without_a_supported_part_are_not_sufficient():
    answer = _answer("Does the company offer free water heater installation?", WATER)
    outcome = _synthesize(
        answer,
        {
            "claims": [_claim("P1", WATER)],
            "unanswered": [],
            "requested_parts": [
                {"part": "Whether installation is free", "status": "not_in_evidence"}
            ],
        },
        assess_sufficiency=True,
    )
    assert outcome == "written_with_gaps"
    assert answer.evidence_sufficiency == "unassessed"
    assert answer.status == "partial"
    assert answer.claims  # the cited claim is kept for the reader
    assert "Unanswered: Whether installation is free" in answer.notes


def test_partial_evidence_keeps_the_supported_claim():
    answer = _answer(
        "Which professionals does it serve, and what share of sales do they make?", PRO
    )
    outcome = _synthesize(
        answer,
        {
            "claims": [_claim("P1", PRO)],
            "unanswered": ["The share of sales from professional customers."],
            "requested_parts": [
                {
                    "part": "Professionals served",
                    "status": "supported",
                    "evidence_ids": ["P1"],
                },
                {
                    "part": "Share of sales from professionals",
                    "status": "not_in_evidence",
                },
            ],
        },
        assess_sufficiency=True,
    )
    assert outcome == "written_with_gaps"
    assert answer.evidence_sufficiency == "partial"
    assert answer.status == "partial"
    assert answer.claims[0].evidence_id == "P1"


def test_paraphrased_evidence_can_be_sufficient_without_shared_words():
    # The question shares no content word with the passage. Nothing in the
    # code path compares words, so a supported paraphrase completes the answer.
    question = "What kinds of tradespeople are among its clientele?"
    answer = _answer(question, PRO)
    assert not {"kinds", "tradespeople", "clientele"} & set(PRO.lower().split())
    seen = []
    outcome = _synthesize(
        answer,
        {
            "claims": [_claim("P1", PRO)],
            "unanswered": [],
            "requested_parts": [
                {
                    "part": "Kinds of tradespeople served",
                    "status": "supported",
                    "evidence_ids": ["P1"],
                }
            ],
        },
        seen,
        assess_sufficiency=True,
    )
    assert outcome == "written"
    assert answer.evidence_sufficiency == "sufficient"
    assert answer.status == "complete"
    assert answer.usage.prompt_version == SUFFICIENCY_PROMPT_VERSION
    assert "requested_parts" in seen[0]["system_instruction"]


def test_assessed_reply_without_parts_is_rejected():
    answer = _answer("What kinds of tradespeople does it serve?", PRO)
    outcome = _synthesize(
        answer,
        {"claims": [_claim("P1", PRO)], "unanswered": []},
        assess_sufficiency=True,
    )
    assert outcome == "invalid_format"
    assert answer.evidence_sufficiency == "unassessed"
    assert answer.status == "partial"


def test_default_synthesis_request_is_unchanged():
    answer = _answer("What kinds of tradespeople does it serve?", PRO)
    seen = []
    outcome = _synthesize(
        answer, {"claims": [_claim("P1", PRO)], "unanswered": []}, seen
    )
    assert outcome == "written"
    assert answer.usage.prompt_version == PROMPT_VERSION
    assert "requested_parts" not in seen[0]["system_instruction"]
    assert answer.evidence_sufficiency is None and answer.requested_parts is None


def _investigate(transport=None, **options):
    source = FixtureSecSource(INVESTOR_FILINGS)
    model = {}
    if transport is not None:
        model = dict(
            model=DEFAULT_MODEL,
            api_key="test-key",
            transport=transport,
            allow_gemini_with_fixtures=True,
            synthesize=True,
        )
    return investigate(
        "PG",
        PG_SEGMENTS,
        source,
        source.manifest.as_of,
        "offline",
        plan_override=rule_plan(PG_SEGMENTS),
        **model,
        **options,
    )


def _evidence(report):
    return [(p.id, p.url, p.text) for p in summary_evidence(report)[0]]


def test_offline_assessed_policy_keeps_evidence_but_not_completion():
    current = _investigate()
    assessed = _investigate(evidence_policy="assessed")
    assert current.status == "complete" and current.evidence_policy is None
    assert _evidence(assessed) == _evidence(current) != []
    assert assessed.status == "partial"
    assert assessed.evidence_sufficiency == "unassessed"
    assert [r.model_dump(exclude={"elapsed_ms"}) for r in assessed.results] == [
        r.model_dump(exclude={"elapsed_ms"}) for r in current.results
    ]


@pytest.mark.parametrize(
    ("label", "status"), [("sufficient", "complete"), ("insufficient", "partial")]
)
def test_assessed_workflow_completes_only_on_sufficient_evidence(label, status):
    pytest.importorskip("google.genai")
    current = _investigate()

    def handler(request):
        excerpts = json.loads(json.loads(request.content)["input"])["excerpts"]
        quote = excerpts[0]["text"][:80]
        parts = [{"part": "The five reportable segments", "status": "not_in_evidence"}]
        claims = []
        if label == "sufficient":
            parts = [
                {
                    "part": "The five reportable segments",
                    "status": "supported",
                    "evidence_ids": [excerpts[0]["id"]],
                }
            ]
            claims = [_claim(excerpts[0]["id"], quote)]
        return _reply({"claims": claims, "unanswered": [], "requested_parts": parts})

    report = _investigate(
        httpx.MockTransport(lambda request: handler(request).handle_request(request)),
        evidence_policy="assessed",
    )
    assert _evidence(report) == _evidence(current)
    assert report.synthesis.evidence_sufficiency == label
    assert report.evidence_sufficiency == label
    assert report.status == status


def test_live_protocol_refuses_without_explicit_approval():
    script = ROOT / "scripts" / "evaluate_sufficiency.py"
    for extra in ([], ["--approved"], ["--max-requests", "60"]):
        result = subprocess.run(
            [sys.executable, str(script), "--live", *extra],
            capture_output=True,
            text=True,
            env={**os.environ, "GEMINI_API_KEY": ""},
        )
        assert result.returncode == 2
        assert "--live needs --approved and --max-requests" in result.stderr


LIVE_RECORD = "evals/results/sufficiency-experiments/2026-12-09-sufficiency-live.json"


def test_live_sufficiency_record_is_preserved():
    # ADR 0011. Write a new record instead of editing this one.
    from malamo.retrieval_eval import _sha256

    assert _sha256(ROOT / LIVE_RECORD) == (
        "1518aae0c3c80ea4a6e66acdfa6af4d165f3adcf0accc33a04362649ec19f17d"
    )
    record = json.loads((ROOT / LIVE_RECORD).read_text(encoding="utf-8"))
    runs = [run for case in record["cases"] for run in case.get("runs", [])]
    assert record["live"] and len(runs) == 60
    assert all(run["evidence_ids"] for run in runs)
