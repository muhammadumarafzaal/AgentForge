from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import httpx

from agentforge.gateway.http import HttpClient, decode_object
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
    ToolCall,
    Usage,
)


class OllamaProvider:
    """A self-hosted Ollama server."""

    kind = ProviderKind.OLLAMA

    def __init__(self, base_url: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._http = HttpClient(base_url.rstrip("/") + "/api/", transport=transport)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def list_models(self) -> list[ModelInfo]:
        body = await self._http.get_json("tags")
        return [ModelInfo(m["name"], m["name"]) for m in body.get("models", [])]

    @staticmethod
    def _message(message: Message) -> dict[str, Any]:
        if message.role == "tool":
            return {"role": "tool", "tool_name": message.tool_name, "content": message.content}
        result: dict[str, Any] = {"role": message.role, "content": message.content}
        if message.tool_calls:
            result["tool_calls"] = [
                {"function": {"name": c.name, "arguments": c.arguments or {}}}
                for c in message.tool_calls
            ]
        return result

    async def stream(self, request: ModelRequest) -> AsyncIterator[StreamEvent]:
        messages = [self._message(m) for m in request.messages]
        if request.system:
            messages.insert(0, {"role": "system", "content": request.system})
        options: dict[str, Any] = {"num_predict": request.max_output_tokens}
        if request.temperature is not None:
            options["temperature"] = request.temperature
        body: dict[str, Any] = {
            "model": request.model,
            "messages": messages,
            "stream": True,
            "options": options,
        }
        if request.output_schema:
            body["format"] = request.output_schema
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

        text: list[str] = []
        calls: list[ToolCall] = []
        async for line in self._http.post_lines("chat", body):
            chunk = decode_object(line)
            if error := chunk.get("error"):
                raise ProviderError(ErrorKind.UNAVAILABLE, str(error)[:500])
            message = chunk.get("message") or {}
            if content := message.get("content"):
                text.append(content)
                yield TextDelta(content)
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                args = function.get("arguments")
                calls.append(
                    ToolCall(
                        call.get("id") or uuid4().hex,
                        function.get("name", ""),
                        args if isinstance(args, dict) else None,
                    )
                )
            if chunk.get("done"):
                stop = StopReason.TOOL_USE if calls else StopReason.END
                yield Completed(
                    Message("assistant", "".join(text), tuple(calls)),
                    StopReason.MAX_TOKENS if chunk.get("done_reason") == "length" else stop,
                    Usage(chunk.get("prompt_eval_count", 0), chunk.get("eval_count", 0)),
                )
                return
        raise ProviderError(ErrorKind.BAD_OUTPUT, "The response ended before it was complete.")
