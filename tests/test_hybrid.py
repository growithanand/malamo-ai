from datetime import date

import httpx
import pytest

from malamo.embeddings import (
    EmbeddingBudget,
    EmbeddingCache,
    EmbeddingError,
    GeminiEmbedder,
    normalise,
    use_embedder,
)
from malamo.evidence import FilingPassage, Issuer
from malamo.filings import (
    FUSION_DEPTH,
    RRF_K,
    _component_ranking,
    rank_passages,
    rank_passages_hybrid,
    record_fusion,
    retrieval_method,
    use_retrieval_method,
)
from malamo.retrieval_eval import attribute_stage
from malamo.retrieval_trace import FilingRetrieval, record_retrieval

ISSUER = Issuer(ticker="ACME", cik=1, name="Acme Corp")
URL = "https://www.sec.gov/Archives/edgar/data/1/acme-10k.htm"
QUESTION = "What drove cloud revenue?"


def passage(number, text, section="management_discussion"):
    return FilingPassage(
        id=f"P{number}", section=section, url=f"{URL}#p{number}", text=text
    )


class FakeEmbedder:
    provider, model, dimensions = "fake", "fake", 2

    def __init__(self, vectors):
        self.vectors = vectors

    def embed(self, inputs):
        return [normalise(self.vectors[item.text], 2) for item in inputs]


PASSAGES = [
    passage(0, "Cloud revenue grew on cloud demand."),
    passage(1, "Cloud revenue rose."),
    passage(2, "Weather was mild."),
    passage(3, "Customers prefer subscriptions."),
]
VECTORS = {
    QUESTION: [1, 0],
    PASSAGES[0].text: [0.2, 1],
    PASSAGES[1].text: [0.5, 1],
    PASSAGES[2].text: [0.1, 1],
    PASSAGES[3].text: [1, 0.1],
}


def traced(method, passages, question=QUESTION, vectors=VECTORS, **options):
    record = FilingRetrieval(
        "0000000001-25-000001", URL, date(2024, 12, 31), question, question, passages, 0
    )
    with (
        use_embedder(FakeEmbedder(vectors)),
        use_retrieval_method(method),
        record_fusion() as log,
        record_retrieval() as trace,
    ):
        trace.current = record
        selected = rank_passages(passages, question, ISSUER, **options)
    return selected, record.attempts[-1], log


def test_rrf_scores_order_and_provenance():
    selected, attempt, [entry] = traced("hybrid_keyword_dense", PASSAGES)
    # Keyword keeps P0, P1 (its cutoff drops P2, P3); dense ranks P3, P1, P0, P2.
    assert entry["candidates"] == [2, 4] and entry["overlap_at_depth"] == 2
    scores = {item.passage_id: item.score for item in attempt.ranked}
    assert scores["P0"] == pytest.approx(1 / (RRF_K + 1) + 1 / (RRF_K + 3))
    assert scores["P1"] == pytest.approx(1 / (RRF_K + 2) + 1 / (RRF_K + 2))
    assert scores["P3"] == pytest.approx(1 / (RRF_K + 1))
    assert [p.id for p in selected] == ["P0", "P1", "P3", "P2"]
    # The original passage objects come back: sections, URLs and anchors unchanged.
    assert all(any(p is q for q in PASSAGES) for p in selected)


def test_dense_candidates_are_not_filtered_lexically():
    # P3 shares no query term, so the keyword ranker drops it; fusion keeps it.
    alone, _, _ = traced("keyword", PASSAGES)
    assert "P3" not in [p.id for p in alone]
    fused, _, _ = traced("hybrid_keyword_dense", PASSAGES)
    assert "P3" in [p.id for p in fused]


def test_components_run_exactly_as_alone():
    for method in ("keyword", "bm25_rules_overlap_boosts", "dense"):
        alone, attempt, _ = traced(method, PASSAGES, preferred={"P2"})
        with use_embedder(FakeEmbedder(VECTORS)):
            component = _component_ranking(
                method,
                PASSAGES,
                QUESTION,
                ISSUER,
                preferred={"P2"},
                sections=None,
                original_question=None,
            )
        assert [r.passage_id for r in component.ranked] == [
            r.passage_id for r in attempt.ranked
        ]
        assert component.excluded == attempt.excluded
    # Keyword priority survives fusion as the first keyword candidate.
    selected, attempt, _ = traced("hybrid_keyword_dense", PASSAGES, preferred={"P2"})
    assert "P2" in [p.id for p in selected]
    assert next(r for r in attempt.ranked if r.passage_id == "P2").preferred


def test_ties_break_on_best_rank_then_document_order():
    texts = [f"Cloud revenue item {n}." for n in range(4)]
    passages = [passage(n, text) for n, text in enumerate(texts)]
    vectors = {QUESTION: [1, 0]} | {text: [1, 0] for text in texts}
    first, _, _ = traced("hybrid_keyword_dense", passages, vectors=vectors)
    second, _, _ = traced("hybrid_keyword_dense", passages, vectors=vectors)
    assert [p.id for p in first] == [p.id for p in second] == ["P0", "P1", "P2", "P3"]


def test_depth_sections_and_duplicate_ids():
    passages = [passage(n, f"Cloud revenue note {n}.") for n in range(FUSION_DEPTH + 5)]
    passages.append(passage(99, "Cloud revenue in the business overview.", "business"))
    vectors = {QUESTION: [1, 0]} | {
        p.text: [1, n / 100] for n, p in enumerate(passages)
    }
    question = "What drove cloud revenue in MD&A?"
    vectors[question] = [1, 0]
    _, attempt, [entry] = traced(
        "hybrid_bm25f_dense", passages, question=question, vectors=vectors
    )
    assert max(entry["candidates"]) == FUSION_DEPTH
    assert attempt.excluded["P99"] == "section_filter"
    assert "fusion_depth" in set(attempt.excluded.values())
    with pytest.raises(ValueError):
        rank_passages_hybrid(
            [passages[0], passages[0]],
            QUESTION,
            ISSUER,
            components=("keyword", "dense"),
        )


def test_passages_outside_depth_are_attributed_to_ranking():
    passages = [passage(n, f"Cloud revenue note {n}.") for n in range(FUSION_DEPTH + 5)]
    vectors = {QUESTION: [1, 0]} | {p.text: [1, n / 10] for n, p in enumerate(passages)}
    record = FilingRetrieval(
        "0000000001-25-000001", URL, date(2024, 12, 31), QUESTION, QUESTION, passages, 0
    )
    record.after_section_filter = [p.id for p in passages]
    with (
        use_embedder(FakeEmbedder(vectors)),
        use_retrieval_method("hybrid_keyword_dense"),
        record_retrieval() as trace,
    ):
        trace.current = record
        record.selected = [p.id for p in rank_passages(passages, QUESTION, ISSUER)]
    from malamo.evaluation import ExpectedPassage

    excluded = next(
        pid
        for pid, why in record.attempts[-1].excluded.items()
        if why == "fusion_depth"
    )
    text = next(p.text for p in passages if p.id == excluded)
    outcome = attribute_stage(
        record,
        ExpectedPassage(
            accession=record.accession, section="management_discussion", contains=text
        ),
        set(),
        set(),
    )
    assert outcome.stage == "ranking"
    assert "candidate depth" in outcome.detail


def test_missing_cached_embedding_stops_without_a_request(tmp_path):
    def refuse(request):
        pytest.fail("A cache-only embedder sent a request.")

    embedder = GeminiEmbedder(
        "cache-only-no-requests",
        dimensions=128,
        cache=EmbeddingCache(tmp_path),
        budget=EmbeddingBudget(0, 0),
        transport=httpx.MockTransport(refuse),
    )
    with (
        use_embedder(embedder),
        use_retrieval_method("hybrid_keyword_dense"),
        pytest.raises(EmbeddingError, match="budget"),
    ):
        rank_passages(PASSAGES, QUESTION, ISSUER)
    assert embedder.usage.requests == embedder.usage.attempts == 0


def test_hybrids_are_opt_in():
    assert retrieval_method() == "keyword"


HYBRID_RECORDS = {
    "2026-12-09-hybrid.json": (
        "89b56c8757da8c7b3ec41749db5907b97f34bb777decca5b18ccfd50e8b874ef"
    ),
    "2026-12-09-hybrid-H1.json": (
        "476cbe5d9eee74986d81c0dbee1d6c81c9c1fe26715fad3e9bdee03265721e1e"
    ),
    "2026-12-09-hybrid-H2.json": (
        "582294055adc9b1e73704ac7f9977cbafae4ad5e192cfc64f4709bb119521233"
    ),
}


def test_hybrid_records_are_preserved_and_cache_only():
    # Records for ADR 0010. Write a new record instead of editing these.
    import json
    from pathlib import Path

    from malamo.retrieval_eval import RetrievalReport, _sha256

    folder = Path(__file__).resolve().parents[1] / "evals/results/retrieval-experiments"
    for name, digest in HYBRID_RECORDS.items():
        assert _sha256(folder / name) == digest
    record = json.loads((folder / "2026-12-09-hybrid.json").read_text())
    assert record["fusion"]["k"] == RRF_K and record["fusion"]["tuned"] is False
    assert record["fusion"]["depth_per_retriever"] == FUSION_DEPTH
    assert record["embedding_cache"]["requests"] == 0
    assert all(not p["comparison"]["plan_divergences"] for p in record["pairs"])
    for name, retriever in (
        ("H1", "hybrid_keyword_dense"),
        ("H2", "hybrid_bm25f_dense"),
    ):
        report = RetrievalReport.model_validate_json(
            (folder / f"2026-12-09-hybrid-{name}.json").read_bytes()
        )
        assert report.retriever == retriever
