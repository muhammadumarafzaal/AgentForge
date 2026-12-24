from collections.abc import AsyncIterator
from typing import Any

import anthropic

from agentforge.gateway.http import error_kind, parse_retry_after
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

_STOP = {
    "end_turn": StopReason.END,
    "stop_sequence": StopReason.END,
    "tool_use": StopReason.TOOL_USE,
    "max_tokens": StopReason.MAX_TOKENS,
}
_ERROR_TYPES = {
    "rate_limit_error": ErrorKind.RATE_LIMIT,
    "overloaded_error": ErrorKind.UNAVAILABLE,
    "api_error": ErrorKind.UNAVAILABLE,
    "authentication_error": ErrorKind.AUTH,
    "permission_error": ErrorKind.AUTH,
    "timeout_error": ErrorKind.TIMEOUT,
}


def _translate(exc: Exception) -> ProviderError:
    if isinstance(exc, anthropic.APITimeoutError):
        return ProviderError(ErrorKind.TIMEOUT, "The provider did not respond in time.")
    if isinstance(exc, anthropic.APIStatusError):
        # An error inside a stream arrives with status 200, so the error type is checked first.
        kind = _ERROR_TYPES.get(str(exc.type)) or error_kind(exc.status_code)
        return ProviderError(
            kind,
            str(exc.message)[:500],
            retry_after=parse_retry_after(exc.response.headers.get("retry-after")),
        )
    if isinstance(exc, anthropic.APIConnectionError):
        return ProviderError(ErrorKind.UNAVAILABLE, "Could not reach the provider.")
    return ProviderError(ErrorKind.BAD_OUTPUT, "The provider sent a malformed response.")


class AnthropicProvider:
    """Anthropic Messages API through the official SDK."""

    kind = ProviderKind.ANTHROPIC

    def __init__(self, api_key: str, http_client: Any = None) -> None:
        # The gateway owns retries, so attempts are counted and recorded in one place. The base URL
        # is explicit so a server environment variable cannot redirect tenant credentials.
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key,
            base_url="https://api.anthropic.com",
            max_retries=0,
            timeout=120.0,
            http_client=http_client,
        )

    async def aclose(self) -> None:
        await self._client.close()

    async def list_models(self) -> list[ModelInfo]:
        try:
            return [
                ModelInfo(m.id, m.display_name, m.max_input_tokens)
                async for m in self._client.models.list(limit=100)
            ]
        except anthropic.APIError as exc:
            raise _translate(exc) from None

    @staticmethod
    def _messages(messages: list[Message]) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for message in messages:
            if message.role == "tool":
                block = {
                    "type": "tool_result",
                    "tool_use_id": message.tool_call_id,
                    "content": message.content,
                    "is_error": message.is_error,
                }
                # Results of parallel calls must share one user message.
                last = result[-1]
                if last["role"] == "user" and isinstance(last["content"], list):
                    last["content"].append(block)
                else:
                    result.append({"role": "user", "content": [block]})
            elif message.role == "assistant":
                if message.native_kind is ProviderKind.ANTHROPIC:
                    result.append({"role": "assistant", "content": message.native})
                    continue
                content: list[dict[str, Any]] = []
                if message.content:
                    content.append({"type": "text", "text": message.content})
                content += [
                    {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments or {}}
                    for c in message.tool_calls
                ]
                result.append({"role": "assistant", "content": content})
            else:
                result.append({"role": "user", "content": message.content})
        return result

    async def stream(self, request: ModelRequest) -> AsyncIterator[StreamEvent]:
        params: dict[str, Any] = {
            "model": request.model,
            "max_tokens": request.max_output_tokens,
            "messages": self._messages(request.messages),
        }
        if request.system:
            params["system"] = request.system
        output_config: dict[str, Any] = {}
        if request.effort:
            output_config["effort"] = request.effort
        if request.output_schema:
            # The API accepts a subset of JSON Schema. The SDK moves the rest into descriptions.
            schema = anthropic.transform_schema(request.output_schema)
            output_config["format"] = {"type": "json_schema", "schema": schema}
        if output_config:
            params["output_config"] = output_config
        if request.tools:
            params["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters}
                for t in request.tools
            ]
        try:
            async with self._client.messages.stream(**params) as stream:
                async for text in stream.text_stream:
                    yield TextDelta(text)
                final = await stream.get_final_message()
        except (anthropic.APIError, ValueError) as exc:
            raise _translate(exc) from None

        counts = final.usage
        cached = counts.cache_read_input_tokens or 0
        usage = Usage(
            counts.input_tokens + cached + (counts.cache_creation_input_tokens or 0),
            counts.output_tokens,
            cached,
        )
        if final.stop_reason == "refusal":
            raise ProviderError(ErrorKind.REFUSED, "The model declined this request.", usage=usage)
        if final.stop_reason not in _STOP:
            raise ProviderError(
                ErrorKind.BAD_OUTPUT, f"The model stopped early: {final.stop_reason}.", usage=usage
            )
        yield Completed(
            Message(
                "assistant",
                "".join(b.text for b in final.content if b.type == "text"),
                tuple(
                    ToolCall(b.id, b.name, b.input if isinstance(b.input, dict) else None)
                    for b in final.content
                    if b.type == "tool_use"
                ),
                native=[b.to_dict(mode="json") for b in final.content],
                native_kind=ProviderKind.ANTHROPIC,
            ),
            _STOP[final.stop_reason],
            usage,
        )
