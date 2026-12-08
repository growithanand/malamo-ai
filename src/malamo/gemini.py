import json
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal
from threading import Lock
from time import sleep

import httpx
from pydantic import BaseModel

from malamo.evidence import ModelUsage

DEFAULT_MODEL = "gemini-4-hydrogen"
DEFAULT_GEMINI_TIMEOUT_SECONDS = 12
THINKING_LEVEL = "low"
GEMINI_503_RETRY_DELAY = 1.0
GEMINI_MAX_ATTEMPTS_WITH_RETRY = 2


class GeminiRequestError(Exception):
    """A provider error safe to include in a report."""

    def __init__(self, message: str, *, attempts: int = 1):
        super().__init__(message)
        self.attempts = attempts


class GeminiBudget:
    """Track actual outbound requests for one local workspace process."""

    def __init__(self, limit: int):
        if limit < 0:
            raise ValueError("The Gemini request budget cannot be negative.")
        self.limit = limit
        self._lock = Lock()
        self._requests: list[dict[str, str]] = []

    def take(self, model: str, stage: str, attempts: int) -> None:
        with self._lock:
            if len(self._requests) >= self.limit:
                raise GeminiRequestError(
                    "The workspace Gemini request budget is exhausted.",
                    attempts=attempts,
                )
            self._requests.append({"model": model, "stage": stage})

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return {
                "limit": self.limit,
                "attempted": len(self._requests),
                "requests": self._requests.copy(),
            }


_budget: ContextVar[GeminiBudget | None] = ContextVar("gemini_budget", default=None)


@contextmanager
def gemini_budget(budget: GeminiBudget) -> Iterator[None]:
    token = _budget.set(budget)
    try:
        yield
    finally:
        _budget.reset(token)


@dataclass(frozen=True)
class GeminiReply:
    text: str | None
    usage: ModelUsage
    attempts: int = 1


def estimate_gemini_cost(usage: ModelUsage | None) -> Decimal | None:
    if (
        usage is None
        or usage.model.removeprefix("models/") != DEFAULT_MODEL
        or usage.input_tokens is None
        or usage.total_tokens is None
        or usage.total_tokens < usage.input_tokens
    ):
        return None
    # Gemini 4 Hydrogen standard paid text rates, verified December 2, 2026.
    output = usage.total_tokens - usage.input_tokens
    return (Decimal("1.50") * usage.input_tokens + Decimal("7.50") * output) / 1_000_000


def request_json(
    api_key: str,
    model: str,
    *,
    instructions: str,
    payload: dict[str, object],
    schema: type[BaseModel],
    prompt_version: str,
    max_output_tokens: int,
    transport: httpx.BaseTransport | None = None,
    retry_on_503: bool = False,
    timeout_seconds: int = DEFAULT_GEMINI_TIMEOUT_SECONDS,
) -> GeminiReply:
    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise GeminiRequestError(
            "Install the gemini extra to enable Gemini.", attempts=0
        ) from exc

    prompt = json.dumps(payload)
    schema_json = schema.model_json_schema()
    attempts = 0
    limit = GEMINI_MAX_ATTEMPTS_WITH_RETRY if retry_on_503 else 1
    try:
        with httpx.Client(timeout=timeout_seconds, transport=transport) as http:
            options = types.HttpOptions(
                api_version="v1",
                httpx_client=http,
                timeout=timeout_seconds * 1_000,
                retry_options={"attempts": 1},
            )
            with genai.Client(
                api_key=api_key, enterprise=False, http_options=options
            ) as client:
                for _ in range(limit):
                    if budget := _budget.get():
                        budget.take(model, prompt_version, attempts)
                    attempts += 1
                    try:
                        reply = client.interactions.create(
                            model=model,
                            system_instruction=instructions,
                            input=prompt,
                            response_format={
                                "type": "text",
                                "mime_type": "application/json",
                                "schema": schema_json,
                            },
                            generation_config={
                                "max_output_tokens": max_output_tokens,
                                "thinking_level": THINKING_LEVEL,
                            },
                            store=False,
                            automatic_continuation=False,
                            timeout=timeout_seconds,
                        )
                    except Exception as exc:
                        if (
                            attempts == limit
                            or getattr(exc, "status_code", None) != 503
                        ):
                            raise
                        sleep(GEMINI_503_RETRY_DELAY)
                    else:
                        break
    except Exception as exc:
        if isinstance(exc, GeminiRequestError):
            raise
        # Interactions and the other SDK endpoints expose different error classes.
        if isinstance(exc, httpx.TimeoutException) or isinstance(
            exc.__cause__, httpx.TimeoutException
        ):
            raise GeminiRequestError(
                "Gemini request timed out.", attempts=attempts
            ) from exc
        status = getattr(exc, "status_code", None)
        detail = f" (HTTP {status})" if isinstance(status, int) else ""
        raise GeminiRequestError(
            f"Gemini request failed{detail}.", attempts=attempts
        ) from exc

    usage = reply.usage
    return GeminiReply(
        text=reply.output_text if reply.status == "completed" else None,
        attempts=attempts,
        usage=ModelUsage(
            model=reply.model or model,
            prompt_version=prompt_version,
            max_output_tokens=max_output_tokens,
            thinking_level=THINKING_LEVEL,
            input_tokens=usage.total_input_tokens if usage else None,
            output_tokens=usage.total_output_tokens if usage else None,
            thinking_tokens=usage.total_thought_tokens if usage else None,
            total_tokens=usage.total_tokens if usage else None,
        ),
    )
