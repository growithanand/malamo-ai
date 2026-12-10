"""Follow-up questions run the adaptive investigation on their own merits.

A follow-up keeps the company, filing cutoff and the earlier question with its
validated findings as background. Gemini (scripted here) chooses the tools for
each new question, whatever the earlier report used, and every finding must
still cite evidence gathered in its own run.
"""

import json
from contextlib import nullcontext

import pytest
from agent_mocks import SEC_FIXTURES, CountingSource, Policy, evidence
from starlette.testclient import TestClient

from malamo import web
from malamo.evidence import Investigation
from malamo.gemini import request_json
from malamo.report import render_investigation

pytest.importorskip("google.genai")

BUSINESS = "What does Microsoft do, and how does it make money?"
MARGIN = (
    "how company's operating margin or free cash flow evolved between two recent "
    "fiscal years"
)
CASH = "Why did cash flow change?"
SEGMENTS = "Productivity and Business Processes, Intelligent Cloud, and More Personal Computing"


def parts(payload):
    return [
        {"part": r["text"], "status": "answered", "requirement_id": r["requirement_id"]}
        for r in payload["requirements"]
    ]


def requirement_ids(payload):
    return [r["requirement_id"] for r in payload["requirements"]]


def finish(payload, findings):
    return {
        "action": "finish",
        "purpose": "The evidence answers the question.",
        "findings": [
            {**finding, "requirement_ids": requirement_ids(payload)}
            for finding in findings
        ],
        "parts": parts(payload),
    }


def ids(payload):
    return {e["id"] for e in payload["evidence"]}


def searched(payload):
    return any(r["action"] == "filing_search" for r in payload["recent_outcomes"])


def analyst(payload, turn):
    """Choose tools from the objective alone, as a model would."""
    objective = payload["objective"]
    if objective == BUSINESS:
        passage = next(
            (p for p in evidence(payload, "filing_passage") if SEGMENTS in p["text"]),
            None,
        )
        if passage is None and not searched(payload):
            return {
                "action": "filing_search",
                "purpose": "Read how the 10-K describes the business.",
                "query": "business segments products and services",
                "fiscal_year": 2025,
                "sections": ["business"],
            }
        return finish(
            payload,
            [
                {
                    "kind": "filing_statement",
                    "part": "business",
                    "text": f"Microsoft reports three segments: {SEGMENTS}.",
                    "evidence_ids": [passage["id"]],
                    "quote": SEGMENTS,
                }
            ],
        )
    if objective == MARGIN:
        if "calc:operating_margin:2025-06-30" not in ids(payload):
            return {
                "action": "annual_financials",
                "purpose": "Get operating margin and free cash flow for two years.",
                "fiscal_years": [2024, 2025],
                "metrics": ["operating_margin", "free_cash_flow"],
            }
        return finish(
            payload,
            [
                {
                    "kind": "calculation",
                    "part": "operating margin",
                    "text": "Operating margin was 44.6% in fiscal 2024 and 45.6% "
                    "in fiscal 2025.",
                    "evidence_ids": [
                        "calc:operating_margin:2024-06-30",
                        "calc:operating_margin:2025-06-30",
                    ],
                },
                {
                    "kind": "calculation",
                    "part": "free cash flow",
                    "text": "Free cash flow fell by $2.46 billion from fiscal 2024 "
                    "to fiscal 2025.",
                    "evidence_ids": [
                        "calc:change:free_cash_flow:2024-06-30:2025-06-30"
                    ],
                },
            ],
        )
    if objective == CASH:
        change = "calc:change:operating_cash_flow:2024-06-30:2025-06-30"
        if change not in ids(payload):
            return {
                "action": "annual_financials",
                "purpose": "Measure the change in operating cash flow.",
                "fiscal_years": [2024, 2025],
                "metrics": ["operating_cash_flow"],
            }
        passage = next(
            (
                p
                for p in evidence(payload, "filing_passage")
                if "Cash from operations increased" in p["text"]
            ),
            None,
        )
        if passage is None and not searched(payload):
            return {
                "action": "filing_search",
                "purpose": "Find management's explanation of the cash flow change.",
                "query": "cash from operations increased",
                "fiscal_year": 2025,
                "sections": ["management_discussion"],
            }
        return finish(
            payload,
            [
                {
                    "kind": "calculation",
                    "part": "cash flow change",
                    "text": "Operating cash flow rose by $17.6 billion from fiscal "
                    "2024 to fiscal 2025.",
                    "evidence_ids": [change],
                },
                {
                    "kind": "management_explanation",
                    "part": "cash flow change",
                    "text": "Management reports that cash from operations increased "
                    "$17.6 billion.",
                    "evidence_ids": [passage["id"]],
                    "quote": "Cash from operations increased $17.6 billion",
                },
            ],
        )
    raise AssertionError(f"unexpected objective {objective!r}")


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(web, "_gemini_configured", lambda: True)
    source = CountingSource(SEC_FIXTURES)
    monkeypatch.setattr(web, "open_source", lambda mode, path: nullcontext(source))
    policy = Policy(analyst)
    transport = policy.transport()
    monkeypatch.setattr(
        "malamo.agent.request_json",
        lambda *a, **k: request_json(*a, **{**k, "transport": transport}),
    )
    with TestClient(
        web.create_app(SEC_FIXTURES, tmp_path / "history.sqlite"),
        base_url="http://127.0.0.1",
    ) as client:
        yield client, policy


def investigate(client, question, follow_up=None):
    request = {
        "workflow": "investigate",
        "company": "MSFT",
        "cik": 789019,
        "question": question,
        "mode": "live",
        "as_of": "2025-11-01",
    }
    if follow_up:
        request["follow_up"] = follow_up
    events = [
        json.loads(line)
        for line in client.post("/api/research", json=request).iter_lines()
    ]
    result = events[-1]
    assert result["type"] == "result", result
    return Investigation.model_validate(result["report"])


def follow_up_of(report):
    return {
        "question": report.question,
        "findings": [finding.text for finding in report.agent.findings],
    }


def tools(report):
    return [action.tool for action in report.agent.actions]


def test_follow_ups_move_between_filing_financial_and_management_research(app):
    client, policy = app

    business = investigate(client, BUSINESS)
    assert tools(business) == ["filing_search"]
    assert [f.kind for f in business.agent.findings] == ["filing_statement"]
    assert business.agent.earlier_research is None

    # The reported failure: a quantitative follow-up to a qualitative report.
    turns = len(policy.turns)
    margin = investigate(client, MARGIN, follow_up_of(business))
    first_turn = policy.turns[turns]
    assert first_turn["objective"] == MARGIN
    assert first_turn["earlier_research"] == follow_up_of(business)
    assert "annual_financials" in first_turn["scope"]["tools"]
    # Requirements come from the new question alone.
    assert [r["text"] for r in first_turn["requirements"]] == [
        "Operating margin for the periods in question",
        "Free cash flow for the periods in question",
    ]
    assert margin.planner == "agent"
    assert tools(margin) == ["annual_financials"]
    assert not margin.agent.rejected_findings, margin.agent.rejected_findings
    assert [f.kind for f in margin.agent.findings] == ["calculation", "calculation"]
    assert margin.status == "complete" and not margin.agent.rejected_findings
    assert margin.agent.earlier_research.question == BUSINESS

    cash = investigate(client, CASH, follow_up_of(margin))
    assert tools(cash) == ["annual_financials", "filing_search"]
    assert [f.kind for f in cash.agent.findings] == [
        "calculation",
        "management_explanation",
    ]
    # Both findings are valid, but the quote reports the change without giving
    # a cause, so the "why" stays unanswered rather than being overstated.
    assert not cash.agent.rejected_findings
    assert [(p.requirement_id, p.status) for p in cash.agent.parts] == [
        ("R1", "unknown")
    ]
    assert cash.status == "partial"
    assert cash.agent.earlier_research.question == MARGIN
    assert "**Follow-up to** how company's operating margin" in render_investigation(
        cash
    )


def test_earlier_findings_are_context_not_evidence(app, monkeypatch):
    client, policy = app

    def restate_earlier(payload, turn):
        earlier = payload["earlier_research"]["findings"][0]
        return finish(
            payload,
            [
                {
                    "kind": "reported_fact",
                    "part": "earlier",
                    "text": earlier,
                    "evidence_ids": ["earlier:1"],
                }
            ],
        )

    policy.decide = restate_earlier
    earlier = {
        "question": BUSINESS,
        "findings": [f"Microsoft reports three segments: {SEGMENTS}."],
    }
    report = investigate(client, MARGIN, earlier)
    assert report.agent.findings == []
    assert report.agent.rejected_findings
    markdown = render_investigation(report)
    assert "**No supported findings**" in markdown


def test_follow_up_context_is_only_accepted_by_investigations(app):
    client, _ = app
    response = client.post(
        "/api/research",
        json={
            "workflow": "ask",
            "company": "MSFT",
            "cik": 789019,
            "question": MARGIN,
            "mode": "live",
            "follow_up": {"question": BUSINESS, "findings": []},
        },
    )
    assert response.status_code == 422
    assert "only used by investigations" in response.json()["message"]
