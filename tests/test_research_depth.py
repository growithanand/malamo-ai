"""Research reports can state verified percentage changes, margins and a
validated summary.

The Foxx Development Holdings investigation of December 10, 2026 lost its
only analytical finding: Gemini correctly cited Python's revenue growth
calculation, but no phrasing of a percentage change could bind to it, so the
finding was removed and the answered question was reported as partial. The
evidence below is that run's, value for value.
"""

from datetime import date
from decimal import Decimal

import pytest
from agent_mocks import SEC_FIXTURES, CountingSource, Policy

from malamo.agent import start_run
from malamo.agent_claims import (
    FindingDraft,
    accept,
    bind_text,
    claim_of,
    finding_issue,
    follow_ups,
    summary_issue,
)
from malamo.agent_requirements import DirectoryEntry
from malamo.agent_store import RunStore
from malamo.agent_tools import RunScope, ScopedFiling
from malamo.evidence import EvidenceRecord, Issuer, MetricChange

ACCESSION = "0001213900-26-104028"
FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK0002013807.json"
EARLIER = f"fact:{ACCESSION}:revenue:2025-06-30"
LATER = f"fact:{ACCESSION}:revenue:2026-06-30"
GROWTH = "calc:revenue_growth:2026-06-30"
CHANGE = "calc:change:revenue:2025-06-30:2026-06-30"
SCOPE = RunScope(
    issuer=Issuer(ticker="FOXX", cik=2013807, name="Foxx Development Holdings Inc."),
    as_of=date(2026, 12, 10),
    mode="live",
    filings=[
        ScopedFiling(
            accession=ACCESSION,
            form="10-K",
            filed_on=date(2026, 9, 29),
            period_end=date(2026, 6, 30),
            url="https://www.sec.gov/Archives/edgar/data/2013807/",
        )
    ],
)


def fact(record_id, start, end, year, value):
    return EvidenceRecord(
        id=record_id,
        kind="reported_fact",
        action_id="A1",
        issuer_cik=2013807,
        accession=ACCESSION,
        form="10-K",
        period_start=start,
        period_end=end,
        fiscal_year=year,
        metric="revenue",
        unit="USD",
        value=value,
        source_url=FACTS,
    )


EVIDENCE = {
    EARLIER: fact(EARLIER, date(2024, 7, 1), date(2025, 6, 30), 2025, 65919166),
    LATER: fact(LATER, date(2025, 7, 1), date(2026, 6, 30), 2026, 52584432),
    GROWTH: EvidenceRecord(
        id=GROWTH,
        kind="calculation",
        action_id="A1",
        issuer_cik=2013807,
        period_start=date(2025, 7, 1),
        period_end=date(2026, 6, 30),
        fiscal_year=2026,
        metric="revenue_growth",
        unit="percent",
        value=Decimal("-20.2289"),
        formula="(revenue - prior fiscal year revenue) / prior fiscal year revenue * 100",
        inputs=[LATER, EARLIER],
    ),
    CHANGE: EvidenceRecord(
        id=CHANGE,
        kind="calculation",
        action_id="A1",
        issuer_cik=2013807,
        period_start=date(2025, 6, 30),
        period_end=date(2026, 6, 30),
        fiscal_year=2026,
        metric="change_in_revenue",
        unit="USD",
        value=-13334734,
        inputs=[EARLIER, LATER],
    ),
}
CLAIMS = [c for r in EVIDENCE.values() if (c := claim_of(r, EVIDENCE)) is not None]


def test_the_removed_foxx_finding_is_now_accepted_and_rendered_once():
    # Gemini's exact wording from the run.
    draft = FindingDraft(
        kind="calculation",
        text="Total revenue decreased by $13,334,734 (-20.2289%) from fiscal year "
        "2025 to fiscal year 2026.",
        part="Revenue for the periods in question",
        evidence_ids=[CHANGE, GROWTH],
        requirement_ids=["R1"],
    )
    assert finding_issue(draft, EVIDENCE, SCOPE) is None
    published = accept(draft, EVIDENCE)
    assert published.text == (
        "Revenue decreased by $13.3 million (20.23%) from fiscal 2025 to fiscal 2026."
    )
    assert any("-20.2289 percent" in line for line in published.verified)


@pytest.mark.parametrize(
    "text",
    [
        "Revenue decreased by 20.2289% from fiscal 2025 to fiscal 2026.",
        "Revenue growth was -20.2% in fiscal 2026.",
        "Year-over-year revenue growth was negative 20.2% in fiscal 2026.",
        "Revenue declined 20.2% year over year in fiscal 2026.",
        "Revenue fell by $13.3 million, or 20.2%, from fiscal 2025 to fiscal 2026.",
        "Revenue fell 20.2% to $52.6 million in fiscal 2026.",
    ],
)
def test_natural_phrasings_of_the_verified_percentage_bind(text):
    assert bind_text(text, CLAIMS, "") is None


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("Revenue increased by 20.2% from fiscal 2025 to fiscal 2026.", "direction"),
        ("Revenue growth was 20.2% in fiscal 2026.", "direction"),
        ("Revenue grew 20.2% in fiscal 2026.", "direction"),
        (
            "Revenue decreased by 25.0% from fiscal 2025 to fiscal 2026.",
            "does not support",
        ),
        ("Revenue was 20.2% in fiscal 2026.", "as an annual amount"),
        (
            "Revenue fell by $13.3 million, or 25%, from fiscal 2025 to fiscal 2026.",
            "does not support",
        ),
    ],
)
def test_wrong_percentages_and_directions_are_still_refused(text, problem):
    assert problem in (bind_text(text, CLAIMS, "") or "")


def accepted():
    return [
        accept(
            FindingDraft(
                kind="calculation",
                text="Revenue decreased by 20.2% from fiscal 2025 to fiscal 2026.",
                part="Revenue",
                evidence_ids=[CHANGE, GROWTH],
            ),
            EVIDENCE,
        )
    ]


def test_a_summary_may_only_restate_validated_findings():
    good = (
        "Foxx's revenue fell 20.2% from fiscal 2025 to fiscal 2026, a decline of "
        "$13.3 million."
    )
    assert summary_issue(good, accepted(), EVIDENCE, SCOPE) is None
    assert "does not support" in summary_issue(
        "Revenue fell 31% from fiscal 2025 to fiscal 2026.", accepted(), EVIDENCE, SCOPE
    )
    assert "2023" in summary_issue(
        "Revenue fell 20.2% after rising in fiscal 2023.", accepted(), EVIDENCE, SCOPE
    )
    assert "broader" in summary_issue(
        "Revenue fell 20.2%, so the company's financial health weakened.",
        accepted(),
        EVIDENCE,
        SCOPE,
    )
    directory = [
        DirectoryEntry(2013807, "FOXX", "Foxx Development Holdings Inc."),
        DirectoryEntry(320193, "AAPL", "Apple Inc."),
    ]
    assert "other than" in summary_issue(
        "Revenue fell 20.2%, unlike Apple Inc.", accepted(), EVIDENCE, SCOPE, directory
    )


def test_follow_up_questions_carry_no_figures_or_other_companies():
    directory = [
        DirectoryEntry(2013807, "FOXX", "Foxx Development Holdings Inc."),
        DirectoryEntry(320193, "AAPL", "Apple Inc."),
    ]
    kept = follow_ups(
        [
            "What did management say drove the revenue decline?",
            "Why did revenue fall 20.2%?",
            "How does Foxx compare with Apple Inc.?",
            "What did management say drove the revenue decline?",
            "Not a question",
            "How did operating cash flow change over the same period?",
            "What risks does Foxx describe for its supply chain?",
        ],
        SCOPE,
        directory,
    )
    assert kept == [
        "What did management say drove the revenue decline?",
        "How did operating cash flow change over the same period?",
        "What risks does Foxx describe for its supply chain?",
    ]


def test_percent_change_is_computed_only_where_meaningful():
    def change(unit, before, after):
        return MetricChange(
            metric="m",
            unit=unit,
            earlier_end=date(2025, 6, 30),
            earlier_value=before,
            later_end=date(2026, 6, 30),
            later_value=after,
            absolute_change=after - before,
            earlier_evidence_ids=[],
            later_evidence_ids=[],
        )

    assert change("USD", 65919166, 52584432).percent_change == Decimal("-20.2289")
    assert change("USD", -100, 50).percent_change is None  # from a loss
    assert change("USD", 0, 50).percent_change is None
    assert change("percent", Decimal("44.6"), Decimal("45.6")).percent_change is None
    # Saved reports gain it when they are read again.
    dumped = change("USD", 200, 250).model_dump(mode="json")
    assert dumped["percent_change"] == "25.0000"
    assert MetricChange.model_validate(dumped).percent_change == Decimal("25.0000")


# The adaptive loop end to end, with a scripted Gemini and offline filings.
E, L = "2024-06-30", "2025-06-30"


def pct(payload, metric):
    record = next(
        e for e in payload["evidence"] if e["id"] == f"calc:pct_change:{metric}:{E}:{L}"
    )
    return f"{abs(Decimal(str(record['value']))):.1f}%"


def analysis_policy(summary, *, extra_finding=None):
    def decide(payload, turn):
        if not payload["evidence"]:
            return {
                "action": "annual_financials",
                "purpose": "Revenue, profitability and cash flow with margins.",
                "fiscal_years": [2024, 2025],
                "metrics": [
                    "revenue",
                    "operating_income",
                    "operating_margin",
                    "net_margin",
                ],
            }
        findings = [
            {
                "kind": "calculation",
                "part": "Revenue",
                "text": f"Revenue rose {pct(payload, 'revenue')} from fiscal 2024 to fiscal 2025.",
                "evidence_ids": [f"calc:pct_change:revenue:{E}:{L}"],
                "requirement_ids": ["R1"],
            },
            {
                "kind": "calculation",
                "part": "Operating income",
                "text": f"Operating income rose {pct(payload, 'operating_income')} "
                "from fiscal 2024 to fiscal 2025.",
                "evidence_ids": [f"calc:pct_change:operating_income:{E}:{L}"],
                "requirement_ids": ["R2"],
            },
        ]
        if extra_finding:
            findings.append(extra_finding)
        return {
            "action": "finish",
            "purpose": "The figures answer the question.",
            "findings": findings,
            "parts": [
                {"part": "Revenue", "status": "answered", "requirement_id": "R1"},
                {
                    "part": "Operating income",
                    "status": "answered",
                    "requirement_id": "R2",
                },
            ],
            "summary": summary(payload),
            "follow_up_questions": [
                "What did management say drove the revenue increase?",
                "Did revenue grow 15%?",
            ],
        }

    return Policy(decide)


def run(tmp_path, policy):
    return start_run(
        RunStore(tmp_path / "runs.sqlite"),
        "MSFT",
        "How did Microsoft's revenue and operating income change from fiscal 2024 "
        "to fiscal 2025?",
        CountingSource(SEC_FIXTURES),
        date(2025, 11, 1),
        "offline",
        transport=policy.transport(),
        api_key="test-key",
    )


def test_an_analytical_run_publishes_percentages_margins_and_a_summary(tmp_path):
    report = run(
        tmp_path,
        analysis_policy(
            lambda p: (
                f"Revenue rose {pct(p, 'revenue')} and operating income "
                f"{pct(p, 'operating_income')} from fiscal 2024 to fiscal 2025."
            )
        ),
    )
    agent = report.agent
    ids = {record.id for record in agent.evidence}
    assert f"calc:pct_change:revenue:{E}:{L}" in ids
    assert f"calc:operating_margin:{L}" in ids and f"calc:net_margin:{L}" in ids
    assert agent.rejected_findings == []
    assert agent.summary.startswith("Revenue rose 14.9%")
    # A follow-up with a figure could read as a finding, so it is dropped.
    assert agent.follow_up_questions == [
        "What did management say drove the revenue increase?"
    ]
    assert report.status == "complete"
    compared = [c.metric for c in report.metric_changes]
    assert compared[:3] == ["revenue", "operating_income", "operating_margin"]
    revenue = report.metric_changes[0]
    assert revenue.percent_change == Decimal("14.9322")


def test_an_unsupported_summary_is_removed_but_the_findings_stand(tmp_path):
    report = run(
        tmp_path,
        analysis_policy(lambda p: "Revenue rose 40% from fiscal 2024 to fiscal 2025."),
    )
    assert report.agent.summary is None
    assert any(
        note.startswith("The summary was removed")
        for note in report.agent.rejected_findings
    )
    assert len(report.agent.findings) == 2


def test_a_removed_extra_statement_does_not_make_an_answered_question_partial(
    tmp_path,
):
    report = run(
        tmp_path,
        analysis_policy(
            lambda p: (
                f"Revenue rose {pct(p, 'revenue')} from fiscal 2024 to fiscal 2025."
            ),
            extra_finding={
                "kind": "calculation",
                "part": "Revenue",
                "text": "Revenue rose 99% from fiscal 2024 to fiscal 2025.",
                "evidence_ids": [f"calc:pct_change:revenue:{E}:{L}"],
            },
        ),
    )
    assert report.agent.stop_reason == "answered"
    assert len(report.agent.rejected_findings) == 1
    assert all(part.status == "answered" for part in report.agent.parts)
    assert report.status == "complete"
