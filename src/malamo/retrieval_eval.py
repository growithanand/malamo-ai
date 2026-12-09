"""Retrieval-only evaluation on frozen SEC filings.

The harness runs the production investigation path with the local rule planner
and no model calls, records the filing search with ``record_retrieval()``, and
scores the passages each filing search returned against reviewed annotations.
It measures retrieval and deterministic evidence selection. It does not
generate or check answers, so it says nothing about Gemini's citations.
"""

import hashlib
import platform
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from math import ceil
from pathlib import Path
from statistics import fmean, median
from time import perf_counter_ns
from typing import Literal, Self

from pydantic import BaseModel, Field, ValidationError, model_validator

from malamo.evaluation import EvaluationError, ExpectedPassage, passage_matches
from malamo.evidence import FilingPassage, FilingSection
from malamo.filings import (
    MAX_PASSAGES,
    RetrievalMethod,
    extract_passages,
    use_retrieval_method,
)
from malamo.investigation import investigate, summary_evidence
from malamo.questions import locate_annual_filings
from malamo.retrieval_trace import FilingRetrieval, record_retrieval
from malamo.sec import FixtureSecSource, SecError

K = MAX_PASSAGES
SCHEMA_VERSION = 1
type Corpus = Literal["excerpt", "full"]
type Stage = Literal[
    "not_searched",
    "extraction",
    "pre_filter",
    "cutoff",
    "ranking",
    "downstream_selection",
    "selected_for_summary",
]
type QueryPath = Literal["original", "retry", "price_fallback", "not_searched"]
# Ordered from the earliest loss to full success.
STAGES: tuple[Stage, ...] = (
    "not_searched",
    "extraction",
    "pre_filter",
    "cutoff",
    "ranking",
    "downstream_selection",
    "selected_for_summary",
)
RETRIEVED_STAGES = {"downstream_selection", "selected_for_summary"}
IMPLEMENTATION_FILES = (
    "src/malamo/bm25.py",
    "src/malamo/embeddings.py",
    "src/malamo/filings.py",
    "src/malamo/questions.py",
    "src/malamo/comparison.py",
    "src/malamo/investigation.py",
    "src/malamo/explanations.py",
    "src/malamo/retrieval_trace.py",
    "src/malamo/retrieval_eval.py",
    "src/malamo/evaluation.py",
    "src/malamo/sec.py",
)
DISCLOSURES = (
    "Development benchmark: every dataset here informed earlier fixes, so these "
    "results are not an unseen test.",
    "Relevance annotations are incomplete. Most questions mark one or two "
    "passages, so an unmarked passage can still be relevant. Annotated precision "
    "is a lower bound and is best used to compare retrievers on the same cases.",
    "Queries come from the local rule planner. Gemini plans can rewrite the "
    "filing query and are not measured here.",
    "Retrieval only: no answer is generated, so citation accuracy and answer "
    "correctness are out of scope.",
    "Excerpt fixtures hold a few verbatim paragraphs per filing, so each search "
    "faces far fewer competing passages than in a full 10-K. They are reported "
    "separately because full filings match production input. No controlled "
    "comparison has measured how the smaller corpus changes the scores.",
    "Latency is wall-clock time on the machine that ran the benchmark and is "
    "excluded from the regression check.",
)


class EvidenceOption(BaseModel):
    """One passage that satisfies an evidence group.

    The fields match ``ExpectedPassage``. ``section`` may be omitted only for an
    extraction-gap quote, which can match wherever the parser places it.
    """

    accession: str
    section: FilingSection | None = None
    anchor: str | None = None
    contains: str = Field(min_length=1)


class EvidenceGroup(BaseModel):
    """A fact the answer needs, satisfied by any one of its options.

    Required groups count toward recall once each, however many equivalent
    passages are retrieved. Optional groups are relevant but not needed: a
    passage matching one counts toward precision but never toward recall.
    """

    facet: str | None = None
    required: bool = True
    options: list[EvidenceOption] = Field(min_length=1)
    annotated_gap: bool = False

    @model_validator(mode="after")
    def options_share_a_filing(self) -> Self:
        if len({option.accession for option in self.options}) != 1:
            raise ValueError("Every option of an evidence group must cite one filing.")
        return self


class ExtractionGap(BaseModel):
    """Required evidence that the parser did not extract when it was annotated."""

    accession: str
    facet: str | None = None
    raw_quote: str = Field(min_length=1)


class RetrievalCase(BaseModel):
    """The fields that both evaluation dataset formats share.

    Older datasets list ``passages``: each one is a required group with a
    single option. Newer datasets list ``evidence`` groups and any
    ``extraction_gaps``, which count as required groups.
    """

    id: str
    company: str
    question: str
    as_of: date | None = None
    passages: list[ExpectedPassage] = Field(default_factory=list)
    evidence: list[EvidenceGroup] = Field(default_factory=list)
    extraction_gaps: list[ExtractionGap] = Field(default_factory=list)
    expect_no_passages: bool = False

    @model_validator(mode="after")
    def one_annotation_format(self) -> Self:
        if self.passages and (self.evidence or self.extraction_gaps):
            raise ValueError("Use passages or evidence groups, not both.")
        return self


class RetrievalDataset(BaseModel):
    as_of: date
    cases: list[RetrievalCase] = Field(min_length=1)


@dataclass(frozen=True)
class DatasetSpec:
    name: str
    cases: str
    fixtures: str
    corpus: Corpus


# research-benchmark comes before investigations, whose five cases it repeats.
DEVELOPMENT_SUITE = (
    DatasetSpec(
        "research-benchmark",
        "evals/cases/research-benchmark.json",
        "tests/fixtures/sec",
        "excerpt",
    ),
    DatasetSpec(
        "investigations",
        "evals/cases/investigations.json",
        "tests/fixtures/sec",
        "excerpt",
    ),
    DatasetSpec(
        "research-holdout",
        "evals/cases/research-holdout.json",
        "tests/fixtures/sec",
        "excerpt",
    ),
    DatasetSpec(
        "full-filing-holdout",
        "evals/cases/full-filing-holdout.json",
        "evals/fixtures/full-filings",
        "full",
    ),
    DatasetSpec(
        "investor-release",
        "evals/cases/investor-release.json",
        "evals/fixtures/investor-filings",
        "full",
    ),
    DatasetSpec(
        "gemini-first-run",
        "evals/cases/gemini-first-run.json",
        "evals/fixtures/gemini-first-run-filings",
        "full",
    ),
    DatasetSpec(
        "release-holdout",
        "evals/cases/release-holdout.json",
        "evals/fixtures/release-filings",
        "full",
    ),
    DatasetSpec(
        "adk-review-holdout",
        "evals/cases/adk-review-holdout.json",
        "evals/fixtures/release-filings",
        "full",
    ),
)


class ExpectedOutcome(BaseModel):
    """Where one evidence group was lost, reported for its furthest option."""

    accession: str
    section: str | None
    contains: str
    stage: Stage
    detail: str | None = None
    best_rank: int | None = None
    matching_passage_ids: list[str] = Field(default_factory=list)
    # Added with evidence groups; defaults describe a single required passage.
    facet: str | None = None
    required: bool = True
    extractable: bool | None = None
    annotated_gap: bool = False


class FilingQueryScore(BaseModel):
    accession: str
    path: QueryPath
    queries: list[str] = Field(default_factory=list)
    expected: int
    matched: int
    retrieved: int
    relevant_retrieved: int
    recall: float
    precision: float
    reciprocal_rank: float
    reciprocal_rank_full: float
    shared_matches: int = 0
    # Added after the first baseline; absent (None) in reports written before it.
    matched_at_1: int | None = None
    optional_expected: int = 0
    optional_matched: int = 0


class NegativeOutcome(BaseModel):
    searched_filings: int
    query_paths: list[QueryPath]
    retrieved_passages: int
    summary_passages: int
    report_status: str


class CaseLatency(BaseModel):
    total_ms: float
    extraction_ms: float
    ranking_ms: float


class CaseResult(BaseModel):
    dataset: str
    corpus: Corpus
    case_id: str
    company: str
    question: str
    as_of: date
    kind: Literal["answerable", "negative"]
    tools: list[str]
    report_status: str
    filing_queries: list[FilingQueryScore] = Field(default_factory=list)
    expected: list[ExpectedOutcome] = Field(default_factory=list)
    negative: NegativeOutcome | None = None
    latency: CaseLatency


class Metrics(BaseModel):
    cases: int
    filing_queries: int
    expected_passages: int
    matched_passages: int
    recall_at_k: float | None
    micro_recall_at_k: float | None
    precision_at_k: float | None
    mrr_at_k: float | None
    mrr_full: float | None
    hit_rate_at_k: float | None
    # Added after the first baseline; absent (None) in reports written before it.
    recall_at_1: float | None = None
    complete_at_k: float | None = None
    # Extraction coverage, counted over required evidence groups. A group whose
    # filing was never searched and could not be checked is "unknown".
    required_groups: int | None = None
    extractable_groups: int | None = None
    extraction_unknown: int | None = None
    extraction_coverage: float | None = None
    retrieved_groups: int | None = None
    recall_given_extractable: float | None = None
    optional_groups: int | None = None
    optional_retrieved: int | None = None


class NegativeSummary(BaseModel):
    cases: int
    searched: int
    returned_passages: int
    sent_to_summary: int
    reported_complete: int


class LatencySummary(BaseModel):
    cases: int
    total_median_ms: float | None
    total_p95_ms: float | None
    extraction_median_ms: float | None
    extraction_p95_ms: float | None
    ranking_median_ms: float | None
    ranking_p95_ms: float | None


class DatasetProvenance(BaseModel):
    name: str
    cases_path: str
    cases_sha256: str
    fixtures_path: str
    fixture_manifest_sha256: str
    corpus: Corpus
    as_of: date
    cases_total: int
    answerable: int
    negative: int
    skipped_unannotated: list[str]
    skipped_duplicates: list[str]


class Implementation(BaseModel):
    """Identify the code by content, not by commit.

    A commit hash cannot be stored in a file that the same commit contains.
    The fingerprint can instead be recomputed from any checkout to find the
    commits whose retrieval code produced a report.
    """

    fingerprint: str
    source_sha256: dict[str, str]
    python: str
    platform: str


class RetrievalReport(BaseModel):
    schema_version: Literal[1] = SCHEMA_VERSION
    label: str | None = None
    retriever: RetrievalMethod = "keyword"
    k: int = K
    generated_at: datetime
    disclosures: list[str]
    implementation: Implementation
    datasets: list[DatasetProvenance]
    metrics: dict[str, Metrics]
    stages: dict[str, dict[str, int]]
    query_paths: dict[str, int]
    negatives: NegativeSummary
    latency: LatencySummary
    cases: list[CaseResult]


def _sha256(path: Path) -> str:
    """SHA-256 of a text file with line endings normalised to LF.

    Git can check out text files with CRLF on Windows. Normalising keeps the
    hash identical across operating systems.
    """
    return _text_sha256(path.read_bytes())


def _text_sha256(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def _question_key(company: str, question: str, as_of: date) -> tuple[str, str, date]:
    normalized = "".join(
        char if char.isalnum() else " " for char in question.casefold()
    )
    return company.casefold(), " ".join(normalized.split()), as_of


def _annotation_key(expected: ExpectedPassage) -> tuple[str, str, str | None, str]:
    return (
        expected.accession,
        expected.section,
        expected.anchor,
        " ".join(expected.contains.casefold().split()),
    )


def unique_annotations(passages: Iterable[ExpectedPassage]) -> list[ExpectedPassage]:
    """Drop repeated annotations so one fact cannot count twice toward recall."""
    seen = set()
    unique = []
    for expected in passages:
        key = _annotation_key(expected)
        if key not in seen:
            seen.add(key)
            unique.append(expected)
    return unique


def option_matches(
    accession: str,
    filing_url: str,
    passage: FilingPassage,
    option: ExpectedPassage | EvidenceOption,
) -> bool:
    """``passage_matches`` that also accepts an option without a section."""
    if option.section is None:
        return (
            accession == option.accession
            and option.contains.casefold() in passage.text.casefold()
            and passage.url.split("#", 1)[0] == filing_url
            and (
                option.anchor is None or passage.url == f"{filing_url}#{option.anchor}"
            )
        )
    return passage_matches(accession, filing_url, passage, option)


def _group_key(group: EvidenceGroup) -> tuple[bool, frozenset[tuple]]:
    return group.required, frozenset(
        (o.accession, o.section, o.anchor, " ".join(o.contains.casefold().split()))
        for o in group.options
    )


def evidence_groups(case: RetrievalCase) -> list[EvidenceGroup]:
    """A case's evidence as groups, with repeated groups removed."""
    if case.passages:
        groups = [
            EvidenceGroup(options=[EvidenceOption(**item.model_dump())])
            for item in unique_annotations(case.passages)
        ]
    else:
        groups = [
            *case.evidence,
            *(
                EvidenceGroup(
                    facet=gap.facet,
                    options=[
                        EvidenceOption(accession=gap.accession, contains=gap.raw_quote)
                    ],
                    annotated_gap=True,
                )
                for gap in case.extraction_gaps
            ),
        ]
    unique: dict[tuple, EvidenceGroup] = {}
    for group in groups:
        unique.setdefault(_group_key(group), group)
    return list(unique.values())


@dataclass(frozen=True)
class GroupScore:
    required: int
    matched: int
    optional: int
    optional_matched: int
    relevant: int
    recall: float
    precision: float
    reciprocal_rank: float
    reciprocal_rank_full: float
    shared: int


def _hits(
    accession: str,
    filing_url: str,
    passage: FilingPassage,
    groups: Sequence[EvidenceGroup],
) -> set[int]:
    return {
        index
        for index, group in enumerate(groups)
        if any(option_matches(accession, filing_url, passage, o) for o in group.options)
    }


def score_groups(
    accession: str,
    filing_url: str,
    retrieved: Sequence[FilingPassage],
    groups: Sequence[EvidenceGroup],
    *,
    full_ranking: Sequence[FilingPassage] | None = None,
    k: int = K,
) -> GroupScore:
    """Score one filing search against evidence groups.

    A required group counts once toward recall when any of its options is in
    the top k, however many equivalent passages appear. A retrieved passage
    counts once toward annotated precision if it matches any group, required
    or optional. Reciprocal rank uses the first passage matching a required
    group.
    """
    required = {i for i, group in enumerate(groups) if group.required}
    top = list(retrieved)[:k]
    matched: set[int] = set()
    relevant = shared = 0
    first_rank = None
    for rank, passage in enumerate(top, start=1):
        hits = _hits(accession, filing_url, passage, groups)
        if hits:
            relevant += 1
            shared += len(hits) > 1
            matched |= hits
            if hits & required:
                first_rank = first_rank or rank
    full_rank = first_rank
    if full_ranking is not None:
        full_rank = next(
            (
                rank
                for rank, passage in enumerate(full_ranking, start=1)
                if _hits(accession, filing_url, passage, groups) & required
            ),
            None,
        )
    found = len(matched & required)
    return GroupScore(
        required=len(required),
        matched=found,
        optional=len(groups) - len(required),
        optional_matched=len(matched - required),
        relevant=relevant,
        recall=found / len(required) if required else 0.0,
        precision=relevant / k,
        reciprocal_rank=1 / first_rank if first_rank else 0.0,
        reciprocal_rank_full=1 / full_rank if full_rank else 0.0,
        shared=shared,
    )


def score_filing_query(
    accession: str,
    filing_url: str,
    retrieved: Sequence[FilingPassage],
    expected: Sequence[ExpectedPassage],
    *,
    full_ranking: Sequence[FilingPassage] | None = None,
    k: int = K,
) -> tuple[int, int, float, float, float, float, int]:
    """Score one filing search against single-passage annotations.

    Returns matched annotations, relevant retrieved passages, recall@k,
    annotated precision@k, reciprocal rank within k, reciprocal rank over the
    full ranking, and the number of retrieved passages that satisfy more than
    one annotation. Each annotation is a required group with one option.
    """
    groups = [
        EvidenceGroup(options=[EvidenceOption(**item.model_dump())])
        for item in unique_annotations(expected)
    ]
    score = score_groups(
        accession, filing_url, retrieved, groups, full_ranking=full_ranking, k=k
    )
    return (
        score.matched,
        score.relevant,
        score.recall,
        score.precision,
        score.reciprocal_rank,
        score.reciprocal_rank_full,
        score.shared,
    )


def _path(record: FilingRetrieval) -> QueryPath:
    if record.price_fallback:
        return "price_fallback"
    attempt = record.final_attempt
    return "retry" if attempt is not None and attempt.role == "retry" else "original"


def _matching_ids(
    record: FilingRetrieval, expected: ExpectedPassage | EvidenceOption
) -> list[str]:
    return [
        passage.id
        for passage in record.passages
        if option_matches(record.accession, record.filing_url, passage, expected)
    ]


def attribute_stage(
    record: FilingRetrieval,
    expected: ExpectedPassage | EvidenceOption,
    summary_keys: set[tuple[str, str]],
    summary_accessions: set[str],
) -> ExpectedOutcome:
    """Find the first pipeline stage that lost one expected passage."""

    def outcome(stage: Stage, detail: str | None = None, **values) -> ExpectedOutcome:
        return ExpectedOutcome(
            accession=expected.accession,
            section=expected.section,
            contains=expected.contains,
            stage=stage,
            detail=detail,
            extractable=stage != "extraction",
            **values,
        )

    ids = _matching_ids(record, expected)
    if not ids:
        text_only = any(
            expected.contains.casefold() in passage.text.casefold()
            for passage in record.passages
        )
        return outcome(
            "extraction",
            "The text was extracted under another section or anchor."
            if text_only
            else "No extracted passage contains the annotated text.",
        )
    matching = set(ids)
    if record.price_filter and not matching & set(record.after_price_filter):
        return outcome("pre_filter", "Price filter", matching_passage_ids=ids)
    if not matching & set(record.after_section_filter):
        return outcome(
            "pre_filter", "Requested-section filter", matching_passage_ids=ids
        )

    attempt = record.final_attempt
    if attempt is None:
        order = record.selected
        detail = "Price fallback"
    else:
        order = [item.passage_id for item in attempt.ranked]
        detail = "Retry query" if attempt.role == "retry" else None
    ranks = [order.index(passage_id) + 1 for passage_id in ids if passage_id in order]
    best_rank = min(ranks) if ranks else None
    if best_rank is None and attempt is None:
        return outcome(
            "ranking",
            "Outside the first four price-filtered passages",
            matching_passage_ids=ids,
        )
    if best_rank is None:
        reasons = (
            {attempt.excluded.get(passage_id) for passage_id in ids}
            if attempt
            else set()
        )
        if reasons == {"section_filter"}:
            return outcome(
                "pre_filter", "Ranker topic-section filter", matching_passage_ids=ids
            )
        if "fusion_depth" in reasons:
            return outcome(
                "ranking",
                "Outside every fused retriever's candidate depth",
                matching_passage_ids=ids,
            )
        if "overlap_cutoff" in reasons:
            needed = attempt.minimum_overlap if attempt else 0
            return outcome(
                "cutoff",
                f"Shared fewer than {needed} query terms",
                matching_passage_ids=ids,
            )
        return outcome("cutoff", "Score was not positive", matching_passage_ids=ids)
    if best_rank > K:
        return outcome("ranking", detail, best_rank=best_rank, matching_passage_ids=ids)
    texts = {passage.text for passage in record.passages if passage.id in matching}
    if any((record.accession, text) in summary_keys for text in texts):
        return outcome(
            "selected_for_summary",
            detail,
            best_rank=best_rank,
            matching_passage_ids=ids,
        )
    reason = (
        "Evidence budget" if record.accession in summary_accessions else "Period filter"
    )
    return outcome(
        "downstream_selection", reason, best_rank=best_rank, matching_passage_ids=ids
    )


def _not_searched(
    expected: ExpectedPassage | EvidenceOption,
    case: RetrievalCase,
    as_of: date,
    source: FixtureSecSource,
    tools: list[str],
    searched: list[str],
) -> ExpectedOutcome:
    detail = f"The plan ran {', '.join(tools) or 'no tools'}"
    detail += (
        f" and searched {', '.join(searched)} instead."
        if searched
        else " without a filing search."
    )
    extractable = None
    try:
        _, filings = locate_annual_filings(case.company, source, as_of, [])
        filing = next(
            (item for item in filings if item.accession == expected.accession), None
        )
        if filing is None:
            detail += " The filing is not among the 10-Ks available by the cutoff."
        else:
            passages = extract_passages(source.get_raw(filing.url))
            extractable = any(
                option_matches(filing.accession, filing.url, passage, expected)
                for passage in passages
            )
            detail += (
                " The annotated text is extractable."
                if extractable
                else " The annotated text is also not extractable."
            )
    except SecError as exc:
        detail += f" {exc}"
    return ExpectedOutcome(
        accession=expected.accession,
        section=expected.section,
        contains=expected.contains,
        stage="not_searched",
        detail=detail,
        extractable=extractable,
    )


def _for_group(
    group: EvidenceGroup, outcomes: list[ExpectedOutcome]
) -> ExpectedOutcome:
    """Report a group at the option that went furthest through the pipeline."""
    best = max(outcomes, key=lambda outcome: STAGES.index(outcome.stage))
    known = [o.extractable for o in outcomes if o.extractable is not None]
    return best.model_copy(
        update={
            "facet": group.facet,
            "required": group.required,
            "annotated_gap": group.annotated_gap,
            "extractable": any(known) if known else None,
        }
    )


def evaluate_case(
    case: RetrievalCase,
    dataset: str,
    corpus: Corpus,
    as_of: date,
    source: FixtureSecSource,
    retriever: RetrievalMethod = "keyword",
) -> CaseResult:
    started = perf_counter_ns()
    with record_retrieval() as trace, use_retrieval_method(retriever):
        report = investigate(case.company, case.question, source, as_of, "offline")
    total_ms = (perf_counter_ns() - started) / 1e6
    tools = [step.tool for step in report.results]
    summary, summary_filings = summary_evidence(report)
    summary_keys = {
        (summary_filings[passage.id].accession, passage.text) for passage in summary
    }
    summary_accessions = {accession for accession, _ in summary_keys}
    latency = CaseLatency(
        total_ms=round(total_ms, 3),
        extraction_ms=round(sum(r.extraction_ns for r in trace.filings) / 1e6, 3),
        ranking_ms=round(
            sum(a.elapsed_ns for r in trace.filings for a in r.attempts) / 1e6, 3
        ),
    )
    result = CaseResult(
        dataset=dataset,
        corpus=corpus,
        case_id=case.id,
        company=case.company,
        question=case.question,
        as_of=as_of,
        kind="negative" if case.expect_no_passages else "answerable",
        tools=tools,
        report_status=report.status,
        latency=latency,
    )
    if case.expect_no_passages:
        result.negative = NegativeOutcome(
            searched_filings=len(trace.filings),
            query_paths=[_path(record) for record in trace.filings],
            retrieved_passages=sum(len(r.selected) for r in trace.filings),
            summary_passages=len(summary),
            report_status=report.status,
        )
        return result

    searched = sorted({record.accession for record in trace.filings})
    by_accession: dict[str, list[EvidenceGroup]] = {}
    for group in evidence_groups(case):
        by_accession.setdefault(group.options[0].accession, []).append(group)
    for accession, groups in by_accession.items():
        records = [r for r in trace.filings if r.accession == accession]
        required = sum(group.required for group in groups)
        if not records:
            if required:
                result.filing_queries.append(
                    FilingQueryScore(
                        accession=accession,
                        path="not_searched",
                        expected=required,
                        matched=0,
                        retrieved=0,
                        relevant_retrieved=0,
                        recall=0.0,
                        precision=0.0,
                        reciprocal_rank=0.0,
                        reciprocal_rank_full=0.0,
                        matched_at_1=0,
                        optional_expected=len(groups) - required,
                    )
                )
            result.expected.extend(
                _for_group(
                    group,
                    [
                        _not_searched(option, case, as_of, source, tools, searched)
                        for option in group.options
                    ],
                )
                for group in groups
            )
            continue
        # A filing searched by two steps counts as two filing queries. A filing
        # with only optional evidence adds no filing query, since it has no recall.
        for record in records if required else []:
            passages = {passage.id: passage for passage in record.passages}
            attempt = record.final_attempt
            full = (
                [passages[item.passage_id] for item in attempt.ranked]
                if attempt is not None
                else None
            )
            selected = [passages[passage_id] for passage_id in record.selected]
            score = score_groups(
                accession, record.filing_url, selected, groups, full_ranking=full
            )
            at_1 = score_groups(accession, record.filing_url, selected, groups, k=1)
            result.filing_queries.append(
                FilingQueryScore(
                    accession=accession,
                    path=_path(record),
                    queries=[a.query for a in record.attempts],
                    expected=score.required,
                    matched=score.matched,
                    retrieved=len(record.selected),
                    relevant_retrieved=score.relevant,
                    recall=round(score.recall, 6),
                    precision=round(score.precision, 6),
                    reciprocal_rank=round(score.reciprocal_rank, 6),
                    reciprocal_rank_full=round(score.reciprocal_rank_full, 6),
                    shared_matches=score.shared,
                    matched_at_1=at_1.matched,
                    optional_expected=score.optional,
                    optional_matched=score.optional_matched,
                )
            )
        for group in groups:
            # Keep the search and option that carried the group furthest.
            result.expected.append(
                _for_group(
                    group,
                    [
                        attribute_stage(
                            record, option, summary_keys, summary_accessions
                        )
                        for record in records
                        for option in group.options
                    ],
                )
            )
    return result


def load_suite(
    root: Path, specs: Sequence[DatasetSpec] = DEVELOPMENT_SUITE
) -> list[tuple[DatasetSpec, DatasetProvenance, list[tuple[RetrievalCase, date]]]]:
    """Load datasets in order and skip a question an earlier dataset already asked."""
    seen: dict[tuple[str, str, date], str] = {}
    loaded = []
    for spec in specs:
        cases_path, fixtures = root / spec.cases, root / spec.fixtures
        try:
            data = cases_path.read_bytes()
            dataset = RetrievalDataset.model_validate_json(data)
            manifest = _sha256(fixtures / "manifest.json")
        except (OSError, ValidationError) as exc:
            raise EvaluationError(f"Cannot read the {spec.name} dataset.") from exc
        used, duplicates, unannotated = [], [], []
        for case in dataset.cases:
            as_of = case.as_of or dataset.as_of
            key = _question_key(case.company, case.question, as_of)
            if key in seen:
                duplicates.append(f"{case.id} (repeats {seen[key]})")
                continue
            seen[key] = f"{spec.name}:{case.id}"
            if not evidence_groups(case) and not case.expect_no_passages:
                unannotated.append(case.id)
                continue
            used.append((case, as_of))
        provenance = DatasetProvenance(
            name=spec.name,
            cases_path=spec.cases,
            cases_sha256=_text_sha256(data),
            fixtures_path=spec.fixtures,
            fixture_manifest_sha256=manifest,
            corpus=spec.corpus,
            as_of=dataset.as_of,
            cases_total=len(dataset.cases),
            answerable=sum(not case.expect_no_passages for case, _ in used),
            negative=sum(case.expect_no_passages for case, _ in used),
            skipped_unannotated=unannotated,
            skipped_duplicates=duplicates,
        )
        loaded.append((spec, provenance, used))
    return loaded


def _percentile(values: list[float], percent: int) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(ceil(len(ordered) * percent / 100) - 1, 0)], 3)


def summarize(cases: Sequence[CaseResult], *, searched_only: bool = False) -> Metrics:
    """Macro-average over filing queries; micro recall pools all required groups.

    With searched_only, filing queries the plan never ran are left out, which
    separates retrieval quality from planning and filing-selection losses.

    Extraction coverage is the share of required groups with at least one
    option in the extracted passages, over the groups whose extraction could be
    checked. Recall given extractable divides the required groups retrieved in
    the top k by the extractable ones, so parser losses do not count against
    the ranker.
    """
    answerable = [case for case in cases if case.kind == "answerable"]
    queries = [
        query
        for case in answerable
        for query in case.filing_queries
        if not (searched_only and query.path == "not_searched")
    ]
    expected = sum(query.expected for query in queries)
    outcomes = [
        outcome
        for case in answerable
        for outcome in case.expected
        if not (searched_only and outcome.stage == "not_searched")
    ]
    required = [o for o in outcomes if o.required]
    extractable = sum(o.extractable is True for o in required)
    unknown = sum(o.extractable is None for o in required)
    retrieved = sum(o.stage in RETRIEVED_STAGES for o in required)

    def ratio(numerator: int, denominator: int) -> float | None:
        return round(numerator / denominator, 4) if denominator else None

    def mean(values: list[float]) -> float | None:
        return round(fmean(values), 4) if values else None

    return Metrics(
        cases=len(answerable),
        filing_queries=len(queries),
        expected_passages=expected,
        matched_passages=sum(q.matched for q in queries),
        recall_at_k=mean([q.recall for q in queries]),
        micro_recall_at_k=round(sum(q.matched for q in queries) / expected, 4)
        if expected
        else None,
        precision_at_k=mean([q.precision for q in queries]),
        mrr_at_k=mean([q.reciprocal_rank for q in queries]),
        mrr_full=mean([q.reciprocal_rank_full for q in queries]),
        hit_rate_at_k=mean([float(q.matched > 0) for q in queries]),
        recall_at_1=mean([(q.matched_at_1 or 0) / q.expected for q in queries]),
        complete_at_k=mean([float(q.matched == q.expected) for q in queries]),
        required_groups=len(required),
        extractable_groups=extractable,
        extraction_unknown=unknown,
        extraction_coverage=ratio(extractable, len(required) - unknown),
        retrieved_groups=retrieved,
        recall_given_extractable=ratio(retrieved, extractable),
        optional_groups=len(outcomes) - len(required),
        optional_retrieved=sum(
            o.stage in RETRIEVED_STAGES for o in outcomes if not o.required
        ),
    )


def _stage_counts(cases: Sequence[CaseResult]) -> dict[str, int]:
    counts = Counter(
        outcome.stage for case in cases for outcome in case.expected if outcome.required
    )
    return {stage: counts.get(stage, 0) for stage in STAGES}


def implementation_fingerprint(sources: dict[str, str]) -> str:
    """One SHA-256 over the sorted file paths and their normalised hashes."""
    listing = "".join(f"{name}\0{digest}\n" for name, digest in sorted(sources.items()))
    return hashlib.sha256(listing.encode()).hexdigest()


def _implementation(root: Path) -> Implementation:
    sources = {
        name: _sha256(root / name)
        for name in IMPLEMENTATION_FILES
        if (root / name).is_file()
    }
    return Implementation(
        fingerprint=implementation_fingerprint(sources),
        source_sha256=sources,
        python=platform.python_version(),
        platform=platform.platform(terse=True),
    )


def evaluate_retrieval(
    root: Path,
    specs: Sequence[DatasetSpec] = DEVELOPMENT_SUITE,
    *,
    case_ids: set[str] | None = None,
    label: str | None = None,
    retriever: RetrievalMethod = "keyword",
) -> RetrievalReport:
    results: list[CaseResult] = []
    provenance = []
    for spec, record, cases in load_suite(root, specs):
        provenance.append(record)
        source = FixtureSecSource(root / spec.fixtures)
        for case, as_of in cases:
            if case_ids and case.id not in case_ids:
                continue
            results.append(
                evaluate_case(case, spec.name, spec.corpus, as_of, source, retriever)
            )

    negatives = [case.negative for case in results if case.negative is not None]
    timed = [case.latency for case in results]
    metrics = {
        "all": summarize(results),
        "full_filings": summarize([c for c in results if c.corpus == "full"]),
        "excerpt_fixtures": summarize([c for c in results if c.corpus == "excerpt"]),
        "full_filings_searched_only": summarize(
            [c for c in results if c.corpus == "full"], searched_only=True
        ),
    }
    metrics.update(
        {
            name: summarize([c for c in results if c.dataset == name])
            for name in dict.fromkeys(case.dataset for case in results)
        }
    )
    return RetrievalReport(
        label=label,
        retriever=retriever,
        generated_at=datetime.now(UTC),
        disclosures=list(DISCLOSURES),
        implementation=_implementation(root),
        datasets=provenance,
        metrics=metrics,
        stages={
            "all": _stage_counts(results),
            "full_filings": _stage_counts([c for c in results if c.corpus == "full"]),
            "excerpt_fixtures": _stage_counts(
                [c for c in results if c.corpus == "excerpt"]
            ),
        },
        query_paths=dict(
            sorted(
                Counter(
                    query.path for case in results for query in case.filing_queries
                ).items()
            )
        ),
        negatives=NegativeSummary(
            cases=len(negatives),
            searched=sum(item.searched_filings > 0 for item in negatives),
            returned_passages=sum(item.retrieved_passages > 0 for item in negatives),
            sent_to_summary=sum(item.summary_passages > 0 for item in negatives),
            reported_complete=sum(
                item.report_status == "complete" for item in negatives
            ),
        ),
        latency=LatencySummary(
            cases=len(timed),
            total_median_ms=round(median(t.total_ms for t in timed), 3)
            if timed
            else None,
            total_p95_ms=_percentile([t.total_ms for t in timed], 95),
            extraction_median_ms=round(median(t.extraction_ms for t in timed), 3)
            if timed
            else None,
            extraction_p95_ms=_percentile([t.extraction_ms for t in timed], 95),
            ranking_median_ms=round(median(t.ranking_ms for t in timed), 3)
            if timed
            else None,
            ranking_p95_ms=_percentile([t.ranking_ms for t in timed], 95),
        ),
        cases=results,
    )


# Fields added after the first baseline stay out of the regression check, so a
# saved baseline keeps its meaning. Recall@1 and completeness follow from the
# per-query ranks and matches, which the check already compares.
_ADDED_METRICS = {
    "recall_at_1",
    "complete_at_k",
    "required_groups",
    "extractable_groups",
    "extraction_unknown",
    "extraction_coverage",
    "retrieved_groups",
    "recall_given_extractable",
    "optional_groups",
    "optional_retrieved",
}
_ADDED_CASE_FIELDS = {
    "latency": True,
    "filing_queries": {
        "__all__": {"matched_at_1", "optional_expected", "optional_matched"}
    },
    "expected": {"__all__": {"facet", "required", "extractable", "annotated_gap"}},
}


def quality_view(report: RetrievalReport) -> dict[str, object]:
    """The deterministic part of a report, compared by the regression check."""
    return {
        "k": report.k,
        "datasets": [
            item.model_dump(mode="json", exclude={"fixtures_path", "cases_path"})
            for item in report.datasets
        ],
        "metrics": {
            name: value.model_dump(mode="json", exclude=_ADDED_METRICS)
            for name, value in report.metrics.items()
        },
        "stages": report.stages,
        "query_paths": report.query_paths,
        "negatives": report.negatives.model_dump(mode="json"),
        "cases": [
            case.model_dump(mode="json", exclude=_ADDED_CASE_FIELDS)
            for case in report.cases
        ],
    }


def compare_reports(current: RetrievalReport, baseline: RetrievalReport) -> list[str]:
    """Describe how retrieval quality differs from a saved baseline."""
    now, before = quality_view(current), quality_view(baseline)
    differences = [
        f"{key} changed" for key in now if key != "cases" and now[key] != before[key]
    ]
    old_cases = {(c["dataset"], c["case_id"]): c for c in before["cases"]}
    new_cases = {(c["dataset"], c["case_id"]): c for c in now["cases"]}
    for key in sorted(old_cases.keys() | new_cases.keys()):
        if old_cases.get(key) != new_cases.get(key):
            differences.append(f"case {key[0]}:{key[1]} changed")
    return differences


def _format(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.3f}"


def render_markdown(report: RetrievalReport) -> str:
    lines = [
        f"# Retrieval evaluation: {report.label or 'unlabelled run'} "
        f"({report.retriever}, k={report.k})",
        "",
        "| Scope | Cases | Filing queries | Annotations found | Recall@4 "
        "| Micro recall@4 | Annotated precision@4 | MRR@4 | MRR (full ranking) "
        "| Hit rate@4 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, item in report.metrics.items():
        lines.append(
            f"| {name} | {item.cases} | {item.filing_queries} | "
            f"{item.matched_passages}/{item.expected_passages} | "
            f"{_format(item.recall_at_k)} | "
            f"{_format(item.micro_recall_at_k)} | {_format(item.precision_at_k)} | "
            f"{_format(item.mrr_at_k)} | {_format(item.mrr_full)} | "
            f"{_format(item.hit_rate_at_k)} |"
        )
    lines += [
        "",
        "Evidence coverage over required groups (extraction checked separately "
        "from ranking):",
        "",
        "| Scope | Required groups | Extraction unknown | Extractable "
        "| Extraction coverage | Retrieved in top k | Recall given extractable "
        "| Optional retrieved |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, item in report.metrics.items():
        if item.required_groups is None:
            continue
        checked = item.required_groups - (item.extraction_unknown or 0)
        lines.append(
            f"| {name} | {item.required_groups} | {item.extraction_unknown} | "
            f"{item.extractable_groups}/{checked} | "
            f"{_format(item.extraction_coverage)} | "
            f"{item.retrieved_groups}/{item.extractable_groups} | "
            f"{_format(item.recall_given_extractable)} | "
            f"{item.optional_retrieved}/{item.optional_groups} |"
        )
    lines += ["", "| Stage | " + " | ".join(report.stages) + " |"]
    lines.append("| --- |" + " ---: |" * len(report.stages))
    for stage in STAGES:
        lines.append(
            f"| {stage} | "
            + " | ".join(str(report.stages[scope][stage]) for scope in report.stages)
            + " |"
        )
    n = report.negatives
    t = report.latency
    lines += [
        "",
        f"Query paths: {report.query_paths}",
        f"Negative cases: {n.cases}; ran a filing search: {n.searched}; returned passages: {n.returned_passages}; "
        f"passages sent to summary: {n.sent_to_summary}; reported complete: "
        f"{n.reported_complete}.",
        f"Latency per case: median {t.total_median_ms} ms, p95 {t.total_p95_ms} ms "
        f"(extraction median {t.extraction_median_ms} ms, p95 {t.extraction_p95_ms} "
        f"ms; ranking median {t.ranking_median_ms} ms, p95 {t.ranking_p95_ms} ms).",
        "",
        "Disclosures:",
        *[f"- {item}" for item in report.disclosures],
    ]
    misses = [
        (case, outcome)
        for case in report.cases
        for outcome in case.expected
        if outcome.required and outcome.stage not in RETRIEVED_STAGES
    ]
    if misses:
        lines += [
            "",
            "| Case | Stage | Best rank | Detail | Annotation |",
            "| --- | --- | ---: | --- | --- |",
        ]
        for case, outcome in misses:
            lines.append(
                f"| {case.dataset}:{case.case_id} | {outcome.stage} | "
                f"{outcome.best_rank or ''} | {outcome.detail or ''} | "
                f"{outcome.contains} |"
            )
    return "\n".join(lines) + "\n"
