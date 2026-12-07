import json
from datetime import date

import httpx
import pytest

from malamo.evidence import FilingAnswer, FilingPassage
from malamo.gemini import request_json
from malamo.synthesis import (
    DEFAULT_MODEL,
    MAX_OUTPUT_TOKENS,
    PROMPT_VERSION,
    SynthesisResponse,
    add_gemini_synthesis,
)

PASSAGE = "Operating cash flow increased by $17.6 billion. Demand increased for industrial pumps."


@pytest.fixture
def answer():
    return FilingAnswer(
        company_query="Example",
        question="What happened to operating cash flow?",
        as_of=date(2025, 11, 1),
        mode="live",
        status="complete",
        passages=[
            FilingPassage(
                id="P4",
                section="management_discussion",
                url="https://www.sec.gov/example#management-discussion",
                text=PASSAGE,
            )
        ],
    )


def _model_response(claims, unanswered=()):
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
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {"claims": claims, "unanswered": list(unanswered)}
                            ),
                        }
                    ],
                }
            ],
            "usage": {
                "total_input_tokens": 160,
                "total_output_tokens": 48,
                "total_thought_tokens": 6,
                "total_tokens": 214,
            },
        },
    )


def test_structured_sdk_request_returns_verified_claim(answer):
    pytest.importorskip("google.genai")
    calls = []

    def handler(request):
        calls.append(request)
        assert request.url.path == "/v1/interactions"
        assert request.url.host == "generativelanguage.googleapis.com"
        request_body = json.loads(request.content)
        assert request_body["model"] == DEFAULT_MODEL
        assert request_body["store"] is False
        assert "The app supplies that label" in request_body["system_instruction"]
        assert (
            request_body["generation_config"]["max_output_tokens"] == MAX_OUTPUT_TOKENS
        )
        assert request_body["response_format"]["mime_type"] == "application/json"
        assert json.loads(request_body["input"])["excerpts"] == [
            {"id": "P4", "text": PASSAGE}
        ]
        assert "tools" not in request_body
        return _model_response(
            [
                {
                    "text": "Operating cash flow grew by $17.6 billion.",
                    "evidence_id": "P4",
                    "quote": "Operating cash flow increased by $17.6 billion.",
                }
            ]
        )

    add_gemini_synthesis(
        answer, "test-key", DEFAULT_MODEL, transport=httpx.MockTransport(handler)
    )
    assert len(calls) == 1
    assert answer.synthesis == "gemini"
    assert answer.claims[0].evidence_id == "P4"
    assert answer.usage.prompt_version == PROMPT_VERSION
    assert answer.usage.total_tokens == 214


def test_custom_timeout_reaches_the_gemini_transport():
    pytest.importorskip("google.genai")
    timeouts = []

    def handler(request):
        timeouts.append(request.extensions["timeout"]["read"])
        return _model_response([])

    request_json(
        "test-key",
        DEFAULT_MODEL,
        instructions="Return an empty answer.",
        payload={},
        schema=SynthesisResponse,
        prompt_version=PROMPT_VERSION,
        max_output_tokens=MAX_OUTPUT_TOKENS,
        transport=httpx.MockTransport(handler),
        timeout_seconds=20,
    )

    assert timeouts == [20]


def test_summary_preserves_supported_claim_and_marks_open_part_partial(answer):
    pytest.importorskip("google.genai")
    claims = [
        {
            "text": "Operating cash flow grew by $17.6 billion.",
            "evidence_id": "P4",
            "quote": "Operating cash flow increased by $17.6 billion.",
        }
    ]
    gap = "The excerpts do not identify the cause of the cash flow increase."
    transport = httpx.MockTransport(lambda _: _model_response(claims, [gap]))
    outcome = add_gemini_synthesis(
        answer, "test-key", DEFAULT_MODEL, transport=transport
    )
    assert outcome == "written_with_gaps"
    assert answer.status == "partial"
    assert answer.claims[0].evidence_id == "P4"
    assert answer.notes == [f"Unanswered: {gap}"]


def test_complete_contiguous_support_can_exceed_the_previous_length_limits(answer):
    pytest.importorskip("google.genai")
    quote = (
        "Cash receipts improved across the enterprise software portfolio as customers renewed subscription "
        "agreements, expanded deployments to additional teams, and purchased more support and analytics. "
        "New customers also adopted products in larger numbers as the company expanded sales coverage "
        "and improved integration with common enterprise applications. The filing also attributes better "
        "customer retention to improved onboarding and support after implementation."
    )
    text = (
        "Renewals, wider deployments, and purchases of support and analytics helped increase cash receipts. "
        "The company also reported more new customers after expanding sales coverage and improving integrations, "
        "with better onboarding and support after implementation helping the company retain customers across the enterprise software portfolio."
    )
    assert len(quote) > 400 and len(text) > 300
    answer.passages[0].text = quote
    transport = httpx.MockTransport(
        lambda _: _model_response([{"text": text, "evidence_id": "P4", "quote": quote}])
    )

    assert (
        add_gemini_synthesis(answer, "test-key", DEFAULT_MODEL, transport=transport)
        == "written"
    )
    assert answer.claims[0].quote == quote


@pytest.mark.parametrize(
    ("claim_text", "evidence_id", "quote", "reason"),
    [
        (
            "Operating cash flow went up.",
            "P5",
            "Operating cash flow increased",
            "unknown excerpt",
        ),
        (
            "Operating cash flow went up.",
            "P4",
            "The filing supports this answer.",
            "did not match",
        ),
        (
            "Operating cash flow rose by $17.6 million.",
            "P4",
            "Operating cash flow increased by $17.6 billion.",
            "number or date was absent",
        ),
        (
            "In its fiscal 2023 10-K, operating cash flow grew by $17.6 billion.",
            "P4",
            "Operating cash flow increased by $17.6 billion.",
            "number or date was absent",
        ),
    ],
)
def test_unsupported_claim_uses_excerpts(
    answer, claim_text, evidence_id, quote, reason
):
    pytest.importorskip("google.genai")
    transport = httpx.MockTransport(
        lambda _: _model_response(
            [{"text": claim_text, "evidence_id": evidence_id, "quote": quote}]
        )
    )

    outcome = add_gemini_synthesis(
        answer, "test-key", DEFAULT_MODEL, transport=transport
    )

    assert outcome == "invalid_citations"
    assert answer.synthesis == "excerpts"
    assert answer.claims == []
    assert answer.passages[0].text == PASSAGE
    assert "verifiable citations" in answer.notes[0]
    assert reason in answer.notes[0]
    assert claim_text not in answer.notes[0]


def test_quota_error_does_not_retry_or_expose_provider_error(answer):
    pytest.importorskip("google.genai")
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(
            429, json={"error": {"message": "sensitive provider detail", "code": 429}}
        )

    add_gemini_synthesis(
        answer,
        "test-key",
        DEFAULT_MODEL,
        transport=httpx.MockTransport(handler),
        retry_on_503=True,
    )

    assert len(calls) == 1
    assert answer.request_attempts == 1
    assert answer.synthesis == "excerpts"
    assert answer.notes == ["Gemini request failed (HTTP 429). Showing SEC excerpts."]


def test_persistent_unavailability_stops_after_one_retry(answer, monkeypatch):
    pytest.importorskip("google.genai")
    calls = []
    delays = []
    monkeypatch.setattr("malamo.gemini.sleep", delays.append)

    def handler(request):
        calls.append(request)
        return httpx.Response(
            503, json={"error": {"message": "provider detail", "code": 503}}
        )

    outcome = add_gemini_synthesis(
        answer,
        "test-key",
        DEFAULT_MODEL,
        transport=httpx.MockTransport(handler),
        retry_on_503=True,
    )
    assert outcome == "provider_error"
    assert len(calls) == answer.request_attempts == 2
    assert delays == [1.0]
    assert answer.status == "partial"
    assert answer.passages[0].text == PASSAGE
    assert answer.notes == ["Gemini request failed (HTTP 503). Showing SEC excerpts."]


def test_empty_claims_record_an_abstention(answer):
    pytest.importorskip("google.genai")
    outcome = add_gemini_synthesis(
        answer,
        "test-key",
        DEFAULT_MODEL,
        transport=httpx.MockTransport(lambda _: _model_response([])),
    )
    assert outcome == "abstained"
    assert answer.synthesis == "excerpts" and answer.claims == []
    assert answer.usage.total_tokens == 214
    assert "insufficient evidence" in answer.notes[0]


def test_invalid_answer_format_is_distinct_from_invalid_citations(answer):
    pytest.importorskip("google.genai")
    outcome = add_gemini_synthesis(
        answer,
        "test-key",
        DEFAULT_MODEL,
        transport=httpx.MockTransport(
            lambda _: _model_response({"text": "Missing claims array."})
        ),
    )
    assert outcome == "invalid_format"
    assert answer.synthesis == "excerpts" and answer.claims == []


def test_missing_evidence_skips_the_model_call(answer, monkeypatch):
    def unexpected_request(*args, **kwargs):
        pytest.fail("No synthesis request should be sent without filing excerpts.")

    answer.passages = []
    monkeypatch.setattr("malamo.synthesis.request_json", unexpected_request)
    assert add_gemini_synthesis(answer, "test-key", DEFAULT_MODEL) == "no_evidence"
    assert answer.usage is None and answer.claims == []


def test_missing_key_preserves_excerpts(answer):
    add_gemini_synthesis(answer, "", DEFAULT_MODEL)

    assert answer.synthesis == "excerpts"
    assert answer.usage is None
    assert "Set GEMINI_API_KEY" in answer.notes[0]
