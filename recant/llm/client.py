"""One small client for two providers that share the OpenAI chat completions format."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx

TIMEOUT = httpx.Timeout(40.0, connect=8.0)


class ModelError(RuntimeError):
    """This provider gave no usable answer to this call."""


class RateLimited(ModelError):
    def __init__(self, retry_after: float | None) -> None:
        super().__init__("rate limited")
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class Provider:
    name: str
    url: str
    model: str
    key: str  # empty when not configured: saved answers can still be used
    per_minute: int
    day_zone: str  # where the provider's daily limit resets


@dataclass(frozen=True, slots=True)
class Answer:
    message: dict[str, Any]  # exactly as received, so tool calls can be sent back untouched
    tokens_in: int
    tokens_out: int


def providers(env: Mapping[str, str] = os.environ) -> tuple[Provider, Provider]:
    """The main provider and the backup, which also reviews what the main one reads."""
    return (
        Provider("gemini", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
                 env.get("GEMINI_MODEL") or "gemini-3.5-flash-lite", env.get("GEMINI_API_KEY", "").strip(),
                 int(env.get("GEMINI_PER_MINUTE") or 8), "America/Los_Angeles"),
        Provider("groq", "https://api.groq.com/openai/v1/chat/completions",
                 env.get("GROQ_MODEL") or "openai/gpt-oss-120b", env.get("GROQ_API_KEY", "").strip(),
                 int(env.get("GROQ_PER_MINUTE") or 8), "UTC"),
    )


def request_body(provider: Provider, messages: list[dict[str, Any]], schema: dict[str, Any] | None,
                 tools: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Typed answers and tools never share a call, because Groq does not support both together."""
    assert not (schema and tools)
    body: dict[str, Any] = {"model": provider.model, "messages": messages, "reasoning_effort": "low"}
    if schema:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}}
    if tools:
        body["tools"] = tools
    return body


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return float(response.headers["retry-after"])
    except (KeyError, ValueError):
        return None


class ModelClient:
    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._http = httpx.Client(timeout=TIMEOUT, transport=transport)

    def call(self, provider: Provider, body: dict[str, Any]) -> Answer:
        try:
            response = self._http.post(provider.url, json=body, headers={"Authorization": f"Bearer {provider.key}"})
        except httpx.TransportError as error:
            raise ModelError(type(error).__name__) from error
        if response.status_code == 429:
            raise RateLimited(_retry_after(response))
        if response.status_code >= 400:
            # The body can repeat the request, but never the key, which travels in a header.
            raise ModelError(f"{provider.name} answered {response.status_code}: {response.text[:300]}")
        try:
            data = response.json()
            message = data["choices"][0]["message"]
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise ModelError(f"{provider.name} sent something unreadable") from error
        usage = data.get("usage") or {}
        return Answer(message, usage.get("prompt_tokens") or 0, usage.get("completion_tokens") or 0)


def typed(message: dict[str, Any]) -> dict[str, Any]:
    """The JSON object in a typed answer. Amounts stay exact."""
    try:
        value = json.loads(message.get("content") or "", parse_float=Decimal)
    except ValueError as error:
        raise ModelError("the answer was not JSON") from error
    if not isinstance(value, dict):
        raise ModelError("the answer was not an object")
    return value
