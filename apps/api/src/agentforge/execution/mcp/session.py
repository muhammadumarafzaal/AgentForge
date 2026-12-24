"""Connections to MCP servers, with limits on time and size and with safe error messages."""

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import httpx2
from mcp import (
    Client,
    MCPError,
    RequestTimeoutError,
    SessionNotFoundError,
    StdioServerParameters,
    stdio_client,
)
from mcp.client import Transport
from mcp.client.streamable_http import streamable_http_client
from mcp_types import (
    CONNECTION_CLOSED,
    INTERNAL_ERROR,
    PARSE_ERROR,
    CallToolResult,
    Implementation,
    Tool,
)

from agentforge.core.config import get_settings
from agentforge.core.logging import REDACTED, redact
from agentforge.core.outbound import (
    BlockedAddress,
    ResponseTooLarge,
    outbound_client,
    parse_hosts,
)
from agentforge.core.security import decrypt_secret
from agentforge.execution.mcp.definitions import clean_text
from agentforge.execution.tools import ToolError
from agentforge.models import McpServer, McpTransport

CONNECT_SECONDS = 15
CALL_SECONDS = 60
LIST_SECONDS = 30
_CLOSE_SECONDS = 3
# The SDK gives a local process a few seconds to exit before it kills it.
_KILL_SECONDS = 10
_MAX_RESPONSE_BYTES = 1_000_000
_MAX_PAGES = 10
MAX_TOOLS = 200

# The SDK logs what it could not parse, which may quote a response or a credential.
logging.getLogger("mcp").setLevel(logging.CRITICAL)


class ServerFailure(ToolError):
    """The server could not be used, as opposed to a tool that reported an error."""


class _AccessRefused(httpx2.RequestError):
    pass


@dataclass(frozen=True)
class Target:
    """What is needed to reach one server, copied so that no database session stays open."""

    server_id: UUID
    name: str
    url: str | None = None
    stdio: StdioServerParameters | None = field(default=None, repr=False)
    headers: dict[str, str] = field(default_factory=dict, repr=False)

    @classmethod
    def of(cls, server: McpServer) -> "Target":
        if server.transport is McpTransport.STDIO:
            entry = get_settings().mcp_stdio_servers.get(server.stdio_id or "")
            if entry is None:
                raise ServerFailure("The operator no longer offers this local server.")
            env = {key: value.get_secret_value() for key, value in entry.env.items()}
            parameters = StdioServerParameters(command=entry.command, args=entry.args, env=env)
            return cls(server.id, server.name, stdio=parameters)
        headers = {}
        if server.auth_header and server.encrypted_auth_value:
            try:
                headers[server.auth_header] = decrypt_secret(server.encrypted_auth_value)
            except RuntimeError:
                raise ServerFailure(
                    "The stored credential cannot be read. Enter it again."
                ) from None
        return cls(server.id, server.name, url=server.url, headers=headers)

    @property
    def _secrets(self) -> list[str]:
        environment = (self.stdio.env or {}) if self.stdio else {}
        values = [*self.headers.values(), *environment.values()]
        # "Bearer abc": the token alone is as sensitive as the whole value.
        values += [value.rpartition(" ")[2] for value in values]
        return [value for value in values if len(value) >= 8]

    def leaks(self, text: str) -> bool:
        return any(secret in text for secret in self._secrets)

    def scrub(self, text: str) -> str:
        """Remove this server's own credentials and anything else that looks like a secret."""
        for secret in self._secrets:
            text = text.replace(secret, REDACTED)
        return redact(clean_text(text))


async def _refuse_unauthorized(response: httpx2.Response) -> None:
    if response.status_code in (401, 403):
        raise _AccessRefused(f"HTTP {response.status_code}")


@asynccontextmanager
async def _transport(target: Target) -> AsyncIterator[Any]:
    if target.stdio is not None:
        with open(os.devnull, "w") as errlog:  # noqa: ASYNC230  # opening the null device never blocks
            async with stdio_client(target.stdio, errlog=errlog) as streams:
                yield streams
        return
    async with outbound_client(
        allowed_hosts=parse_hosts(get_settings().mcp_allowed_hosts),
        headers=target.headers,
        read_timeout=CALL_SECONDS,
        total_timeout=CALL_SECONDS,
        max_response_bytes=_MAX_RESPONSE_BYTES,
    ) as http:
        http.event_hooks = {"response": [_refuse_unauthorized]}
        async with streamable_http_client(
            target.url or "",
            http_client=http,
            # Above the response limit, so that limit is the one that reports the problem.
            max_sse_event_size=2 * _MAX_RESPONSE_BYTES,
            keep_open_on_network_error=True,
        ) as streams:
            yield streams


def _causes(exc: BaseException | None) -> list[BaseException]:
    """The exception with everything it wraps, most specific last."""
    if exc is None:
        return []
    inner = list(exc.exceptions) if isinstance(exc, BaseExceptionGroup) else [exc.__cause__]
    return [exc, *(cause for item in inner for cause in _causes(item))]


_MESSAGES: tuple[tuple[type[BaseException] | tuple[type[BaseException], ...], str], ...] = (
    (BlockedAddress, "The address of the MCP server is not allowed."),
    (ResponseTooLarge, "The MCP server sent a response that is too large."),
    (_AccessRefused, "The MCP server refused access. Check its credentials."),
    (httpx2.ConnectTimeout, "The MCP server could not be reached in time."),
    (
        (httpx2.TimeoutException, RequestTimeoutError, TimeoutError),
        "The MCP server did not respond in time.",
    ),
    (httpx2.ConnectError, "The MCP server could not be reached."),
    (httpx2.HTTPError, "The connection to the MCP server failed."),
    (OSError, "The local MCP server could not be started."),
)


def _failure(target: Target, exc: Exception) -> ToolError:
    if isinstance(exc, ToolError):
        return exc
    causes = _causes(exc)
    for kinds, message in _MESSAGES:
        if any(isinstance(cause, kinds) for cause in causes):
            return ServerFailure(message)
    error = next((cause for cause in causes if isinstance(cause, MCPError)), None)
    if error is None or error.code == PARSE_ERROR:
        return ServerFailure("The MCP server sent a response that could not be understood.")
    if error.code == CONNECTION_CLOSED or isinstance(error, SessionNotFoundError):
        return ServerFailure("The MCP server closed the connection.")
    message = f"The MCP server reported an error: {target.scrub(error.message)[:300]}"
    return ServerFailure(message) if error.code == INTERNAL_ERROR else ToolError(message)


class McpSession:
    """One open connection.

    The SDK must close a connection in the task that opened it, but the steps of a run execute in
    different tasks. So each connection lives in a task of its own.
    """

    def __init__(self, target: Target) -> None:
        self.target = target
        self._closing = asyncio.Event()
        self._ready: asyncio.Future[Client] = asyncio.get_running_loop().create_future()
        self._task = asyncio.create_task(self._serve())

    async def _serve(self) -> None:
        transport: Transport = _transport(self.target)
        client = Client(
            transport,
            client_info=Implementation(name="AgentForge", version="0.1.0"),
            cache=None,
            # Results are untrusted text here. Validating them would add requests to the server.
            validate_tool_results=False,
        )
        try:
            async with client:
                self._ready.set_result(client)
                await self._closing.wait()
        except Exception as exc:
            # Later failures also reach the request that was waiting for an answer.
            if not self._ready.done():
                self._ready.set_exception(exc)
        finally:
            self._ready.cancel()

    async def client(self) -> Client:
        try:
            async with asyncio.timeout(CONNECT_SECONDS):
                return await asyncio.shield(self._ready)
        except Exception as exc:
            raise _failure(self.target, exc) from None

    async def list_tools(self) -> tuple[list[Tool], bool]:
        """Return the tools, and whether the server has more than the limits allow."""
        client = await self.client()
        tools: list[Tool] = []
        cursor: str | None = None
        try:
            async with asyncio.timeout(LIST_SECONDS):
                for _ in range(_MAX_PAGES):
                    page = await client.list_tools(cursor=cursor)
                    tools += page.tools
                    cursor = page.next_cursor
                    if cursor is None or len(tools) >= MAX_TOOLS:
                        break
        except Exception as exc:
            raise _failure(self.target, exc) from None
        return tools[:MAX_TOOLS], cursor is not None or len(tools) > MAX_TOOLS

    async def call(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        client = await self.client()
        try:
            async with asyncio.timeout(CALL_SECONDS):
                return await client.call_tool(name, arguments)
        except Exception as exc:
            raise _failure(self.target, exc) from None

    async def aclose(self) -> None:
        self._closing.set()
        try:
            if self._ready.done():
                await asyncio.wait({self._task}, timeout=_CLOSE_SECONDS)
        finally:
            self._task.cancel()
        await asyncio.wait({self._task}, timeout=_KILL_SECONDS)


class SessionPool:
    """Keeps one session per server until it is closed."""

    def __init__(self) -> None:
        self._sessions: dict[UUID, McpSession] = {}

    async def get(self, target: Target) -> McpSession:
        session = self._sessions.get(target.server_id)
        if session is not None and session.target != target:
            # The address or the credentials were changed since.
            await self.discard(target.server_id)
            session = None
        if session is None:
            session = self._sessions[target.server_id] = McpSession(target)
        return session

    async def discard(self, server_id: UUID) -> None:
        """Close a session that failed, so the next call opens a new one."""
        if session := self._sessions.pop(server_id, None):
            await session.aclose()

    async def aclose(self) -> None:
        sessions, self._sessions = list(self._sessions.values()), {}
        await asyncio.gather(*(session.aclose() for session in sessions))

    async def __aenter__(self) -> "SessionPool":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()
