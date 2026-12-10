"""Hosted text embeddings for dense and hybrid filing retrieval.

The adaptive research agent's filing searches use hybrid retrieval: keyword
and dense rankings fused with reciprocal rank fusion (ADR 0010), with keyword
ranking as a disclosed fallback. Evaluations can also select dense retrieval
on its own. Nothing here runs unless a caller supplies an embedder with
``use_embedder``.

The provider calls the hosted Gemini embedding API through the google-genai
SDK. Nothing depends on a local model, a GPU or a particular machine: the only
state is an optional cache directory, which a cloud deployment can point at a
mounted volume with ``MALAMO_EMBEDDING_CACHE_DIR``.
"""

import base64
import hashlib
import json
import math
import os
import struct
import threading
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from threading import Lock
from time import monotonic, sleep
from typing import Literal, Protocol

import httpx

type EmbeddingKind = Literal["query", "document"]
type Vector = tuple[float, ...]

DEFAULT_EMBEDDING_MODEL = "gemini-embedding-2"
DEFAULT_DIMENSIONS = 768
# Each batchEmbedContents call carries at most this many separate inputs.
MAX_BATCH_SIZE = 100
DEFAULT_BATCH_SIZE = 50
DEFAULT_EMBEDDING_TIMEOUT_SECONDS = 30
DEFAULT_MAX_ATTEMPTS = 3
RETRY_DELAYS_SECONDS = (2.0, 10.0)
RETRYABLE_STATUS = frozenset({429, 500, 503, 504})
# A rough planning ratio for English filing text. Usage reported by the API
# replaces it when the response includes token counts.
CHARACTERS_PER_TOKEN = 4
# Standard paid-tier text-input price for gemini-embedding-2 in USD per million
# tokens, confirmed against Google's pricing page on December 9, 2026.
DEFAULT_PRICE_PER_MILLION_TOKENS = Decimal("0.20")
CACHE_ENV = "MALAMO_EMBEDDING_CACHE_DIR"


class EmbeddingError(Exception):
    """An embedding failure whose message is safe to show and log."""


@dataclass(frozen=True)
class InputFormat:
    """How a model expects retrieval queries and documents to be presented."""

    version: str
    task_type: dict[EmbeddingKind, str | None]

    def text(self, kind: EmbeddingKind, content: str, title: str | None) -> str:
        raise NotImplementedError


@dataclass(frozen=True)
class PrefixFormat(InputFormat):
    """gemini-embedding-2: the task is written into the text, not task_type."""

    def text(self, kind: EmbeddingKind, content: str, title: str | None) -> str:
        if kind == "query":
            return f"task: search result | query: {content}"
        return f"title: {title or 'none'} | text: {content}"


@dataclass(frozen=True)
class TaskTypeFormat(InputFormat):
    """gemini-embedding-001: plain text with a task_type per request."""

    def text(self, kind: EmbeddingKind, content: str, title: str | None) -> str:
        return content


PREFIX_FORMAT = PrefixFormat(
    version="prefix-v1", task_type={"query": None, "document": None}
)
TASK_TYPE_FORMAT = TaskTypeFormat(
    version="task-type-v1",
    task_type={"query": "RETRIEVAL_QUERY", "document": "RETRIEVAL_DOCUMENT"},
)


def input_format(model: str) -> InputFormat:
    model_id = model.rsplit("/", 1)[-1]
    if model_id.startswith("gemini-embedding-001"):
        return TASK_TYPE_FORMAT
    if model_id.startswith("gemini-embedding-2"):
        return PREFIX_FORMAT
    raise EmbeddingError(f"No retrieval input format is defined for {model_id}.")


@dataclass(frozen=True)
class EmbeddingInput:
    kind: EmbeddingKind
    text: str
    title: str | None = None


def normalise(values: Sequence[float], dimensions: int) -> Vector:
    """Validate one returned vector and scale it to unit length."""
    if len(values) != dimensions:
        raise EmbeddingError(
            f"The embedding has {len(values)} dimensions; expected {dimensions}."
        )
    if not all(isinstance(v, int | float) and math.isfinite(v) for v in values):
        raise EmbeddingError("The embedding contains a non-finite value.")
    norm = math.sqrt(math.fsum(v * v for v in values))
    if norm == 0:
        raise EmbeddingError("The embedding is a zero vector.")
    return tuple(v / norm for v in values)


def cosine(a: Vector, b: Vector) -> float:
    """Exact cosine similarity of two unit vectors."""
    return math.fsum(x * y for x, y in zip(a, b, strict=True))


@dataclass
class EmbeddingUsage:
    """Outbound embedding work and its estimated cost for one process."""

    price_per_million_tokens: Decimal = DEFAULT_PRICE_PER_MILLION_TOKENS
    requests: int = 0
    attempts: int = 0
    inputs: int = 0
    estimated_tokens: int = 0
    reported_tokens: int | None = None
    cache_hits: int = 0
    _lock: Lock = field(default_factory=Lock, repr=False, compare=False)

    def estimated_cost(self) -> Decimal:
        tokens = self.reported_tokens or self.estimated_tokens
        return self.price_per_million_tokens * tokens / 1_000_000

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return {
                "requests": self.requests,
                "attempts": self.attempts,
                "inputs": self.inputs,
                "estimated_tokens": self.estimated_tokens,
                "reported_tokens": self.reported_tokens,
                "cache_hits": self.cache_hits,
                "price_per_million_tokens": str(self.price_per_million_tokens),
                "estimated_cost_usd": str(
                    self.estimated_cost().quantize(Decimal("0.000001"))
                ),
            }


class EmbeddingBudget:
    """Refuse requests beyond a fixed number of API calls and estimated tokens."""

    def __init__(self, max_requests: int, max_tokens: int):
        if max_requests < 0 or max_tokens < 0:
            raise ValueError("Embedding budgets cannot be negative.")
        self.max_requests = max_requests
        self.max_tokens = max_tokens
        self.requests = 0
        self.tokens = 0
        self._lock = Lock()

    def take(self, tokens: int) -> None:
        with self._lock:
            if self.requests + 1 > self.max_requests:
                raise EmbeddingError("The embedding request budget is exhausted.")
            if self.tokens + tokens > self.max_tokens:
                raise EmbeddingError("The embedding token budget is exhausted.")
            self.requests += 1
            self.tokens += tokens


def estimate_tokens(text: str) -> int:
    return max(1, math.ceil(len(text) / CHARACTERS_PER_TOKEN))


class EmbeddingCache:
    """Vectors stored on disk under a hash of everything that determines them.

    The key covers the provider, model, dimensions, input-format version, kind
    and the exact formatted text, so a change to any of them is a cache miss.
    Each vector is its own file, written atomically, so concurrent workers
    sharing a mounted volume never read a partial entry.
    """

    def __init__(self, directory: Path):
        self.directory = directory

    @classmethod
    def from_environment(cls, default: Path | None = None) -> "EmbeddingCache | None":
        location = os.environ.get(CACHE_ENV, "").strip()
        if location:
            return cls(Path(location))
        return cls(default) if default is not None else None

    @staticmethod
    def key(
        provider: str, model: str, dimensions: int, version: str, kind: str, text: str
    ) -> str:
        identity = json.dumps(
            [provider, model, dimensions, version, kind, text], ensure_ascii=False
        )
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()

    def _path(self, key: str) -> Path:
        return self.directory / key[:2] / f"{key}.json"

    def get(self, key: str, dimensions: int) -> Vector | None:
        path = self._path(key)
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            raw = base64.b64decode(record["vector"], validate=True)
            values = struct.unpack(f"<{dimensions}d", raw)
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, struct.error):
            # A damaged entry is treated as missing and rewritten.
            return None
        if record.get("key") != key:
            return None
        # Stored vectors are already unit length; return them bit for bit.
        norm = math.sqrt(math.fsum(v * v for v in values))
        if not all(math.isfinite(v) for v in values) or abs(norm - 1) > 1e-9:
            return None
        return values

    def put(self, key: str, vector: Vector, metadata: dict[str, object]) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "key": key,
            **metadata,
            "vector": base64.b64encode(
                struct.pack(f"<{len(vector)}d", *vector)
            ).decode(),
        }
        temporary = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        temporary.write_text(json.dumps(record), encoding="utf-8")
        os.replace(temporary, path)


class Embedder(Protocol):
    provider: str
    model: str
    dimensions: int

    def embed(self, inputs: Sequence[EmbeddingInput]) -> list[Vector]: ...


class GeminiEmbedder:
    """Gemini embeddings with caching, batching, retries and a request budget."""

    provider = "gemini"

    def __init__(
        self,
        api_key: str,
        *,
        model: str = DEFAULT_EMBEDDING_MODEL,
        dimensions: int = DEFAULT_DIMENSIONS,
        cache: EmbeddingCache | None = None,
        budget: EmbeddingBudget | None = None,
        usage: EmbeddingUsage | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
        timeout_seconds: int = DEFAULT_EMBEDDING_TIMEOUT_SECONDS,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        transport: httpx.BaseTransport | None = None,
        sleep_seconds=sleep,
        min_interval_seconds: float = 0.0,
        clock=monotonic,
        workers: int = 1,
    ):
        if not api_key:
            raise EmbeddingError("Set GEMINI_API_KEY to use Gemini embeddings.")
        if not 128 <= dimensions <= 3072:
            raise ValueError(
                "Gemini embedding dimensions must be between 128 and 3072."
            )
        if not 1 <= batch_size <= MAX_BATCH_SIZE:
            raise ValueError(f"The batch size must be between 1 and {MAX_BATCH_SIZE}.")
        if not 1 <= max_attempts <= len(RETRY_DELAYS_SECONDS) + 1:
            raise ValueError("Too many embedding attempts requested.")
        self._api_key = api_key
        self.model = model
        self.dimensions = dimensions
        self.format = input_format(model)
        self.cache = cache
        self.budget = budget
        self.usage = usage or EmbeddingUsage()
        self.batch_size = batch_size
        self.timeout_seconds = timeout_seconds
        self.max_attempts = max_attempts
        self._transport = transport
        self._sleep = sleep_seconds
        self.min_interval_seconds = min_interval_seconds
        self._clock = clock
        self._last_attempt: float | None = None
        # Batches sent concurrently; pacing assumes one worker.
        if workers < 1 or (workers > 1 and min_interval_seconds > 0):
            raise ValueError("Concurrent batches need workers >= 1 and no pacing.")
        self.workers = workers

    def __repr__(self) -> str:
        # Never include the key.
        return f"GeminiEmbedder(model={self.model!r}, dimensions={self.dimensions})"

    def _pace(self) -> None:
        """Keep at least min_interval_seconds between outbound attempts."""
        if self._last_attempt is not None and self.min_interval_seconds > 0:
            wait = self._last_attempt + self.min_interval_seconds - self._clock()
            if wait > 0:
                self._sleep(wait)
        self._last_attempt = self._clock()

    def _key(self, item: EmbeddingInput, text: str) -> str:
        return EmbeddingCache.key(
            self.provider,
            self.model,
            self.dimensions,
            self.format.version,
            item.kind,
            text,
        )

    def embed(self, inputs: Sequence[EmbeddingInput]) -> list[Vector]:
        """One unit vector per input, in order. Each input is embedded separately."""
        texts = [self.format.text(i.kind, i.text, i.title) for i in inputs]
        keys = [self._key(item, text) for item, text in zip(inputs, texts, strict=True)]
        vectors: dict[str, Vector] = {}
        missing: dict[str, tuple[EmbeddingInput, str]] = {}
        for item, text, key in zip(inputs, texts, keys, strict=True):
            if key in vectors or key in missing:
                continue
            cached = self.cache.get(key, self.dimensions) if self.cache else None
            if cached is not None:
                vectors[key] = cached
                with self.usage._lock:
                    self.usage.cache_hits += 1
            else:
                missing[key] = (item, text)
        pending = list(missing.items())
        batches = [
            pending[start : start + self.batch_size]
            for start in range(0, len(pending), self.batch_size)
        ]

        def request(batch) -> None:
            # Each batch is cached as soon as it arrives, so a later failure
            # keeps the vectors already paid for.
            replies = self._request([(i.kind, t) for _, (i, t) in batch])
            for (key, (item, text)), vector in zip(batch, replies, strict=True):
                vectors[key] = vector
                if self.cache:
                    self.cache.put(
                        key,
                        vector,
                        {
                            "provider": self.provider,
                            "model": self.model,
                            "dimensions": self.dimensions,
                            "format": self.format.version,
                            "kind": item.kind,
                            "text_sha256": hashlib.sha256(text.encode()).hexdigest(),
                        },
                    )

        if self.workers > 1 and len(batches) > 1:
            with ThreadPoolExecutor(min(self.workers, len(batches))) as pool:
                list(pool.map(request, batches))
        else:
            for batch in batches:
                request(batch)
        return [vectors[key] for key in keys]

    def _request(self, batch: list[tuple[EmbeddingKind, str]]) -> list[Vector]:
        kinds = {kind for kind, _ in batch}
        if len({self.format.task_type[kind] for kind in kinds}) != 1:
            # task_type applies to a whole request: kinds that need different
            # task types go in separate requests.
            out: dict[int, Vector] = {}
            for kind in sorted(kinds):
                positions = [n for n, (k, _) in enumerate(batch) if k == kind]
                for n, v in zip(
                    positions, self._request([batch[n] for n in positions]), strict=True
                ):
                    out[n] = v
            return [out[n] for n in range(len(batch))]
        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise EmbeddingError(
                "Install the gemini extra to use Gemini embeddings."
            ) from exc

        kind = min(kinds)
        tokens = sum(estimate_tokens(text) for _, text in batch)
        # One Content per input. A plain list of strings would be merged into a
        # single multi-part Content, which gemini-embedding-2 embeds as one vector.
        contents = [
            types.Content(role="user", parts=[types.Part(text=text)])
            for _, text in batch
        ]
        config = types.EmbedContentConfig(
            output_dimensionality=self.dimensions,
            task_type=self.format.task_type[kind],
        )
        attempts = 0
        try:
            with httpx.Client(
                timeout=self.timeout_seconds, transport=self._transport
            ) as http:
                options = types.HttpOptions(
                    httpx_client=http,
                    timeout=self.timeout_seconds * 1_000,
                    retry_options={"attempts": 1},
                )
                with genai.Client(
                    api_key=self._api_key, enterprise=False, http_options=options
                ) as client:
                    while True:
                        # Every outbound attempt, retries included, is paced
                        # and charged to the budget before it is sent.
                        if self.budget is not None:
                            self.budget.take(tokens)
                        self._pace()
                        attempts += 1
                        try:
                            reply = client.models.embed_content(
                                model=self.model, contents=contents, config=config
                            )
                            break
                        except Exception as exc:
                            status = getattr(exc, "status_code", None) or getattr(
                                exc, "code", None
                            )
                            timed_out = isinstance(
                                exc, httpx.TimeoutException
                            ) or isinstance(exc.__cause__, httpx.TimeoutException)
                            if attempts >= self.max_attempts or not (
                                timed_out or status in RETRYABLE_STATUS
                            ):
                                raise
                            self._sleep(RETRY_DELAYS_SECONDS[attempts - 1])
        except EmbeddingError:
            raise
        except Exception as exc:
            with self.usage._lock:
                self.usage.attempts += attempts
            if isinstance(exc, httpx.TimeoutException) or isinstance(
                exc.__cause__, httpx.TimeoutException
            ):
                raise EmbeddingError(
                    f"Gemini embedding request timed out after {attempts} attempt(s)."
                ) from None
            status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
            detail = f" (HTTP {status})" if isinstance(status, int) else ""
            raise EmbeddingError(
                f"Gemini embedding request failed{detail} after {attempts} attempt(s)."
            ) from None

        embeddings = reply.embeddings or []
        if len(embeddings) != len(batch):
            raise EmbeddingError(
                f"Gemini returned {len(embeddings)} embeddings for {len(batch)} inputs."
            )
        vectors = [normalise(e.values or [], self.dimensions) for e in embeddings]
        reported = getattr(reply.usage_metadata, "prompt_token_count", None)
        with self.usage._lock:
            self.usage.requests += 1
            self.usage.attempts += attempts
            self.usage.inputs += len(batch)
            self.usage.estimated_tokens += tokens
            if isinstance(reported, int):
                self.usage.reported_tokens = (
                    self.usage.reported_tokens or 0
                ) + reported
        return vectors


_embedder: ContextVar[Embedder | None] = ContextVar("embedder", default=None)


@contextmanager
def use_embedder(embedder: Embedder) -> Iterator[None]:
    """Supply the embedder the dense retrieval method uses, for evaluation."""
    token = _embedder.set(embedder)
    try:
        yield
    finally:
        _embedder.reset(token)


def current_embedder() -> Embedder:
    embedder = _embedder.get()
    if embedder is None:
        raise EmbeddingError("Dense retrieval needs an embedder; see use_embedder().")
    return embedder
