"""Compare two retrieval reports produced on the same frozen cases.

Both reports come from ``evaluate_retrieval`` with the local rule planner, so
any difference in what was retrieved comes from the passage ranker. The
comparison checks that assumption: it refuses reports built from different
datasets and lists every case whose plan differs, so planning losses are not
counted as ranking gains or regressions.
"""

from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from statistics import median
from typing import Literal

from pydantic import BaseModel

from malamo.evaluation import EvaluationError
from malamo.retrieval_eval import (
    STAGES,
    CaseResult,
    FilingQueryScore,
    Metrics,
    RetrievalReport,
    _percentile,
)

type Change = Literal["improved", "regressed", "unchanged"]
SCOPE_ORDER = ("all", "full_filings", "full_filings_searched_only", "excerpt_fixtures")


class MetricPair(BaseModel):
    baseline: float | None
    candidate: float | None
    delta: float | None


class ScopeComparison(BaseModel):
    scope: str
    filing_queries: int
    expected_passages: int
    baseline_found: int
    candidate_found: int
    recall_at_1: MetricPair
    recall_at_k: MetricPair
    micro_recall_at_k: MetricPair
    precision_at_k: MetricPair
    mrr_at_k: MetricPair
    mrr_full: MetricPair
    hit_rate_at_k: MetricPair
    complete_at_k: MetricPair


class QueryChange(BaseModel):
    dataset: str
    case_id: str
    accession: str
    occurrence: int
    question: str
    expected: int
    baseline_matched: int
    candidate_matched: int
    baseline_reciprocal_rank: float
    candidate_reciprocal_rank: float
    change: Change


class AnnotationChange(BaseModel):
    dataset: str
    case_id: str
    contains: str
    baseline_stage: str
    candidate_stage: str
    baseline_rank: int | None
    candidate_rank: int | None


class NegativeCase(BaseModel):
    dataset: str
    case_id: str
    question: str
    retrieved_passages: int
    summary_passages: int
    report_status: str


class NegativeComparison(BaseModel):
    cases: int
    searched: int
    baseline_returned_passages: int
    candidate_returned_passages: int
    baseline_reported_complete: int
    candidate_reported_complete: int
    candidate_cases_with_passages: list[NegativeCase]


class LatencyStats(BaseModel):
    ranking_median_ms: float | None
    ranking_p95_ms: float | None
    retrieval_median_ms: float | None
    retrieval_p95_ms: float | None
    total_median_ms: float | None
    total_p95_ms: float | None


class CaseCompleteness(BaseModel):
    cases: int
    baseline_complete: int
    candidate_complete: int


class RetrieverComparison(BaseModel):
    schema_version: Literal[1] = 1
    generated_at: datetime
    k: int
    baseline_retriever: str
    candidate_retriever: str
    baseline_fingerprint: str
    candidate_fingerprint: str
    dataset_hashes: dict[str, str]
    plan_divergences: list[str]
    scopes: list[ScopeComparison]
    case_completeness: dict[str, CaseCompleteness]
    stages: dict[str, dict[str, int]]
    query_changes: dict[Change, int]
    changed_queries: list[QueryChange]
    annotation_changes: list[AnnotationChange]
    negatives: NegativeComparison
    latency: dict[str, LatencyStats]
    disclosures: list[str]


DISCLOSURES = (
    "Both runs use the development benchmark. Every dataset informed earlier "
    "fixes to the keyword ranker, so the comparison favours it and is not an "
    "unseen test.",
    "BM25 uses the standard parameters k1=1.2 and b=0.75 without tuning.",
    "Both rankers receive identical candidate passages, tokens, stop words, query "
    "normalisation and explicitly requested sections. BM25 omits the keyword "
    "ranker's overlap cutoff, broad-topic section filter, priority for attributed "
    "management explanations and phrase bonuses.",
    "Annotated precision is a lower bound: unmarked passages can be relevant.",
    "Latency is wall-clock time from one sequential run on one machine. Extraction "
    "dominates and is the same code for both rankers.",
)


def _pair(before: float | None, after: float | None) -> MetricPair:
    delta = None if before is None or after is None else round(after - before, 4)
    return MetricPair(baseline=before, candidate=after, delta=delta)


def _scope(name: str, before: Metrics, after: Metrics) -> ScopeComparison:
    return ScopeComparison(
        scope=name,
        filing_queries=before.filing_queries,
        expected_passages=before.expected_passages,
        baseline_found=before.matched_passages,
        candidate_found=after.matched_passages,
        **{
            field: _pair(getattr(before, field), getattr(after, field))
            for field in (
                "recall_at_1",
                "recall_at_k",
                "micro_recall_at_k",
                "precision_at_k",
                "mrr_at_k",
                "mrr_full",
                "hit_rate_at_k",
                "complete_at_k",
            )
        },
    )


def _queries(
    case: CaseResult,
) -> dict[tuple[str, int], FilingQueryScore]:
    seen: Counter[str] = Counter()
    keyed = {}
    for query in case.filing_queries:
        keyed[(query.accession, seen[query.accession])] = query
        seen[query.accession] += 1
    return keyed


def _change(before: FilingQueryScore, after: FilingQueryScore) -> Change:
    old = (before.matched, before.reciprocal_rank)
    new = (after.matched, after.reciprocal_rank)
    if new == old:
        return "unchanged"
    return "improved" if new > old else "regressed"


def _complete(case: CaseResult) -> bool:
    return bool(case.expected) and all(
        outcome.stage == "selected_for_summary" for outcome in case.expected
    )


def _latency(cases: Sequence[CaseResult]) -> LatencyStats:
    def stats(value: Callable[[CaseResult], float]) -> tuple[float | None, ...]:
        values = [value(case) for case in cases]
        middle = round(median(values), 3) if values else None
        return middle, _percentile(values, 95)

    ranking = stats(lambda case: case.latency.ranking_ms)
    retrieval = stats(lambda case: case.latency.extraction_ms + case.latency.ranking_ms)
    total = stats(lambda case: case.latency.total_ms)
    return LatencyStats(
        ranking_median_ms=ranking[0],
        ranking_p95_ms=ranking[1],
        retrieval_median_ms=retrieval[0],
        retrieval_p95_ms=retrieval[1],
        total_median_ms=total[0],
        total_p95_ms=total[1],
    )


def compare_retrievers(
    baseline: RetrievalReport,
    candidate: RetrievalReport,
    *,
    disclosures: Sequence[str] = DISCLOSURES,
) -> RetrieverComparison:
    hashes = {item.name: item.cases_sha256 for item in baseline.datasets}
    if [
        item.model_dump(exclude={"cases_path", "fixtures_path"})
        for item in baseline.datasets
    ] != [
        item.model_dump(exclude={"cases_path", "fixtures_path"})
        for item in candidate.datasets
    ]:
        raise EvaluationError("The reports were not built from the same datasets.")
    if baseline.k != candidate.k:
        raise EvaluationError("The reports use different evidence budgets.")
    before_cases = {(c.dataset, c.case_id): c for c in baseline.cases}
    after_cases = {(c.dataset, c.case_id): c for c in candidate.cases}
    if before_cases.keys() != after_cases.keys():
        raise EvaluationError("The reports do not contain the same cases.")

    divergences = []
    changes: list[QueryChange] = []
    counts: Counter[Change] = Counter({"improved": 0, "regressed": 0, "unchanged": 0})
    annotations = []
    completeness: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    for key, before in before_cases.items():
        after = after_cases[key]
        label = f"{key[0]}:{key[1]}"
        old_paths = [
            (q.accession, q.path == "not_searched") for q in before.filing_queries
        ]
        new_paths = [
            (q.accession, q.path == "not_searched") for q in after.filing_queries
        ]
        if before.tools != after.tools or old_paths != new_paths:
            divergences.append(label)
        if before.kind == "answerable":
            for scope in ("all", before.corpus, before.dataset):
                tally = completeness[scope]
                tally[0] += 1
                tally[1] += _complete(before)
                tally[2] += _complete(after)
        old_queries, new_queries = _queries(before), _queries(after)
        for query_key, old in old_queries.items():
            new = new_queries.get(query_key)
            if new is None:
                continue
            change = _change(old, new)
            counts[change] += 1
            if change != "unchanged":
                changes.append(
                    QueryChange(
                        dataset=key[0],
                        case_id=key[1],
                        accession=query_key[0],
                        occurrence=query_key[1],
                        question=before.question,
                        expected=old.expected,
                        baseline_matched=old.matched,
                        candidate_matched=new.matched,
                        baseline_reciprocal_rank=old.reciprocal_rank,
                        candidate_reciprocal_rank=new.reciprocal_rank,
                        change=change,
                    )
                )
        for old, new in zip(before.expected, after.expected, strict=True):
            if (old.stage, old.best_rank) != (new.stage, new.best_rank):
                annotations.append(
                    AnnotationChange(
                        dataset=key[0],
                        case_id=key[1],
                        contains=old.contains,
                        baseline_stage=old.stage,
                        candidate_stage=new.stage,
                        baseline_rank=old.best_rank,
                        candidate_rank=new.best_rank,
                    )
                )

    scopes = [
        _scope(name, baseline.metrics[name], candidate.metrics[name])
        for name in [*SCOPE_ORDER, *baseline.metrics]
        if name in baseline.metrics and name in candidate.metrics
    ]
    scopes = list({scope.scope: scope for scope in scopes}.values())
    negatives = [c for c in candidate.cases if c.negative is not None]
    return RetrieverComparison(
        generated_at=datetime.now(UTC),
        k=baseline.k,
        baseline_retriever=baseline.retriever,
        candidate_retriever=candidate.retriever,
        baseline_fingerprint=baseline.implementation.fingerprint,
        candidate_fingerprint=candidate.implementation.fingerprint,
        dataset_hashes=hashes,
        plan_divergences=divergences,
        scopes=scopes,
        case_completeness={
            scope: CaseCompleteness(
                cases=tally[0], baseline_complete=tally[1], candidate_complete=tally[2]
            )
            for scope, tally in completeness.items()
        },
        stages={
            baseline.retriever: baseline.stages["all"],
            candidate.retriever: candidate.stages["all"],
        },
        query_changes=dict(counts),
        changed_queries=changes,
        annotation_changes=annotations,
        negatives=NegativeComparison(
            cases=candidate.negatives.cases,
            searched=candidate.negatives.searched,
            baseline_returned_passages=baseline.negatives.returned_passages,
            candidate_returned_passages=candidate.negatives.returned_passages,
            baseline_reported_complete=baseline.negatives.reported_complete,
            candidate_reported_complete=candidate.negatives.reported_complete,
            candidate_cases_with_passages=[
                NegativeCase(
                    dataset=case.dataset,
                    case_id=case.case_id,
                    question=case.question,
                    retrieved_passages=case.negative.retrieved_passages,
                    summary_passages=case.negative.summary_passages,
                    report_status=case.negative.report_status,
                )
                for case in negatives
                if case.negative is not None and case.negative.retrieved_passages
            ],
        ),
        latency={
            baseline.retriever: _latency(baseline.cases),
            candidate.retriever: _latency(candidate.cases),
        },
        disclosures=list(disclosures),
    )


def _number(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.3f}"


def _delta(value: float | None) -> str:
    return "n/a" if value is None else f"{value:+.3f}"


def render_comparison(comparison: RetrieverComparison) -> str:
    a, b = comparison.baseline_retriever, comparison.candidate_retriever
    lines = [
        f"# Retriever comparison: {a} (A) vs {b} (B), k={comparison.k}",
        "",
        f"Plan divergences: {len(comparison.plan_divergences)}"
        + (
            f" ({', '.join(comparison.plan_divergences)})"
            if comparison.plan_divergences
            else ""
        ),
        "",
        "| Scope | Queries | Found A | Found B | R@1 A | R@1 B | R@4 A | R@4 B | Delta R@4 "
        "| Micro R@4 A | Micro R@4 B | P@4 A | P@4 B | MRR@4 A | MRR@4 B | Complete A | Complete B |",
        "| --- |" + " ---: |" * 16,
    ]
    for s in comparison.scopes:
        lines.append(
            f"| {s.scope} | {s.filing_queries} | {s.baseline_found}/{s.expected_passages} | "
            f"{s.candidate_found}/{s.expected_passages} | "
            f"{_number(s.recall_at_1.baseline)} | {_number(s.recall_at_1.candidate)} | "
            f"{_number(s.recall_at_k.baseline)} | {_number(s.recall_at_k.candidate)} | "
            f"{_delta(s.recall_at_k.delta)} | "
            f"{_number(s.micro_recall_at_k.baseline)} | {_number(s.micro_recall_at_k.candidate)} | "
            f"{_number(s.precision_at_k.baseline)} | {_number(s.precision_at_k.candidate)} | "
            f"{_number(s.mrr_at_k.baseline)} | {_number(s.mrr_at_k.candidate)} | "
            f"{_number(s.complete_at_k.baseline)} | {_number(s.complete_at_k.candidate)} |"
        )
    lines += [
        "",
        "Cases whose every annotation reached the summary evidence:",
        "",
        "| Scope | Answerable cases | A | B |",
        "| --- | ---: | ---: | ---: |",
    ]
    for scope, item in comparison.case_completeness.items():
        lines.append(
            f"| {scope} | {item.cases} | {item.baseline_complete} | {item.candidate_complete} |"
        )
    lines += ["", f"| Stage | {a} | {b} |", "| --- | ---: | ---: |"]
    for stage in STAGES:
        lines.append(
            f"| {stage} | {comparison.stages[a][stage]} | {comparison.stages[b][stage]} |"
        )
    n = comparison.negatives
    lines += [
        "",
        f"Filing queries: {comparison.query_changes}",
        f"Negative cases: {n.cases} ({n.searched} ran a filing search). Returned passages: "
        f"A {n.baseline_returned_passages}, B {n.candidate_returned_passages}. "
        f"Reported complete: A {n.baseline_reported_complete}, B {n.candidate_reported_complete}.",
        "",
        "| Latency (ms) | Ranking median | Ranking p95 | Retrieval median | Retrieval p95 "
        "| Case median | Case p95 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, t in comparison.latency.items():
        lines.append(
            f"| {name} | {t.ranking_median_ms} | {t.ranking_p95_ms} | "
            f"{t.retrieval_median_ms} | {t.retrieval_p95_ms} | "
            f"{t.total_median_ms} | {t.total_p95_ms} |"
        )
    if comparison.changed_queries:
        lines += [
            "",
            "| Change | Case | Matched A->B | RR A->B | Question |",
            "| --- | --- | ---: | ---: | --- |",
        ]
        for q in sorted(
            comparison.changed_queries, key=lambda q: (q.change, q.dataset, q.case_id)
        ):
            lines.append(
                f"| {q.change} | {q.dataset}:{q.case_id} | "
                f"{q.baseline_matched}->{q.candidate_matched} of {q.expected} | "
                f"{q.baseline_reciprocal_rank:.2f}->{q.candidate_reciprocal_rank:.2f} | {q.question} |"
            )
    if n.candidate_cases_with_passages:
        lines += [
            "",
            f"Negative cases where {b} returned passages:",
            "",
            "| Case | Passages | Sent to summary | Report status | Question |",
            "| --- | ---: | ---: | --- | --- |",
        ]
        for c in n.candidate_cases_with_passages:
            lines.append(
                f"| {c.dataset}:{c.case_id} | {c.retrieved_passages} | "
                f"{c.summary_passages} | {c.report_status} | {c.question} |"
            )
    lines += ["", "Disclosures:", *[f"- {item}" for item in comparison.disclosures]]
    return "\n".join(lines) + "\n"
