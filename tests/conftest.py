import pytest


@pytest.fixture(autouse=True)
def _keyword_retrieval_only(monkeypatch):
    # Tests use fake Gemini keys; never let them reach the embedding API.
    # Hybrid retrieval tests pass a scripted embedder explicitly.
    monkeypatch.setenv("MALAMO_RETRIEVAL", "keyword")
