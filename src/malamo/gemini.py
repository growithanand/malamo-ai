import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal
from threading import Lock
from time import sleep

import httpx
from pydantic import BaseModel

from malamo.evidence import ModelUsage
from malamo.usage import RequestTooLarge, UsageMeter

DEFAULT_MODEL = "gemini-4-hydrogen"
DEFAULT_GEMINI_TIMEOUT_SECONDS = 12
THINKING_LEVEL = "low"
GEMINI_503_RETRY_DELAY = 1.0
GEMINI_MAX_ATTEMPTS_WITH_RETRY = 2


class GeminiRequestError(Exception):
    """A provider error safe to include in a report."""

    def __init__(
        self,
        message: str,
        *,
        attempts: int = 1,
        detail: str = "",
        status: int | None = None,
    ):
        super().__init__(message)
        self.attempts = attempts
        # The provider's own explanation, for internal diagnostics only.
        self.detail = detail
        self.status = status

    @property
    def unavailable(self) -> bool:
        """Gemini cannot serve requests for now: quota, spending cap or outage."""
        return (
            self.status == 429
            or (self.status or 0) >= 500
            or ("timed out" in str(self))
        )

    @property
    def user_message(self) -> str:
        """A plain explanation for the person using the workspace."""
        if self.status == 429:
            return (
                "Gemini's usage quota or spending limit has been reached, so new "
                "answers are paused. Your chats and reports are saved; try again "
                "later."
            )
        if self.unavailable:
            return (
                "Gemini is temporarily unavailable. Your chats and reports are "
                "saved; try again shortly."
            )
        return str(self)


class GeminiRequestTooLarge(GeminiRequestError):
    """A request exceeded the per-request token ceiling and was not sent."""

    @property
    def user_message(self) -> str:
        return str(self)


class GeminiBudget:
    """Cap actual outbound Gemini requests, and optionally estimated spend.

    ``take`` runs immediately before every physical send, retries included.
    With ``max_cost`` it reserves the request's worst-case cost (estimated
    input plus the output cap, which includes thinking) and refuses the send
    if that could pass the ceiling. ``settle`` replaces the reservation with
    the reported cost, thinking tokens included; a request whose usage is
    unknown (a failure) keeps its worst-case charge.
    """

    def __init__(
        self,
        limit: int | None,
        max_cost: Decimal | None = None,
        *,
        day_exhausted: Callable[[], bool] | None = None,
    ):
        # ``None`` counts requests without capping them.
        if limit is not None and limit < 0:
            raise ValueError("The Gemini request budget cannot be negative.")
        self.limit = limit
        self.max_cost = max_cost
        # Reports whether today's persistent request allowance is used up.
        self.day_exhausted = day_exhausted
        self.spent = Decimal(0)
        self._lock = Lock()
        self._requests: list[dict[str, str]] = []

    def take(
        self, model: str, stage: str, attempts: int, worst: Decimal = Decimal(0)
    ) -> None:
        if self.day_exhausted is not None and self.day_exhausted():
            raise GeminiRequestError(
                "MALAMO has reached today's Gemini request limit. "
                "Try again after midnight UTC.",
                attempts=attempts,
            )
        with self._lock:
            if self.limit is not None and len(self._requests) >= self.limit:
                raise GeminiRequestError(
                    "The workspace Gemini request budget is exhausted.",
                    attempts=attempts,
                )
            if self.max_cost is not None and self.spent + worst > self.max_cost:
                raise GeminiRequestError(
                    "The Gemini spending limit would be exceeded by this request.",
                    attempts=attempts,
                )
            self.spent += worst
            self._requests.append({"model": model, "stage": stage})

    def settle(self, worst: Decimal, actual: Decimal | None) -> None:
        if actual is not None:
            with self._lock:
                self.spent += actual - worst

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return {
                "limit": self.limit,
                "attempted": len(self._requests),
                "estimated_cost_usd": str(self.spent),
                "requests": self._requests.copy(),
            }


_LOCAL_ONLY = {
    "default",
    "title",
    "maxLength",
    "minLength",
    "maxItems",
    "minItems",
    "pattern",
}


def provider_schema(schema: object) -> object:
    """A copy of a Pydantic JSON schema in the subset Gemini accepts.

    Optional fields become plain typed fields (their nullable ``anyOf``
    branch is dropped) and defaults are removed; they stay optional because
    they are not listed as required. Length and count limits are left out
    too: Gemini rejects schemas whose limits create too many states to
    serve. Pydantic still validates the reply against the full model.
    """
    if isinstance(schema, list):
        return [provider_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    branches = schema.get("anyOf")
    if isinstance(branches, list):
        kept = [b for b in branches if b != {"type": "null"}]
        if len(kept) == 1:
            merged = {k: v for k, v in schema.items() if k != "anyOf"}
            merged.update(kept[0])
            schema = merged
    cleaned = {}
    for key, value in schema.items():
        if key in {"properties", "$defs"} and isinstance(value, dict):
            # Field and definition names are kept as they are.
            cleaned[key] = {name: provider_schema(sub) for name, sub in value.items()}
        elif key not in _LOCAL_ONLY:
            cleaned[key] = provider_schema(value)
    return cleaned


def worst_case_cost(prompt_chars: int, max_output_tokens: int) -> Decimal:
    """Upper estimate for one request at the default model's rates."""
    input_tokens = estimate_tokens(prompt_chars)
    # Thinking tokens are billed as output and count against the output cap.
    output = max_output_tokens
    return (Decimal("1.50") * input_tokens + Decimal("7.50") * output) / 1_000_000


_budget: ContextVar[GeminiBudget | None] = ContextVar("gemini_budget", default=None)
_meter: ContextVar[UsageMeter | None] = ContextVar("gemini_meter", default=None)


@contextmanager
def gemini_budget(budget: GeminiBudget) -> Iterator[None]:
    token = _budget.set(budget)
    try:
        yield
    finally:
        _budget.reset(token)


@contextmanager
def usage_meter(meter: UsageMeter) -> Iterator[None]:
    """Account every Gemini send in this context against persistent token limits."""
    token = _meter.set(meter)
    try:
        yield
    finally:
        _meter.reset(token)


def estimate_tokens(chars: int) -> int:
    """A deliberately high estimate: about three characters per token."""
    return chars // 3 + 1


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
    timeout_seconds: float = DEFAULT_GEMINI_TIMEOUT_SECONDS,
) -> GeminiReply:
    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise GeminiRequestError(
            "Install the gemini extra to enable Gemini.", attempts=0
        ) from exc

    prompt = json.dumps(payload)
    schema_json = provider_schema(schema.model_json_schema())
    attempts = 0
    limit = GEMINI_MAX_ATTEMPTS_WITH_RETRY if retry_on_503 else 1
    try:
        with httpx.Client(timeout=timeout_seconds, transport=transport) as http:
            options = types.HttpOptions(
                api_version="v1",
                httpx_client=http,
                timeout=max(1, int(timeout_seconds * 1_000)),
                retry_options={"attempts": 1},
            )
            with genai.Client(
                api_key=api_key, enterprise=False, http_options=options
            ) as client:
                worst = worst_case_cost(
                    len(prompt) + len(instructions), max_output_tokens
                )
                # Input estimate includes the schema, which is sent too.
                reserve = (
                    estimate_tokens(
                        len(prompt) + len(instructions) + len(json.dumps(schema_json))
                    )
                    + max_output_tokens
                )
                meter = _meter.get()
                if meter:
                    try:
                        meter.admit(reserve)
                    except RequestTooLarge as exc:
                        raise GeminiRequestTooLarge(str(exc), attempts=0) from exc
                for _ in range(limit):
                    budget = _budget.get()
                    if budget:
                        budget.take(model, prompt_version, attempts, worst)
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
                        if budget:
                            budget.settle(worst, None)
                        if meter:
                            # A provider refusal with a status generated nothing;
                            # anything else (a timeout) may have been billed.
                            status = getattr(exc, "status_code", None)
                            meter.record(
                                model,
                                prompt_version,
                                reserve,
                                None,
                                rejected=isinstance(status, int),
                            )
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
            f"Gemini request failed{detail}.",
            attempts=attempts,
            detail=" ".join(str(exc).replace(api_key, "[key]").split())[:500],
            status=status if isinstance(status, int) else None,
        ) from exc

    usage = reply.usage
    result = GeminiReply(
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
    if budget := _budget.get():
        budget.settle(worst, estimate_gemini_cost(result.usage))
    if meter:
        meter.record(
            model,
            prompt_version,
            reserve,
            result.usage,
            cost=estimate_gemini_cost(result.usage),
        )
    return result
