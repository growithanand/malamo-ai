from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from malamo.evaluation import ExpectedPassage
from malamo.evidence import FilingPassage
from malamo.retrieval_eval import (
    CaseLatency,
    CaseResult,
    EvidenceGroup,
    EvidenceOption,
    ExtractionGap,
    FilingQueryScore,
    RetrievalCase,
    RetrievalReport,
    _for_group,
    attribute_stage,
    evidence_groups,
    quality_view,
    score_filing_query,
    score_groups,
    summarize,
)
from malamo.retrieval_trace import FilingRetrieval, RankedPassage, RankingAttempt

ACCESSION = "0000000001-25-000001"
URL = "https://www.sec.gov/Archives/edgar/data/1/acme-10k.htm"


def passage(number: int, text: str, section: str = "management_discussion"):
    return FilingPassage(id=f"P{number}", section=section, url=f"{URL}#mda", text=text)


def option(contains: str, section: str | None = "management_discussion"):
    return EvidenceOption(accession=ACCESSION, section=section, contains=contains)


def group(*contains: str, required: bool = True):
    return EvidenceGroup(required=required, options=[option(text) for text in contains])


PASSAGES = [
    passage(1, "Revenue rose because capacity grew six percent."),
    passage(2, "Capacity grew six percent on strong premium demand."),
    passage(3, "Labor costs rose on a five percent base pay increase."),
    passage(4, "Fuel prices fell, lowering unit costs."),
    passage(5, "Our board oversees enterprise risk."),
]


def test_alternative_passages_satisfy_a_group_once():
    groups = [group("capacity grew six percent", "premium demand")]
    score = score_groups(ACCESSION, URL, PASSAGES[:2], groups)
    assert (score.required, score.matched, score.recall) == (1, 1, 1.0)
    # Both retrieved passages are relevant, but the fact counts once.
    assert score.relevant == 2 and score.precision == 0.5
    only_second = score_groups(ACCESSION, URL, [PASSAGES[1]], groups)
    assert only_second.matched == 1 and only_second.reciprocal_rank == 1.0


def test_repeated_groups_and_shared_passages_count_once():
    case = RetrievalCase(
        id="c",
        company="ACME",
        question="q",
        evidence=[
            group("capacity grew"),
            group("capacity grew"),
            group("revenue rose"),
        ],
    )
    groups = evidence_groups(case)
    assert len(groups) == 2
    # Passage 1 satisfies both groups: two facts found, one shared passage.
    score = score_groups(ACCESSION, URL, [PASSAGES[0]], groups)
    assert (score.matched, score.relevant, score.shared) == (2, 1, 1)


def test_optional_evidence_counts_for_precision_not_recall():
    groups = [group("base pay increase"), group("fuel prices fell", required=False)]
    ranked = [PASSAGES[3], PASSAGES[4], PASSAGES[2]]
    score = score_groups(ACCESSION, URL, ranked, groups)
    assert (score.required, score.optional) == (1, 1)
    assert (score.matched, score.optional_matched) == (1, 1)
    assert score.relevant == 2 and score.precision == 0.5
    # Reciprocal rank uses the first required match, not the optional one.
    assert score.reciprocal_rank == pytest.approx(1 / 3)
    missing = score_groups(ACCESSION, URL, [PASSAGES[3]], groups)
    assert missing.recall == 0.0 and missing.relevant == 1


def test_single_passage_annotations_score_exactly_as_before():
    expected = [
        ExpectedPassage(
            accession=ACCESSION, section="management_discussion", contains=text
        )
        for text in ("capacity grew", "base pay", "capacity grew")
    ]
    case = RetrievalCase(id="c", company="ACME", question="q", passages=expected)
    groups = evidence_groups(case)
    assert [len(g.options) for g in groups] == [1, 1] and all(
        g.required for g in groups
    )
    old = score_filing_query(ACCESSION, URL, PASSAGES, expected, full_ranking=PASSAGES)
    new = score_groups(ACCESSION, URL, PASSAGES, groups, full_ranking=PASSAGES)
    assert old == (2, 3, 1.0, 0.75, 1.0, 1.0, 0)
    assert (new.matched, new.relevant, new.recall, new.precision) == old[:4]


def test_annotation_formats_are_validated():
    with pytest.raises(ValidationError):
        RetrievalCase(
            id="c",
            company="ACME",
            question="q",
            passages=[
                ExpectedPassage(accession=ACCESSION, section="business", contains="x")
            ],
            evidence=[group("y")],
        )
    with pytest.raises(ValidationError):
        EvidenceGroup(
            options=[
                option("a"),
                EvidenceOption(accession="other", section="business", contains="b"),
            ]
        )


def record(passages, ranked):
    return FilingRetrieval(
        accession=ACCESSION,
        filing_url=URL,
        period_end=date(2024, 12, 31),
        question="q",
        evidence_question="q",
        passages=passages,
        extraction_ns=0,
        after_price_filter=[p.id for p in passages],
        after_section_filter=[p.id for p in passages],
        attempts=[
            RankingAttempt(
                query="q",
                minimum_overlap=0,
                sections=[],
                ranked=[RankedPassage(pid, 1.0, 1, False) for pid in ranked],
                excluded={},
                selected=ranked[:4],
                elapsed_ns=0,
            )
        ],
        selected=ranked[:4],
    )


def test_extraction_gaps_are_separate_from_ranking_losses():
    case = RetrievalCase(
        id="c",
        company="ACME",
        question="q",
        evidence=[group("capacity grew")],
        extraction_gaps=[
            ExtractionGap(
                accession=ACCESSION, facet="TRASM", raw_quote="TRASM was flat"
            )
        ],
    )
    capacity, gap = evidence_groups(case)
    assert gap.annotated_gap and gap.options[0].section is None
    trace = record(PASSAGES, ["P5", "P4"])
    lost = _for_group(
        capacity, [attribute_stage(trace, capacity.options[0], set(), set())]
    )
    missing = _for_group(gap, [attribute_stage(trace, gap.options[0], set(), set())])
    # Extracted but never ranked: a ranking-side loss, not an extraction gap.
    assert (lost.stage, lost.extractable) == ("cutoff", True)
    assert (missing.stage, missing.extractable) == ("extraction", False)
    # A later parser fix that extracts the quote turns the gap into ordinary evidence.
    fixed = record([*PASSAGES, passage(6, "TRASM was flat in 2024.")], ["P6"])
    found = _for_group(
        gap,
        [
            attribute_stage(
                fixed, gap.options[0], {(ACCESSION, "TRASM was flat in 2024.")}, set()
            )
        ],
    )
    assert (found.stage, found.extractable) == ("selected_for_summary", True)


def test_summary_reports_extraction_coverage_with_denominators():
    def outcome(stage, extractable, required=True):
        return {
            "accession": ACCESSION,
            "section": "management_discussion",
            "contains": "x",
            "stage": stage,
            "extractable": extractable,
            "required": required,
        }

    case = CaseResult(
        dataset="synthetic",
        corpus="full",
        case_id="c",
        company="ACME",
        question="q",
        as_of=date(2025, 1, 1),
        kind="answerable",
        tools=["ask"],
        report_status="partial",
        filing_queries=[
            FilingQueryScore(
                accession=ACCESSION,
                path="original",
                expected=4,
                matched=2,
                retrieved=4,
                relevant_retrieved=3,
                recall=0.5,
                precision=0.75,
                reciprocal_rank=1.0,
                reciprocal_rank_full=1.0,
                matched_at_1=1,
            )
        ],
        expected=[
            outcome("selected_for_summary", True),
            outcome("downstream_selection", True),
            outcome("cutoff", True),
            outcome("extraction", False),
            outcome("not_searched", None),
            outcome("selected_for_summary", True, required=False),
        ],
        latency=CaseLatency(total_ms=1, extraction_ms=1, ranking_ms=0),
    )
    metrics = summarize([case])
    assert (metrics.required_groups, metrics.extraction_unknown) == (5, 1)
    assert metrics.extractable_groups == 3 and metrics.extraction_coverage == 0.75
    assert metrics.retrieved_groups == 2
    assert metrics.recall_given_extractable == pytest.approx(0.6667)
    assert (metrics.optional_groups, metrics.optional_retrieved) == (1, 1)
    searched = summarize([case], searched_only=True)
    assert searched.required_groups == 4 and searched.extraction_unknown == 0


def test_new_fields_stay_out_of_the_regression_check():
    baseline = (
        Path(__file__).resolve().parents[1] / "evals/results/retrieval-baseline.json"
    )
    view = quality_view(RetrievalReport.model_validate_json(baseline.read_bytes()))
    added = {"facet", "required", "extractable", "annotated_gap"}
    assert all(
        not added & outcome.keys()
        for case in view["cases"]
        for outcome in case["expected"]
    )
    assert all(
        "optional_matched" not in query
        for case in view["cases"]
        for query in case["filing_queries"]
    )
    assert all("extraction_coverage" not in item for item in view["metrics"].values())
