"""Mocked Gemini policies and SEC sources for adaptive-run tests.

Every Gemini reply goes through the real request_json and google-genai client
with an httpx mock transport, so request shape, usage parsing and error
handling are exercised. The policies are scripted: they show how the runner
reacts to replies, not how well a real model chooses.
"""

import json
import re
from pathlib import Path

import httpx

from malamo.gemini import DEFAULT_MODEL
from malamo.sec import FixtureSecSource, SecError

ROOT = Path(__file__).resolve().parents[1]
SEC_FIXTURES = ROOT / "tests" / "fixtures" / "sec"
INVESTOR_FILINGS = ROOT / "evals" / "fixtures" / "investor-filings"
AS_OF = "2025-11-01"
MSFT_QUESTION = (
    "Did Microsoft's growth in earnings from fiscal 2024 to fiscal 2025 translate "
    "into stronger cash generation, and how did cash capital expenditure affect "
    "free cash flow?"
)
PG_QUESTION = (
    "What are Procter & Gamble's five reportable segments, according to its "
    "fiscal 2025 10-K?"
)


def reply(output, *, status=200, input_tokens=400, output_tokens=60, thoughts=20):
    if status != 200:
        return httpx.Response(status, json={"error": {"code": status}})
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
                    "content": [
                        {
                            "type": "text",
                            "text": output
                            if isinstance(output, str)
                            else json.dumps(output),
                        }
                    ],
                }
            ],
            "usage": {
                "total_input_tokens": input_tokens,
                "total_output_tokens": output_tokens,
                "total_thought_tokens": thoughts,
                "total_tokens": input_tokens + output_tokens + thoughts,
            },
        },
    )


class Policy:
    """Serve scripted next actions; record every turn payload Gemini received."""

    def __init__(self, decide):
        self.decide = decide
        self.turns: list[dict] = []
        self.requests: list[httpx.Request] = []

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            payload = json.loads(body["input"])
            self.requests.append(request)
            self.turns.append(payload)
            result = self.decide(payload, len(self.turns))
            if isinstance(result, httpx.Response):
                return result
            if isinstance(result, Exception):
                raise result
            return reply(result)

        return httpx.MockTransport(handler)


def evidence(payload, kind=None):
    return [e for e in payload["evidence"] if kind is None or e["kind"] == kind]


def value(payload, evidence_id):
    return next(int(e["value"]) for e in payload["evidence"] if e["id"] == evidence_id)


def change_id(metric, earlier="2024-06-30", later="2025-06-30"):
    return f"calc:change:{metric}:{earlier}:{later}"


class CountingSource:
    """Wrap a fixture source and count document reads (upstream work)."""

    def __init__(self, directory: Path, fail: set[str] | None = None):
        self.inner = FixtureSecSource(directory)
        self.manifest = self.inner.manifest
        self.reads: list[str] = []
        self.fail = fail or set()

    def _check(self, url):
        self.reads.append(url)
        if any(part in url for part in self.fail):
            raise SecError(f"SEC returned HTTP 503 for {url}.")

    def get(self, url):
        self._check(url)
        return self.inner.get(url)

    def get_raw(self, url):
        self._check(url)
        return self.inner.get_raw(url)


def msft_policy(payload, turn):
    """A policy that reads results: it pursues capex commentary only when the
    application-computed capex increase exceeds the operating cash flow
    increase, and stops early when the financial figures are unavailable."""
    ids = {e["id"] for e in payload["evidence"]}
    passages = evidence(payload, "filing_passage")
    if payload["budget"]["finalize_only"] or turn >= 4:
        return msft_final(payload)
    if not ids:
        if payload["recent_outcomes"]:
            return {
                "action": "abstain",
                "purpose": "The annual figures needed for the comparison are unavailable.",
                "unknowns": ["Annual cash flow and capex figures"],
                "parts": [{"part": "cash generation", "status": "unknown"}],
            }
        return {
            "action": "annual_financials",
            "purpose": "Get annual earnings, cash flow and capex for both years.",
            "fiscal_years": [2024, 2025],
            "metrics": [
                "net_income",
                "operating_cash_flow",
                "capital_expenditure",
                "free_cash_flow",
            ],
        }
    capex = value(payload, change_id("capital_expenditure"))
    ocf = value(payload, change_id("operating_cash_flow"))
    if not passages and capex > ocf:
        searched = [
            r for r in payload["recent_outcomes"] if r["action"] == "filing_search"
        ]
        if not searched:
            return {
                "action": "filing_search",
                "purpose": "Capex rose more than operating cash flow; look for management's explanation of capital spending.",
                "query": "capital expenditures property and equipment cash used",
                "fiscal_year": 2025,
                "sections": ["management_discussion"],
                "unresolved_parts": ["Management's explanation of the capex increase"],
            }
        gap = payload["open_gaps"][-1]["id"]
        return {
            "action": "filing_search",
            "purpose": "The capex search found nothing; check how management describes operating cash flow.",
            "gap_id": gap,
            "query": "cash from operations increased",
            "fiscal_year": 2025,
        }
    return msft_final(payload)


def msft_final(payload):
    passages = evidence(payload, "filing_passage")
    findings = [
        {
            "kind": "calculation",
            "part": "earnings growth",
            "text": "Net income rose by $13.7 billion from fiscal 2024 to fiscal 2025.",
            "evidence_ids": [change_id("net_income")],
        },
        {
            "kind": "calculation",
            "part": "cash generation",
            "text": "Operating cash flow rose by $17.6 billion over the same period.",
            "evidence_ids": [change_id("operating_cash_flow")],
        },
        {
            "kind": "calculation",
            "part": "capex and free cash flow",
            "text": "Cash capital expenditure rose by $20.1 billion and free cash flow fell by $2.5 billion.",
            "evidence_ids": [
                change_id("capital_expenditure"),
                change_id("free_cash_flow"),
            ],
        },
        {
            "kind": "interpretation",
            "part": "capex and free cash flow",
            "text": "Higher earnings did translate into stronger operating cash flow, but capex rose by more than operating cash flow, so free cash flow declined.",
            "evidence_ids": [
                change_id("operating_cash_flow"),
                change_id("capital_expenditure"),
                change_id("free_cash_flow"),
            ],
        },
    ]
    for passage in passages:
        if "Cash from operations increased" in passage["text"]:
            findings.append(
                {
                    "kind": "management_explanation",
                    "part": "cash generation",
                    "text": "Management reports that cash from operations increased $17.6 billion.",
                    "evidence_ids": [passage["id"]],
                    "quote": "Cash from operations increased $17.6 billion",
                }
            )
    return {
        "action": "finish",
        "purpose": "The figures and filing evidence answer each part.",
        "findings": findings,
        "parts": [
            {"part": "earnings growth", "status": "answered"},
            {"part": "cash generation", "status": "answered"},
            {"part": "capex and free cash flow", "status": "answered"},
        ],
        "limitations": [
            "The retrieved filing text does not explain the capex increase, and two "
            "annual periods do not establish the broader financial position."
        ],
    }


_SEGMENT_LIST = re.compile(r"five reportable segments[^:]*:\s*(?P<names>[^.]+)\.")


def pg_policy(payload, turn):
    """Search once for the segment list; finish when a passage names them."""
    for passage in evidence(payload, "filing_passage"):
        match = _SEGMENT_LIST.search(passage["text"])
        if match:
            names = match["names"].strip()
            return {
                "action": "finish",
                "purpose": "A filing passage names the five reportable segments.",
                "findings": [
                    {
                        "kind": "management_explanation",
                        "part": "reportable segments",
                        "text": f"Procter & Gamble reports five segments: {names}.",
                        "evidence_ids": [passage["id"]],
                        "quote": match[0],
                        "requirement_ids": ["R1"],
                    }
                ],
                "parts": [
                    {
                        "part": "reportable segments",
                        "status": "answered",
                        "requirement_id": "R1",
                    }
                ],
            }
    return {
        "action": "filing_search",
        "purpose": "Find the passage that lists the reportable segments.",
        "query": "five reportable segments",
        "fiscal_year": 2025,
    }
