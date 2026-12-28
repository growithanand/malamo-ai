"""Hybrid retrieval (H1) inside the adaptive agent's filing search."""

import hashlib
import threading

from test_agent_regressions import start

from malamo.agent_store import RunStore
from malamo.agent_tools import SemanticSearch
from malamo.embeddings import (
    EmbeddingCache,
    EmbeddingError,
    EmbeddingUsage,
    GeminiEmbedder,
    normalise,
)

QUESTION = "What did Microsoft say drove cash from operations in fiscal 2025?"


def vector(text, dimensions=8):
    digest = hashlib.shake_256(text.encode()).digest(dimensions)
    return normalise([b - 128 for b in digest], dimensions)


class HashEmbedder:
    provider, model, dimensions = "fake", "fake", 8

    def __init__(self, fail=False, hold=None):
        self.fail, self.hold = fail, hold
        self.usage = EmbeddingUsage()

    def embed(self, inputs):
        if self.hold:
            self.hold.wait(60)
        if self.fail:
            raise EmbeddingError("Gemini embedding request failed (HTTP 503).")
        self.usage.requests += 1
        return [vector(item.text) for item in inputs]


class CountingGemini(GeminiEmbedder):
    """The real embedder (cache, batching, workers) with the network stubbed."""

    def __init__(self, cache):
        super().__init__("test-key", cache=cache, dimensions=128, workers=4)
        self.sent = []

    def _request(self, batch):
        self.sent.append([kind for kind, _ in batch])
        with self.usage._lock:
            self.usage.requests += 1
        return [vector(text, 128) for _, text in batch]


def search_then_abstain(payload, turn):
    if turn == 1:
        return {
            "action": "filing_search",
            "purpose": "Find management's explanation.",
            "query": "cash from operations",
            "fiscal_year": 2025,
            "sections": ["management_discussion"],
        }
    return {"action": "abstain", "purpose": "Stop.", "unknowns": ["drivers"]}


def run(tmp_path, embedder, **kw):
    store = RunStore(tmp_path / "runs.sqlite")
    return start(
        store,
        search_then_abstain,
        question=QUESTION,
        semantic=SemanticSearch(embedder, **kw),
    )


def test_filing_search_uses_hybrid_retrieval(tmp_path):
    report, _, _ = run(tmp_path, HashEmbedder())
    [action] = report.agent.actions
    assert action.retrieval == "hybrid" and action.new_evidence_ids
    assert not any("keyword ranking only" in note for note in report.notes)


def test_an_embedding_failure_falls_back_to_keywords_and_says_so(tmp_path):
    report, policy, _ = run(tmp_path, HashEmbedder(fail=True))
    [action] = report.agent.actions
    assert action.retrieval == "keyword_fallback" and action.new_evidence_ids
    assert any("keyword ranking only" in n and "HTTP 503" in n for n in report.notes)
    # Gemini is told too, so it can weigh the weaker search.
    assert "keyword ranking only" in policy.turns[1]["recent_outcomes"][-1]["detail"]


def test_a_slow_cold_filing_falls_back_instead_of_waiting(tmp_path):
    # The embedding stays unfinished until the run is over.
    hold = threading.Event()
    embedder = HashEmbedder(hold=hold)
    report, _, _ = run(tmp_path, embedder, wait_seconds=0.1)
    assert embedder.usage.requests == 0
    hold.set()
    [action] = report.agent.actions
    assert action.retrieval == "keyword_fallback"
    assert any("longer than 0.1 s" in note for note in report.notes)


def test_a_warm_cache_sends_no_document_embeddings(tmp_path):
    cache = EmbeddingCache(tmp_path / "vectors")
    cold = CountingGemini(cache)
    report, _, _ = run(tmp_path / "a", cold)
    assert report.agent.actions[0].retrieval == "hybrid"
    assert any("document" in kinds for kinds in cold.sent)
    warm = CountingGemini(cache)  # a new process sharing the cache volume
    report, _, _ = run(tmp_path / "b", warm)
    assert report.agent.actions[0].retrieval == "hybrid"
    assert all(kinds == ["query"] for kinds in warm.sent)


def test_concurrent_batches_keep_order_and_cache_every_vector(tmp_path):
    from malamo.embeddings import EmbeddingInput

    embedder = CountingGemini(EmbeddingCache(tmp_path / "vectors"))
    embedder.batch_size = 3
    texts = [f"passage {n}" for n in range(10)]
    vectors = embedder.embed([EmbeddingInput("document", t) for t in texts])
    assert len(embedder.sent) == 4
    again = CountingGemini(embedder.cache)
    assert again.embed([EmbeddingInput("document", t) for t in texts]) == vectors
    assert again.sent == []
