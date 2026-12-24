from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import httpx

from agentforge.gateway.http import HttpClient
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

_BLOCKED = {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"}


class GeminiProvider:
    """Google Gemini API (generateContent)."""

    kind = ProviderKind.GEMINI

    def __init__(self, api_key: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._http = HttpClient(
            "https://generativelanguage.googleapis.com/v1beta/",
            {"x-goog-api-key": api_key},
            transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def list_models(self) -> list[ModelInfo]:
        body = await self._http.get_json("models", params={"pageSize": 1000})
        return [
            ModelInfo(
                m["name"].removeprefix("models/"),
                m.get("displayName", m["name"]),
                m.get("inputTokenLimit"),
            )
            for m in body.get("models", [])
            if "generateContent" in m.get("supportedGenerationMethods", [])
        ]

    @staticmethod
    def _contents(messages: list[Message]) -> list[dict[str, Any]]:
        contents: list[dict[str, Any]] = []
        for message in messages:
            if message.role == "tool":
                key = "error" if message.is_error else "result"
                part = {
                    "functionResponse": {
                        "name": message.tool_name,
                        "response": {key: message.content},
                    }
                }
                last = contents[-1]
                if last["role"] == "user" and "functionResponse" in last["parts"][0]:
                    last["parts"].append(part)
                else:
                    contents.append({"role": "user", "parts": [part]})
            elif message.role == "assistant":
                # Native parts carry thought signatures, which must be returned as received.
                parts = (
                    message.native
                    if message.native_kind is ProviderKind.GEMINI
                    else [{"text": message.content}] * bool(message.content)
                    + [
                        {"functionCall": {"name": c.name, "args": c.arguments or {}}}
                        for c in message.tool_calls
                    ]
                )
                contents.append({"role": "model", "parts": parts})
            else:
                contents.append({"role": "user", "parts": [{"text": message.content}]})
        return contents

    async def stream(self, request: ModelRequest) -> AsyncIterator[StreamEvent]:
        generation: dict[str, Any] = {"maxOutputTokens": request.max_output_tokens}
        if request.temperature is not None:
            generation["temperature"] = request.temperature
        if request.output_schema:
            generation["responseMimeType"] = "application/json"
            generation["responseJsonSchema"] = request.output_schema
        body: dict[str, Any] = {
            "contents": self._contents(request.messages),
            "generationConfig": generation,
        }
        if request.system:
            body["systemInstruction"] = {"parts": [{"text": request.system}]}
        if request.tools:
            body["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": t.name,
                            "description": t.description,
                            "parametersJsonSchema": t.parameters,
                        }
                        for t in request.tools
                    ]
                }
            ]

        parts: list[dict[str, Any]] = []
        text: list[str] = []
        calls: list[ToolCall] = []
        finish: str | None = None
        usage = Usage()
        url = f"models/{quote(request.model, safe='')}:streamGenerateContent"
        async for chunk in self._http.post_sse(url, body, params={"alt": "sse"}):
            if counts := chunk.get("usageMetadata"):
                usage = Usage(
                    counts.get("promptTokenCount", 0),
                    counts.get("candidatesTokenCount", 0) + counts.get("thoughtsTokenCount", 0),
                    counts.get("cachedContentTokenCount", 0),
                )
            if (chunk.get("promptFeedback") or {}).get("blockReason"):
                finish = "SAFETY"
            for candidate in chunk.get("candidates", [])[:1]:
                finish = candidate.get("finishReason") or finish
                for part in (candidate.get("content") or {}).get("parts", []):
                    parts.append(part)
                    if call := part.get("functionCall"):
                        args = call.get("args") or {}
                        calls.append(
                            ToolCall(
                                call.get("id") or uuid4().hex,
                                call["name"],
                                args if isinstance(args, dict) else None,
                            )
                        )
                    elif part.get("text") and not part.get("thought"):
                        text.append(part["text"])
                        yield TextDelta(part["text"])
        if finish in _BLOCKED:
            raise ProviderError(
                ErrorKind.REFUSED,
                "The provider's safety filter stopped this response.",
                usage=usage,
            )
        if finish not in ("STOP", "MAX_TOKENS"):
            raise ProviderError(
                ErrorKind.BAD_OUTPUT, f"The response ended unexpectedly ({finish}).", usage=usage
            )
        stop = StopReason.TOOL_USE if calls else StopReason.END
        yield Completed(
            Message(
                "assistant",
                "".join(text),
                tuple(calls),
                native=parts,
                native_kind=ProviderKind.GEMINI,
            ),
            StopReason.MAX_TOKENS if finish == "MAX_TOKENS" else stop,
            usage,
        )
