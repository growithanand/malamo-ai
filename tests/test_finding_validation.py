"""Finding validation regressions from a live Cisco (CSCO) investigation.

Gemini described Cisco's business, revenue model and plans from FY2026 10-K
passages. Every finding was rejected: "AI" was read as C3.ai's ticker, and
qualitative statements from the filing had no finding kind except a reported
SEC figure. The passages and findings below are taken from that run.
"""

from datetime import date

import pytest

from malamo.agent_claims import FindingDraft, accept, finding_issue, supports
from malamo.agent_requirements import DirectoryEntry, Requirement, other_issuers
from malamo.agent_tools import RunScope, ScopedFiling
from malamo.evidence import EvidenceRecord, Issuer

ACCESSION = "0000858877-26-000132"
URL = "https://www.sec.gov/Archives/edgar/data/858877/000085887726000132/csco-20260725.htm"
PASSAGES = {
    "P1": (
        "Cisco designs and sells a broad range of technologies including hardware, "
        "software, and artificial intelligence (AI) powered digital infrastructure to "
        "power, help secure, and draw insights from the Internet. We are incorporating "
        "AI into our product portfolios across networking, security, collaboration and "
        "observability, as well as integrating our products more tightly together into "
        "a platform."
    ),
    "P403": (
        "In fiscal 2025, we announced a restructuring plan in order to allow us to "
        "invest in key growth opportunities and drive more efficiencies in our "
        "business. We incurred cumulative charges of $926 million and substantially "
        "completed this plan in fiscal 2026."
    ),
}
EVIDENCE = {
    f"doc:{ACCESSION}:{key}": EvidenceRecord(
        id=f"doc:{ACCESSION}:{key}",
        kind="filing_passage",
        action_id="A1",
        issuer_cik=858877,
        accession=ACCESSION,
        form="10-K",
        period_end=date(2026, 7, 25),
        section="business",
        text=text,
        source_url=URL,
    )
    for key, text in PASSAGES.items()
}
P1, P403 = (f"doc:{ACCESSION}:{key}" for key in PASSAGES)
SCOPE = RunScope(
    issuer=Issuer(ticker="CSCO", cik=858877, name="CISCO SYSTEMS, INC."),
    as_of=date(2026, 12, 10),
    mode="live",
    filings=[
        ScopedFiling(
            accession=ACCESSION,
            form="10-K",
            filed_on=date(2026, 9, 3),
            period_end=date(2026, 7, 25),
            url=URL,
        )
    ],
    aliases=["CSCO", "CISCO SYSTEMS, INC.", "CISCO SYSTEMS", "Cisco"],
)
DIRECTORY = [
    DirectoryEntry(858877, "CSCO", "CISCO SYSTEMS, INC."),
    DirectoryEntry(1577526, "AI", "C3.ai, Inc."),
    DirectoryEntry(749251, "IT", "GARTNER INC"),
    DirectoryEntry(1108134, "CRM", "Salesforce, Inc."),
    DirectoryEntry(1596532, "ANET", "Arista Networks, Inc."),
]


def check(kind, text, evidence_ids, quote=None):
    finding = FindingDraft(
        kind=kind, text=text, part="Part", evidence_ids=evidence_ids, quote=quote
    )
    return finding_issue(finding, EVIDENCE, SCOPE, DIRECTORY)


def test_business_description_and_plans_pass_as_quoted_filing_statements():
    business = check(
        "filing_statement",
        "Cisco designs and sells hardware, software, and AI-powered digital "
        "infrastructure for networking, security, collaboration and observability.",
        [P1],
        quote="Cisco designs and sells a broad range of technologies including hardware",
    )
    plans = check(
        "filing_statement",
        "Cisco plans to embed AI across its product portfolios and integrate its "
        "products into a platform.",
        [P1],
        quote="We are incorporating AI into our product portfolios",
    )
    restructuring = check(
        "filing_statement",
        "Cisco announced a restructuring plan in fiscal 2025 to invest in growth "
        "opportunities, with cumulative charges of $926 million.",
        [P403],
        quote="We incurred cumulative charges of $926 million",
    )
    assert business is plans is restructuring is None


def test_the_original_management_explanation_is_no_longer_misattributed():
    issue = check(
        "management_explanation",
        "Cisco's strategic plans focus on embedding AI across its product portfolios "
        "and integrating products into a unified platform.",
        [P1],
        quote="We are incorporating AI into our product portfolios across networking, "
        "security, collaboration and observability, as well as integrating our "
        "products more tightly together into a platform.",
    )
    assert issue is None


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ("Cisco competes with C3.ai in enterprise AI software.", "C3.ai"),
        ("Cisco competes with Arista (ANET) in data center switching.", "Arista"),
        ("Cisco competes with Salesforce in collaboration.", "Salesforce"),
    ],
)
def test_real_references_to_other_companies_are_still_rejected(text, named):
    issue = check("filing_statement", text, [P1], quote="We are incorporating AI")
    assert issue is not None and named in issue


@pytest.mark.parametrize(
    "text",
    [
        "What is Cisco's AI strategy?",
        "How does Cisco use AI and IT services?",
        "How much does Cisco spend on information technology (IT)?",
        "Does Cisco sell CRM software?",
    ],
)
def test_ordinary_abbreviations_do_not_name_other_companies(text):
    assert other_issuers(text, DIRECTORY, 858877, SCOPE.aliases) == []


@pytest.mark.parametrize(
    "text", ["Cisco vs NYSE: ANET", "Cisco vs $ANET", "Cisco versus Arista (ANET)"]
)
def test_written_tickers_still_name_other_companies(text):
    assert [e.ticker for e in other_issuers(text, DIRECTORY, 858877, [])] == ["ANET"]


def test_filing_statements_stay_strict():
    no_quote = check("filing_statement", "Cisco sells AI infrastructure.", [P1])
    wrong_quote = check(
        "filing_statement",
        "Cisco sells AI infrastructure.",
        [P1],
        quote="Cisco is the largest networking company in the world",
    )
    unsupported_number = check(
        "filing_statement",
        "Cisco incurred restructuring charges of $1.2 billion.",
        [P403],
        quote="We incurred cumulative charges of $926 million",
    )
    absent_year = check(
        "filing_statement",
        "Cisco announced the restructuring plan in fiscal 2023.",
        [P403],
        quote="we announced a restructuring plan",
    )
    assert "must quote" in no_quote
    assert "does not appear" in wrong_quote
    assert "does not support" in unsupported_number
    assert "2023" in absent_year


def test_a_reported_fact_still_requires_an_sec_figure():
    issue = check(
        "reported_fact",
        "Cisco generates revenue from products and services.",
        [P1],
    )
    assert issue == "a reported fact must cite a reported SEC figure"


def test_a_filing_statement_answers_general_and_definition_requirements_only():
    draft = FindingDraft(
        kind="filing_statement",
        text="Cisco designs and sells AI-powered digital infrastructure.",
        part="What is this company",
        evidence_ids=[P1],
        quote="Cisco designs and sells a broad range of technologies",
        requirement_ids=["R1", "R2", "R3"],
    )
    finding = accept(draft, EVIDENCE)
    general = Requirement(id="R1", kind="general", text="What is this company")
    definition = Requirement(id="R2", kind="definition", text="How is AI defined")
    explanation = Requirement(id="R3", kind="explanation", text="Why did sales change")
    assert finding.text == draft.text
    assert supports(finding, general, EVIDENCE, [])
    assert supports(finding, definition, EVIDENCE, [])
    assert not supports(finding, explanation, EVIDENCE, [])
