"""Providers that offer other companies' models behind OpenAI's Chat Completions format."""

import json
from decimal import Decimal, InvalidOperation
from typing import Any

from agentforge.gateway.openai import OpenAIProvider
from agentforge.gateway.types import ModelInfo, ModelRequest, Price, ProviderKind


def _describe_schema(body: dict[str, Any], schema: dict[str, Any]) -> None:
    """Not every model behind these providers can be held to a schema, so it is also asked for it.
    The platform checks the answer in any case."""
    text = (
        "Answer with nothing but a JSON value that matches this JSON Schema:\n"
        f"{json.dumps(schema, ensure_ascii=False)}"
    )
    messages = body["messages"]
    if messages[0]["role"] == "system":
        text = f"{messages.pop(0)['content']}\n\n{text}"
    messages.insert(0, {"role": "system", "content": text})


def _price(listed: dict[str, Any]) -> Price | None:
    """Prices are listed per token. One that depends on more than the tokens counts as unknown."""
    try:
        prompt, completion = Decimal(listed["prompt"]), Decimal(listed["completion"])
        cached = Decimal(listed["input_cache_read"]) if "input_cache_read" in listed else None
        per_request = Decimal(listed.get("request") or 0)
    except (KeyError, InvalidOperation, TypeError):
        return None
    # A router reports -1, because the price is that of the model it picks.
    if min(prompt, completion) < 0 or per_request or listed.get("overrides"):
        return None
    million = Decimal(1_000_000)
    return Price(
        prompt * million, completion * million, None if cached is None else cached * million
    )


class OpenRouterProvider(OpenAIProvider):
    kind = ProviderKind.OPENROUTER
    base_url = "https://openrouter.ai/api/v1/"
    max_tokens_field = "max_tokens"

    async def list_models(self) -> list[ModelInfo]:
        # The list is public. Only this request shows whether the key works.
        await self._http.get_json("key")
        body = await self._http.get_json("models")
        return [
            ModelInfo(
                m["id"],
                m.get("name") or m["id"],
                m.get("context_length"),
                _price(m.get("pricing") or {}),
            )
            for m in body.get("data", [])
            if (m.get("architecture") or {}).get("output_modalities") == ["text"]
        ]

    def _body(self, request: ModelRequest) -> dict[str, Any]:
        body = super()._body(request)
        if request.output_schema:
            _describe_schema(body, request.output_schema)
        return body


class GroqProvider(OpenAIProvider):
    kind = ProviderKind.GROQ
    base_url = "https://api.groq.com/openai/v1/"

    # Models for speech and for classifying prompts are on the same list.
    _OTHER = ("whisper", "orpheus", "prompt-guard")

    async def list_models(self) -> list[ModelInfo]:
        body = await self._http.get_json("models")
        return [
            ModelInfo(m["id"], m["id"], m.get("context_window"))
            for m in body.get("data", [])
            if m.get("active", True) and not any(word in m["id"] for word in self._OTHER)
        ]

    def _body(self, request: ModelRequest) -> dict[str, Any]:
        body = super()._body(request)
        if request.output_schema:
            # Groq cannot combine a schema with streaming or tools.
            del body["response_format"]
            _describe_schema(body, request.output_schema)
        return body
