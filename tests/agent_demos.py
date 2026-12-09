"""Four scripted, fixture-backed demonstrations of the adaptive runner.

These are tests of orchestration and validation, not of model quality. Each
scripted policy reads the observations it is sent (evidence values, tool
outcomes, passage text) and never branches on the turn number. Real Gemini
tool choice, answer quality, abstention quality, latency and cost are left
for a separately approved evaluation.
"""

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from agent_mocks import (
    INVESTOR_FILINGS,
    PG_QUESTION,
    ROOT,
    SEC_FIXTURES,
    CountingSource,
    Policy,
    evidence,
    pg_policy,
)

from malamo.agent import start_run
from malamo.agent_export import RunExport, export_run
from malamo.agent_store import RunStore

UNSEEN_FILINGS = ROOT / "evals" / "fixtures" / "unseen-filings"
AS_OF = date(2025, 11, 1)
KO_QUESTION = "Why did Coca-Cola's operating cash flow fall in 2024?"
MSFT_CAPEX_REASON = (
    "What did Microsoft's management say drove the increase in cash capital "
    "expenditure in fiscal 2025?"
)
_DRIVER = re.compile(
    r"This (?:decrease|increase) was primarily driven by .+?(?=, |\. )"
)


def _requirement_parts(payload, answered):
    return [
        {
            "part": r["text"],
            "requirement_id": r["requirement_id"],
            "status": "answered" if r["requirement_id"] in answered else "unknown",
        }
        for r in payload["requirements"]
    ]


def _change(payload, metric):
    return next(
        (e for e in payload["evidence"] if e.get("metric") == f"change_in_{metric}"),
        None,
    )


def _tried(payload, tool, outcome=None):
    return any(
        r["action"] == tool and (outcome is None or r["outcome"] == outcome)
        for r in payload["recent_outcomes"]
    )


def _ko_final(payload):
    findings, answered = [], set()
    change = _change(payload, "operating_cash_flow")
    if change is not None:
        value = int(change["value"])
        verb = "fell" if value < 0 else "rose"
        findings.append(
            {
                "kind": "calculation",
                "part": "operating cash flow change",
                "text": f"Operating cash flow {verb} by ${abs(value) / 1e9:.3f} billion "
                "from fiscal 2023 to fiscal 2024.",
                "evidence_ids": [change["id"]],
                "requirement_ids": ["R1"],
            }
        )
        answered.add("R1")
    for passage in evidence(payload, "filing_passage"):
        match = _DRIVER.search(passage["text"])
        if match:
            findings.append(
                {
                    "kind": "management_explanation",
                    "part": "management's explanation",
                    "text": "Management attributes the decline primarily to the "
                    "$6.0 billion IRS Tax Litigation Deposit.",
                    "evidence_ids": [passage["id"]],
                    "quote": match[0],
                    "requirement_ids": ["R2"],
                }
            )
            answered.add("R2")
            break
    unknowns = [
        r["text"]
        for r in payload["requirements"]
        if r["requirement_id"] not in answered
    ]
    if not findings:
        return {
            "action": "abstain",
            "purpose": "Neither the figures nor management's explanation were found.",
            "unknowns": unknowns,
        }
    return {
        "action": "finish",
        "purpose": "Report what the committed evidence supports.",
        "findings": findings,
        "parts": _requirement_parts(payload, answered),
        "unknowns": unknowns,
    }


def ko_policy(follow_up: bool = True):
    """Evidence recovery and changed direction for Coca-Cola's 2024 decline.

    With the figures in hand and the explanation still unsupported, it
    searches management's discussion using the direction it observed. When
    Company Facts is unavailable it instead looks for management's own
    statement of the figures. The control (follow_up=False) stops after the
    figures.
    """

    def decide(payload, turn):
        if payload["budget"]["finalize_only"]:
            return _ko_final(payload)
        change = _change(payload, "operating_cash_flow")
        explained = any(
            _DRIVER.search(p["text"]) for p in evidence(payload, "filing_passage")
        )
        if change is None and not _tried(payload, "annual_financials"):
            return {
                "action": "annual_financials",
                "purpose": "Get the operating cash flow change for 2023 and 2024.",
                "fiscal_years": [2023, 2024],
                "metrics": ["operating_cash_flow"],
            }
        if not follow_up or explained or _tried(payload, "filing_search"):
            return _ko_final(payload)
        if change is not None:
            direction = "decreased" if int(change["value"]) < 0 else "increased"
            return {
                "action": "filing_search",
                "purpose": f"Operating cash flow {direction}; management's "
                "explanation is still unsupported.",
                "query": f"net cash provided by operating activities {direction}",
                "fiscal_year": 2024,
                "sections": ["management_discussion"],
            }
        return {
            "action": "filing_search",
            "purpose": "Company Facts was unavailable; look for management's own "
            "statement of the operating cash flow change.",
            "query": "net cash provided by operating activities for the years ended",
            "fiscal_year": 2024,
            "sections": ["management_discussion"],
        }

    return decide


def msft_capex_reason_policy(payload, turn):
    """Look once for management's capex explanation; stop without a lead."""
    change = _change(payload, "capital_expenditure")
    if change is None and not _tried(payload, "annual_financials"):
        return {
            "action": "annual_financials",
            "purpose": "Get the cash capital expenditure change.",
            "fiscal_years": [2024, 2025],
            "metrics": ["capital_expenditure"],
        }
    lead = any(
        re.search(r"capital expenditure", p["text"], re.I)
        and re.search(r"driven by|due to|primarily", p["text"], re.I)
        for p in evidence(payload, "filing_passage")
    )
    if not lead and not _tried(payload, "filing_search") and change is not None:
        return {
            "action": "filing_search",
            "purpose": "Capex rose; look for management's explanation.",
            "query": "capital expenditures property and equipment cash used",
            "fiscal_year": 2025,
            "sections": ["management_discussion"],
        }
    findings, answered = [], set()
    if change is not None:
        value = int(change["value"])
        findings.append(
            {
                "kind": "calculation",
                "part": "capex change",
                "text": f"Cash capital expenditure rose by ${value / 1e9:.1f} billion "
                "from fiscal 2024 to fiscal 2025.",
                "evidence_ids": [change["id"]],
                "requirement_ids": ["R1"],
            }
        )
        answered.add("R1")
    return {
        "action": "finish",
        "purpose": "The search found no explanation; report the gap.",
        "findings": findings,
        "parts": _requirement_parts(payload, answered),
        "unknowns": [
            "The retrieved 10-K text does not state what drove the capex increase."
        ],
    }


@dataclass
class Demo:
    name: str
    company: str
    question: str
    fixtures: Path
    decide: object
    fail: frozenset[str] = frozenset()
    note: str = ""


DEMOS = {
    "evidence-recovery": Demo(
        "evidence-recovery",
        "KO",
        KO_QUESTION,
        UNSEEN_FILINGS,
        ko_policy(),
        note="The figures leave management's explanation unsupported; a targeted "
        "search finds and quotes it.",
    ),
    "evidence-recovery-control": Demo(
        "evidence-recovery-control",
        "KO",
        KO_QUESTION,
        UNSEEN_FILINGS,
        ko_policy(follow_up=False),
        note="Paired control: the same policy stops after the figures.",
    ),
    "changed-direction-figures-unavailable": Demo(
        "changed-direction-figures-unavailable",
        "KO",
        KO_QUESTION,
        UNSEEN_FILINGS,
        ko_policy(),
        fail=frozenset({"companyfacts"}),
        note="Same objective and policy as evidence-recovery, but Company Facts "
        "returns HTTP 503, so the next query changes.",
    ),
    "early-stop": Demo(
        "early-stop",
        "PG",
        PG_QUESTION,
        INVESTOR_FILINGS,
        pg_policy,
        note="One search returns the cited segment list.",
    ),
    "honest-unresolved": Demo(
        "honest-unresolved",
        "MSFT",
        MSFT_CAPEX_REASON,
        SEC_FIXTURES,
        msft_capex_reason_policy,
        note="The capex increase is verified; the explanation is not in the "
        "bundled 10-K text, so it stays unresolved.",
    ),
}


def run_demo(name: str, store: RunStore, run_id: str | None = None):
    demo = DEMOS[name]
    policy = Policy(demo.decide)
    source = CountingSource(demo.fixtures, fail=set(demo.fail))
    report = start_run(
        store,
        demo.company,
        demo.question,
        source,
        AS_OF,
        "live",
        api_key="scripted",
        transport=policy.transport(),
        run_id=run_id,
        case_id=f"demo-{name}",
        sleep=lambda seconds: None,
    )
    exported: RunExport = export_run(
        store,
        report.agent.run_id,
        injected_faults=[f"SEC HTTP 503 for {', '.join(sorted(demo.fail))}"]
        if demo.fail
        else [],
    )
    return report, policy, source, exported
