import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from agentforge.gateway.http import HttpClient, tool_call
from agentforge.gateway.types import (
    Completed,
    ErrorKind,
    Message,
    ModelInfo,
    ModelRequest,
    ProviderError,
    ProviderKind,
    StopReason,
    StreamEvent,
    TextDelta,
    Usage,
)

_STOP = {
    "stop": StopReason.END,
    "tool_calls": StopReason.TOOL_USE,
    "length": StopReason.MAX_TOKENS,
}


class OpenAIProvider:
    """OpenAI Chat Completions."""

    kind = ProviderKind.OPENAI
    base_url = "https://api.openai.com/v1/"
    max_tokens_field = "max_completion_tokens"

    def __init__(self, api_key: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._http = HttpClient(self.base_url, {"Authorization": f"Bearer {api_key}"}, transport)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def list_models(self) -> list[ModelInfo]:
        body = await self._http.get_json("models")
        return [ModelInfo(m["id"], m["id"]) for m in body.get("data", [])]

    @staticmethod
    def _message(message: Message) -> dict[str, Any]:
        if message.role == "tool":
            return {
                "role": "tool",
                "tool_call_id": message.tool_call_id,
                "content": message.content,
            }
        result: dict[str, Any] = {"role": message.role, "content": message.content}
        if message.tool_calls:
            result["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": json.dumps(call.arguments or {})},
                }
                for call in message.tool_calls
            ]
        return result

    def _body(self, request: ModelRequest) -> dict[str, Any]:
        messages = [self._message(m) for m in request.messages]
        if request.system:
            messages.insert(0, {"role": "system", "content": request.system})
        body: dict[str, Any] = {
            "model": request.model,
            "messages": messages,
            self.max_tokens_field: request.max_output_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if request.temperature is not None:
            body["temperature"] = request.temperature
        if request.output_schema:
            # Strict mode rejects many valid schemas, for example any with an optional property.
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "answer", "schema": request.output_schema, "strict": False},
            }
        if request.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in request.tools
            ]
        return body

    async def stream(self, request: ModelRequest) -> AsyncIterator[StreamEvent]:
        text: list[str] = []
        calls: dict[int, dict[str, str]] = {}
        finish: str | None = None
        usage = Usage()
        async for chunk in self._http.post_sse("chat/completions", self._body(request)):
            if error := chunk.get("error"):
                raise ProviderError(ErrorKind.UNAVAILABLE, str(error.get("message"))[:500])
            # Groq also reports it in a field of its own.
            if counts := chunk.get("usage") or (chunk.get("x_groq") or {}).get("usage"):
                usage = Usage(
                    counts.get("prompt_tokens", 0),
                    counts.get("completion_tokens", 0),
                    (counts.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0,
                )
            for choice in chunk.get("choices", []):
                finish = choice.get("finish_reason") or finish
                delta = choice.get("delta") or {}
                if content := delta.get("content"):
                    text.append(content)
                    yield TextDelta(content)
                for part in delta.get("tool_calls") or []:
                    call = calls.setdefault(part["index"], {"id": "", "name": "", "arguments": ""})
                    call["id"] = part.get("id") or call["id"]
                    function = part.get("function") or {}
                    call["name"] += function.get("name") or ""
                    call["arguments"] += function.get("arguments") or ""
        if finish == "content_filter":
            raise ProviderError(
                ErrorKind.REFUSED,
                "The provider's content filter stopped this response.",
                usage=usage,
            )
        if finish not in _STOP:
            raise ProviderError(
                ErrorKind.BAD_OUTPUT, "The response ended before it was complete.", usage=usage
            )
        yield Completed(
            Message(
                "assistant",
                "".join(text),
                tuple(
                    tool_call(c["id"], c["name"], c["arguments"]) for _, c in sorted(calls.items())
                ),
            ),
            _STOP[finish],
            usage,
        )
