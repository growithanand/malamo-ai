import json
from dataclasses import dataclass

import httpx
from pydantic import BaseModel

from malamo.evidence import ModelUsage

DEFAULT_MODEL = "gemini-4-hydrogen"
THINKING_LEVEL = "low"


class GeminiRequestError(Exception):
    """A provider error safe to include in a report."""


@dataclass(frozen=True)
class GeminiReply:
    text: str | None
    usage: ModelUsage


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
) -> GeminiReply:
    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise GeminiRequestError("Install the gemini extra to enable Gemini.") from exc

    prompt = json.dumps(payload)
    try:
        with httpx.Client(timeout=12.0, transport=transport) as http:
            options = types.HttpOptions(
                api_version="v1",
                httpx_client=http,
                timeout=12_000,
                retry_options={"attempts": 1},
            )
            with genai.Client(
                api_key=api_key, enterprise=False, http_options=options
            ) as client:
                reply = client.interactions.create(
                    model=model,
                    system_instruction=instructions,
                    input=prompt,
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": schema.model_json_schema(),
                    },
                    generation_config={
                        "max_output_tokens": max_output_tokens,
                        "thinking_level": THINKING_LEVEL,
                    },
                    store=False,
                    automatic_continuation=False,
                    timeout=12.0,
                )
    except Exception as exc:
        # Interactions and the other SDK endpoints expose different error classes.
        status = getattr(exc, "status_code", None)
        detail = f" (HTTP {status})" if isinstance(status, int) else ""
        raise GeminiRequestError(f"Gemini request failed{detail}.") from exc

    usage = reply.usage
    return GeminiReply(
        text=reply.output_text if reply.status == "completed" else None,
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
