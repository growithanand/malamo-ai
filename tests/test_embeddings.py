import json
import math
import socket
from decimal import Decimal

import httpx
import pytest

from malamo.embeddings import (
    CACHE_ENV,
    PREFIX_FORMAT,
    TASK_TYPE_FORMAT,
    EmbeddingBudget,
    EmbeddingCache,
    EmbeddingError,
    EmbeddingInput,
    GeminiEmbedder,
    current_embedder,
    input_format,
    normalise,
    use_embedder,
)
from malamo.evidence import FilingPassage, Issuer
from malamo.filings import (
    rank_passages,
    rank_passages_dense,
    retrieval_method,
    use_retrieval_method,
)

DIMS = 128
URL = "https://www.sec.gov/Archives/edgar/data/1/acme-10k.htm"
ISSUER = Issuer(ticker="ACME", cik=1, name="Acme Corp")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def refuse(*args, **kwargs):
        pytest.fail("An embedding test tried to reach the network.")

    monkeypatch.setattr(socket.socket, "connect", refuse)


def unit(position: int, dims: int = DIMS) -> list[float]:
    values = [0.0] * dims
    values[position % dims] = 2.0
    return values


class Api:
    """A mocked batchEmbedContents endpoint."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        body = json.loads(request.content)
        if self.responses:
            response = self.responses.pop(0)
            if isinstance(response, Exception):
                raise response
            if response is not None:
                return response
        return httpx.Response(
            200,
            json={
                "embeddings": [
                    {"values": unit(n)} for n, _ in enumerate(body["requests"])
                ]
            },
        )

    def bodies(self):
        return [json.loads(call.content) for call in self.calls]


def embedder(api, **options):
    options.setdefault("dimensions", DIMS)
    return GeminiEmbedder(
        "secret-test-key",
        transport=httpx.MockTransport(api),
        sleep_seconds=lambda seconds: None,
        **options,
    )


def test_model_specific_retrieval_formats():
    assert input_format("gemini-embedding-2") is PREFIX_FORMAT
    assert input_format("models/gemini-embedding-001") is TASK_TYPE_FORMAT
    with pytest.raises(EmbeddingError):
        input_format("text-embedding-004")
    assert (
        PREFIX_FORMAT.text("query", "What drove revenue?", None)
        == "task: search result | query: What drove revenue?"
    )
    assert PREFIX_FORMAT.text("document", "Revenue rose.", "Item 7") == (
        "title: Item 7 | text: Revenue rose."
    )
    assert PREFIX_FORMAT.text("document", "x", None) == "title: none | text: x"
    assert TASK_TYPE_FORMAT.text("query", "q", "t") == "q"
    assert TASK_TYPE_FORMAT.task_type == {
        "query": "RETRIEVAL_QUERY",
        "document": "RETRIEVAL_DOCUMENT",
    }


def test_each_input_is_a_separate_request_item_never_aggregated():
    api = Api()
    vectors = embedder(api).embed(
        [
            EmbeddingInput("query", "What drove revenue?"),
            EmbeddingInput("document", "Revenue rose.", "Item 7"),
            EmbeddingInput("document", "Costs fell.", "Item 7"),
        ]
    )
    assert len(vectors) == 3 and len({v for v in vectors}) == 3
    [call] = api.calls
    assert call.url.path.endswith("/models/gemini-embedding-2:batchEmbedContents")
    requests = json.loads(call.content)["requests"]
    assert [len(item["content"]["parts"]) for item in requests] == [1, 1, 1]
    assert [item["content"]["parts"][0]["text"] for item in requests] == [
        "task: search result | query: What drove revenue?",
        "title: Item 7 | text: Revenue rose.",
        "title: Item 7 | text: Costs fell.",
    ]
    assert all(item["outputDimensionality"] == DIMS for item in requests)
    assert all("taskType" not in item for item in requests)
    # The key travels in a header, never in the URL.
    assert "secret-test-key" not in str(call.url)
    assert call.headers["x-goog-api-key"] == "secret-test-key"


def test_task_type_models_split_queries_and_documents():
    api = Api()
    embedder(api, model="gemini-embedding-001").embed(
        [EmbeddingInput("query", "q"), EmbeddingInput("document", "d")]
    )
    task_types = [
        {item["taskType"] for item in body["requests"]} for body in api.bodies()
    ]
    assert sorted(map(sorted, task_types)) == [
        ["RETRIEVAL_DOCUMENT"],
        ["RETRIEVAL_QUERY"],
    ]
    texts = sorted(
        body["requests"][0]["content"]["parts"][0]["text"] for body in api.bodies()
    )
    assert texts == ["d", "q"]


def test_batches_are_bounded_and_duplicates_embedded_once():
    api = Api()
    items = [EmbeddingInput("document", f"passage {n}") for n in range(5)]
    vectors = embedder(api, batch_size=2).embed([*items, items[0]])
    assert [len(body["requests"]) for body in api.bodies()] == [2, 2, 1]
    assert vectors[0] == vectors[-1]
    with pytest.raises(ValueError):
        embedder(api, batch_size=101)


def test_returned_vectors_are_validated_and_normalised():
    assert math.isclose(sum(v * v for v in normalise([3.0, 4.0], 2)), 1.0)
    for values in ([1.0], [math.nan, 1.0], [0.0, 0.0]):
        with pytest.raises(EmbeddingError):
            normalise(values, 2)
    short = httpx.Response(200, json={"embeddings": [{"values": unit(0, DIMS - 1)}]})
    with pytest.raises(EmbeddingError, match="dimensions"):
        embedder(Api(short)).embed([EmbeddingInput("query", "q")])
    merged = httpx.Response(200, json={"embeddings": [{"values": unit(0)}]})
    with pytest.raises(EmbeddingError, match="1 embeddings for 2 inputs"):
        embedder(Api(merged)).embed(
            [EmbeddingInput("document", "a"), EmbeddingInput("document", "b")]
        )


def test_transient_errors_retry_within_the_limit():
    api = Api(httpx.Response(503, json={"error": {"code": 503, "message": "busy"}}))
    client = embedder(api)
    assert len(client.embed([EmbeddingInput("query", "q")])) == 1
    assert len(api.calls) == 2
    assert client.usage.requests == 1 and client.usage.attempts == 2


def test_permanent_and_exhausted_errors_are_reported_safely():
    bad = httpx.Response(400, json={"error": {"code": 400, "message": "bad"}})
    api = Api(bad)
    with pytest.raises(EmbeddingError) as error:
        embedder(api).embed([EmbeddingInput("query", "q")])
    assert len(api.calls) == 1 and "HTTP 400" in str(error.value)
    busy = [httpx.Response(429, json={"error": {"code": 429, "message": "x"}})] * 3
    api = Api(*busy)
    with pytest.raises(EmbeddingError) as error:
        embedder(api, max_attempts=3).embed([EmbeddingInput("query", "q")])
    assert len(api.calls) == 3
    assert "after 3 attempt(s)" in str(error.value)
    assert "secret-test-key" not in str(error.value)
    assert error.value.__cause__ is None
    timeouts = [httpx.ReadTimeout("slow")] * 2
    with pytest.raises(EmbeddingError, match="timed out"):
        embedder(Api(*timeouts), max_attempts=2).embed([EmbeddingInput("query", "q")])


def test_missing_key_and_repr_never_expose_secrets():
    with pytest.raises(EmbeddingError, match="GEMINI_API_KEY"):
        GeminiEmbedder("")
    assert "secret" not in repr(embedder(Api()))


def test_budget_refuses_before_any_request():
    api = Api()
    client = embedder(api, budget=EmbeddingBudget(max_requests=1, max_tokens=10_000))
    client.embed([EmbeddingInput("query", "first")])
    with pytest.raises(EmbeddingError, match="request budget"):
        client.embed([EmbeddingInput("query", "second")])
    assert len(api.calls) == 1
    tokens = embedder(api, budget=EmbeddingBudget(max_requests=5, max_tokens=1))
    with pytest.raises(EmbeddingError, match="token budget"):
        tokens.embed([EmbeddingInput("document", "x" * 400)])
    assert len(api.calls) == 1


def test_cache_reuses_vectors_and_keys_cover_every_determinant(tmp_path):
    api = Api()
    cache = EmbeddingCache(tmp_path)
    first = embedder(api, cache=cache).embed(
        [EmbeddingInput("document", "a", "Item 7")]
    )
    again = embedder(api, cache=cache)
    assert again.embed([EmbeddingInput("document", "a", "Item 7")]) == first
    assert len(api.calls) == 1 and again.usage.cache_hits == 1
    base = ("gemini", "gemini-embedding-2", 768, "prefix-v1", "document", "t")
    keys = {
        EmbeddingCache.key(*base),
        EmbeddingCache.key("other", *base[1:]),
        EmbeddingCache.key(base[0], "gemini-embedding-001", *base[2:]),
        EmbeddingCache.key(*base[:2], 1536, *base[3:]),
        EmbeddingCache.key(*base[:3], "prefix-v2", *base[4:]),
        EmbeddingCache.key(*base[:4], "query", base[5]),
        EmbeddingCache.key(*base[:5], "t2"),
    }
    assert len(keys) == 7
    # A different title changes the formatted text, so it is a miss.
    embedder(api, cache=cache).embed([EmbeddingInput("document", "a", "Item 1")])
    assert len(api.calls) == 2


def test_damaged_cache_entries_are_refetched(tmp_path):
    api = Api()
    cache = EmbeddingCache(tmp_path)
    embedder(api, cache=cache).embed([EmbeddingInput("query", "q")])
    [entry] = list(tmp_path.rglob("*.json"))
    entry.write_text("{not json", encoding="utf-8")
    embedder(api, cache=cache).embed([EmbeddingInput("query", "q")])
    assert len(api.calls) == 2
    assert (
        json.loads(entry.read_text(encoding="utf-8"))["model"] == "gemini-embedding-2"
    )


def test_cache_location_comes_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv(CACHE_ENV, str(tmp_path / "mounted"))
    assert EmbeddingCache.from_environment().directory == tmp_path / "mounted"
    monkeypatch.delenv(CACHE_ENV)
    assert EmbeddingCache.from_environment() is None
    assert EmbeddingCache.from_environment(tmp_path).directory == tmp_path


def test_usage_records_tokens_and_estimated_cost():
    api = Api()
    client = embedder(api)
    client.embed([EmbeddingInput("document", "x" * 396)])
    snapshot = client.usage.snapshot()
    # "title: none | text: " adds 20 characters: 416 / 4 = 104 tokens.
    assert snapshot["estimated_tokens"] == 104
    assert client.usage.estimated_cost() == Decimal("0.20") * 104 / 1_000_000
    assert snapshot["requests"] == snapshot["inputs"] == 1


class FakeEmbedder:
    provider, model, dimensions = "fake", "fake", 3

    def __init__(self, vectors):
        self.vectors = vectors
        self.seen = []

    def embed(self, inputs):
        self.seen.append(list(inputs))
        return [normalise(self.vectors[item.text], 3) for item in inputs]


def passage(number, text, section="management_discussion"):
    return FilingPassage(
        id=f"P{number}", section=section, url=f"{URL}#p{number}", text=text
    )


def test_dense_ranker_preserves_passages_sections_and_provenance():
    passages = [
        passage(1, "far", "business"),
        passage(2, "near"),
        passage(3, "middle"),
        passage(4, "tie"),
        passage(5, "near too"),
        passage(6, "other"),
    ]
    vectors = {
        "What drove revenue in MD&A?": [1, 0, 0],
        "far": [1, 0, 0],
        "near": [0.9, 0.1, 0],
        "near too": [0.9, 0.1, 0],
        "middle": [0.5, 0.5, 0],
        "tie": [0.5, 0.5, 0],
        "other": [0, 0, 1],
    }
    fake = FakeEmbedder(vectors)
    assert retrieval_method() == "keyword"
    with use_embedder(fake), use_retrieval_method("dense"):
        selected = rank_passages(passages, "What drove revenue in MD&A?", ISSUER)
    # Item 1 is excluded by the requested section; ties keep document order.
    assert [p.id for p in selected] == ["P2", "P5", "P3", "P4"]
    assert selected[0] is passages[1] and selected[0].url.endswith("#p2")
    [call] = fake.seen
    assert call[0].kind == "query"
    assert [(i.kind, i.text, i.title) for i in call[1:]] == [
        ("document", p.text, "Item 7. Management's Discussion and Analysis")
        for p in passages[1:]
    ]


def test_dense_needs_an_embedder_and_skips_empty_candidate_sets():
    with pytest.raises(EmbeddingError):
        current_embedder()
    assert rank_passages_dense([], "q", ISSUER) == []
    with use_retrieval_method("dense"), pytest.raises(EmbeddingError):
        rank_passages([passage(1, "x")], "q", ISSUER)


def load_compare_dense():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "compare_dense.py"
    spec = importlib.util.spec_from_file_location("compare_dense", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_live_comparison_needs_explicit_budgets_and_never_records_a_plan(capsys):
    script = load_compare_dense()
    with pytest.raises(SystemExit):
        script.main(["--execute"])
    assert "--max-requests" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        script.main(["--record", "plan-only"])
    assert "--execute" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        script.main(
            [
                "--execute",
                "--max-requests",
                "1",
                "--max-tokens",
                "1",
                "--record",
                "2026-12-09-bm25-ablation",
            ]
        )
    assert "immutable" in capsys.readouterr().err


def test_planning_embedder_counts_requests_without_a_network(tmp_path):
    script = load_compare_dense()
    planner = script.PlanningEmbedder(
        dimensions=DIMS, batch_size=2, cache=EmbeddingCache(tmp_path)
    )
    items = [EmbeddingInput("query", "q")] + [
        EmbeddingInput("document", f"d{n}") for n in range(3)
    ]
    first = planner.embed(items)
    assert planner.embed(items) == first
    assert planner.usage.requests == 2 and len(planner.planned) == 4
    assert all(math.isclose(sum(v * v for v in vector), 1.0) for vector in first)


def test_retries_are_charged_to_the_budget_and_the_sdk_never_retries():
    busy = httpx.Response(503, json={"error": {"code": 503, "message": "busy"}})
    # With one attempt allowed, exactly one HTTP call is made: no SDK retry.
    api = Api(busy)
    with pytest.raises(EmbeddingError):
        embedder(api, max_attempts=1).embed([EmbeddingInput("query", "q")])
    assert len(api.calls) == 1
    # A retried request consumes one unit of budget per attempt.
    budget = EmbeddingBudget(max_requests=2, max_tokens=10_000)
    api = Api(busy, busy)
    with pytest.raises(EmbeddingError, match="request budget"):
        embedder(api, budget=budget, max_attempts=3).embed(
            [EmbeddingInput("query", "q")]
        )
    assert len(api.calls) == 2 and budget.requests == 2


def test_attempts_are_paced():
    clock = [0.0]
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        clock[0] += seconds

    client = GeminiEmbedder(
        "secret-test-key",
        dimensions=DIMS,
        batch_size=1,
        transport=httpx.MockTransport(Api()),
        sleep_seconds=sleep,
        min_interval_seconds=1.0,
        clock=lambda: clock[0],
    )
    client.embed([EmbeddingInput("document", f"d{n}") for n in range(3)])
    assert waits == [1.0, 1.0]


def test_synthetic_plan_vectors_cannot_be_read_as_gemini_vectors(tmp_path):
    script = load_compare_dense()
    planner = script.PlanningEmbedder(dimensions=DIMS, cache=EmbeddingCache(tmp_path))
    planner.embed([EmbeddingInput("query", "q")])
    api = Api()
    live = embedder(api, cache=EmbeddingCache(tmp_path))
    live.embed([EmbeddingInput("query", "q")])
    assert len(api.calls) == 1 and live.usage.cache_hits == 0


class ContentApi(Api):
    """Returns a vector derived from each input's text, like a real model."""

    def __init__(self, merge=False):
        super().__init__()
        self.merge = merge

    def __call__(self, request):
        self.calls.append(request)
        texts = [
            item["content"]["parts"][0]["text"]
            for item in json.loads(request.content)["requests"]
        ]
        if self.merge:
            texts = [" ".join(texts)] * len(texts)
        return httpx.Response(
            200,
            json={
                "embeddings": [
                    {"values": [((hash(t) >> n) % 7) + 0.5 for n in range(DIMS)]}
                    for t in texts
                ]
            },
        )


def test_live_smoke_test_logic_passes_and_detects_aggregation(tmp_path, monkeypatch):
    script = load_compare_dense()
    api = ContentApi()
    options = {
        "dimensions": DIMS,
        "budget": EmbeddingBudget(10, 100_000),
        "transport": httpx.MockTransport(api),
        "sleep_seconds": lambda s: None,
    }
    monkeypatch.setattr(
        script,
        "GeminiEmbedder",
        lambda key, **kw: GeminiEmbedder(
            key, **{"transport": options["transport"], **kw}
        ),
    )
    live = GeminiEmbedder("k", cache=EmbeddingCache(tmp_path), **options)
    result = script.smoke_test(live, "k", options)
    assert result["requests"] == 1 and len(api.calls) == 3
    assert all(result["checks"].values())
    merging = ContentApi(merge=True)
    options["transport"] = httpx.MockTransport(merging)
    live = GeminiEmbedder("k", cache=EmbeddingCache(tmp_path / "b"), **options)
    with pytest.raises(EmbeddingError, match="smoke test failed"):
        script.smoke_test(live, "k", options)


DENSE_RECORDS = {
    "2026-12-09-dense.json": (
        "80ce8ff8fc8a3dc4b620d5c809d53bcbf9073a77953d2d6a5de76edecde4ecfb"
    ),
    "2026-12-09-dense-comparison.json": (
        "36ed9eb32fbd2f87d9e2fe2f9441b500b93a8176731454b7a8b2e09fa12b4bfb"
    ),
}


def test_first_dense_experiment_is_preserved():
    # Records for ADR 0009. Write a new record instead of editing these.
    from pathlib import Path

    from malamo.retrieval_eval import RetrievalReport, _sha256

    folder = Path(__file__).resolve().parents[1] / "evals/results/retrieval-experiments"
    for name, digest in DENSE_RECORDS.items():
        assert _sha256(folder / name) == digest
    record = json.loads((folder / "2026-12-09-dense-comparison.json").read_text())
    assert record["embedding"]["model"] == "gemini-embedding-2"
    assert record["embedding"]["dimensions"] == 768
    assert record["budget"]["used_requests"] <= record["budget"]["max_requests"]
    assert record["warm_matches_cold"] and all(record["smoke"]["checks"].values())
    report = RetrievalReport.model_validate_json(
        (folder / "2026-12-09-dense.json").read_bytes()
    )
    assert report.retriever == "dense"
