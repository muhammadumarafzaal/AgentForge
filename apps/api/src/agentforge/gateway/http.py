"""Shared HTTP behaviour for the httpx-based adapters."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx

from agentforge.gateway.types import ErrorKind, ProviderError, ToolCall

TIMEOUT = httpx.Timeout(connect=10, read=120, write=30, pool=10)


def error_kind(status: int) -> ErrorKind:
    if status in (401, 403):
        return ErrorKind.AUTH
    if status == 429:
        return ErrorKind.RATE_LIMIT
    if status == 408:
        return ErrorKind.TIMEOUT
    if status >= 500:
        return ErrorKind.UNAVAILABLE
    return ErrorKind.INVALID_REQUEST


def parse_retry_after(value: str | None) -> float | None:
    try:
        return max(0.0, float(value)) if value else None
    except ValueError:
        return None


def _message(body: bytes, status: int) -> str:
    """Pull the provider's message out of an error body, bounded in size."""
    try:
        error = json.loads(body)
        error = error[0] if isinstance(error, list) else error
        error = error.get("error", error)
        text = error if isinstance(error, str) else error.get("message")
    except (ValueError, AttributeError, IndexError, TypeError):
        text = None
    return str(text or f"The provider returned HTTP {status}.")[:500]


class HttpClient:
    def __init__(
        self,
        base_url: str,
        headers: dict[str, str] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        # Redirects stay off so an allowlisted host cannot forward requests elsewhere.
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers=headers,
            timeout=TIMEOUT,
            transport=transport,
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    @asynccontextmanager
    async def _request(self, method: str, url: str, **kwargs: Any) -> AsyncIterator[httpx.Response]:
        try:
            async with self._client.stream(method, url, **kwargs) as response:
                if not response.is_success:
                    raise ProviderError(
                        error_kind(response.status_code),
                        _message(await response.aread(), response.status_code),
                        retry_after=parse_retry_after(response.headers.get("retry-after")),
                    )
                yield response
        except httpx.TimeoutException:
            raise ProviderError(
                ErrorKind.TIMEOUT, "The provider did not respond in time."
            ) from None
        except httpx.HTTPError as exc:
            raise ProviderError(
                ErrorKind.UNAVAILABLE, f"Could not reach the provider ({type(exc).__name__})."
            ) from None

    async def get_json(self, url: str, **kwargs: Any) -> dict[str, Any]:
        async with self._request("GET", url, **kwargs) as response:
            return decode_object(await response.aread())

    async def post_json(self, url: str, body: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        async with self._request("POST", url, json=body, **kwargs) as response:
            return decode_object(await response.aread())

    async def post_lines(self, url: str, body: dict[str, Any], **kwargs: Any) -> AsyncIterator[str]:
        async with self._request("POST", url, json=body, **kwargs) as response:
            async for line in response.aiter_lines():
                if line.strip():
                    yield line

    async def post_sse(
        self, url: str, body: dict[str, Any], **kwargs: Any
    ) -> AsyncIterator[dict[str, Any]]:
        async for line in self.post_lines(url, body, **kwargs):
            if line.startswith("data:"):
                data = line[5:].strip()
                if data == "[DONE]":
                    return
                yield decode_object(data)


def decode_object(data: bytes | str) -> dict[str, Any]:
    try:
        value = json.loads(data)
    except ValueError:
        value = None
    if not isinstance(value, dict):
        raise ProviderError(ErrorKind.BAD_OUTPUT, "The provider sent a malformed response.")
    return value


def tool_call(call_id: str, name: str, arguments: str) -> ToolCall:
    try:
        parsed = json.loads(arguments or "{}")
    except ValueError:
        parsed = None
    return ToolCall(call_id, name, parsed if isinstance(parsed, dict) else None)
