"""Worker jobs: the API never waits for an MCP server."""

import json
import time
from typing import Any
from uuid import UUID, uuid4

import structlog

from agentforge.core.logging import redact
from agentforge.core.redis import get_redis
from agentforge.execution.mcp.calls import try_tool
from agentforge.execution.mcp.discovery import check_server
from agentforge.execution.queue import get_queue
from agentforge.execution.tools import ToolError

log = structlog.get_logger()

_RESULT_SECONDS = 600


async def enqueue_check(org_id: UUID, server_id: UUID, actor_id: UUID, *, discover: bool) -> None:
    await get_queue().enqueue_job(
        "check_mcp_server", str(org_id), str(server_id), str(actor_id), discover
    )


async def check_mcp_server(
    _ctx: dict[str, Any], org_id: str, server_id: str, actor_id: str, discover: bool
) -> None:
    await check_server(UUID(org_id), UUID(server_id), UUID(actor_id), discover=discover)


def _trial_key(org_id: UUID, tool_id: UUID, call_id: UUID) -> str:
    return f"mcp:trial:{org_id}:{tool_id}:{call_id}"


async def _save_trial(key: str, **result: Any) -> None:
    await get_redis().set(key, json.dumps(result), ex=_RESULT_SECONDS)


async def enqueue_trial(org_id: UUID, tool_id: UUID, arguments: dict[str, Any]) -> UUID:
    """Start one call by hand. The result is kept for a few minutes, not in the database."""
    call_id = uuid4()
    await _save_trial(_trial_key(org_id, tool_id, call_id), status="running")
    await get_queue().enqueue_job(
        "try_mcp_tool", str(org_id), str(tool_id), str(call_id), arguments
    )
    return call_id


async def read_trial(org_id: UUID, tool_id: UUID, call_id: UUID) -> dict[str, Any] | None:
    stored = await get_redis().get(_trial_key(org_id, tool_id, call_id))
    return json.loads(stored) if stored else None


async def try_mcp_tool(
    _ctx: dict[str, Any], org_id: str, tool_id: str, call_id: str, arguments: dict[str, Any]
) -> None:
    key = _trial_key(UUID(org_id), UUID(tool_id), UUID(call_id))
    # The queue repeats a job whose worker disappeared. The tool may already have acted by then.
    if not await get_redis().set(f"{key}:started", "1", nx=True, ex=_RESULT_SECONDS):
        await _save_trial(key, status="failed", output="The worker stopped during the call.")
        return
    started = time.perf_counter()
    try:
        status, output = "succeeded", await try_tool(UUID(org_id), UUID(tool_id), arguments)
    except ToolError as exc:
        status, output = "failed", str(exc)
    except Exception:
        log.exception("mcp_trial_crashed", tool_id=tool_id)
        status, output = "failed", "The call failed unexpectedly."
    latency_ms = round((time.perf_counter() - started) * 1000)
    await _save_trial(key, status=status, output=redact(output), latency_ms=latency_ms)
