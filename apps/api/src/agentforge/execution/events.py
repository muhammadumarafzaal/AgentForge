"""Run events travel through a Redis stream, so clients can reconnect without losing any."""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from agentforge.core.redis import get_redis

TERMINAL_EVENTS = {"run.succeeded", "run.failed", "run.cancelled"}
_TTL_SECONDS = 3600
# Slightly above the longest run, so an abandoned stream cannot live forever.
_ACTIVE_TTL_SECONDS = 7200
# An approval can take up to a week.
_WAITING_TTL_SECONDS = 8 * 24 * 3600
APPROVAL_REQUESTED = "approval.requested"
# A workflow run asks first. It waits once the steps that do not depend on the answer are done.
WORKFLOW_WAITING = "run.waiting_approval"


@dataclass(frozen=True)
class RunEvent:
    id: str
    type: str
    data: dict[str, Any]


def _stream(run_id: UUID) -> str:
    return f"run:{run_id}:events"


def _cancel_key(run_id: UUID) -> str:
    return f"run:{run_id}:cancel"


async def publish(run_id: UUID, event_type: str, **data: Any) -> None:
    if event_type in TERMINAL_EVENTS:
        ttl = _TTL_SECONDS
    else:
        waiting = event_type in (APPROVAL_REQUESTED, WORKFLOW_WAITING)
        ttl = _WAITING_TTL_SECONDS if waiting else _ACTIVE_TTL_SECONDS
    async with get_redis().pipeline(transaction=True) as pipe:
        pipe.xadd(_stream(run_id), {"type": event_type, "data": json.dumps(data, default=str)})
        pipe.expire(_stream(run_id), ttl)
        await pipe.execute()


async def read(run_id: UUID, after: str = "0", *, block_ms: int = 5000) -> list[RunEvent]:
    """Return events after an id, waiting up to `block_ms` for the first one."""
    result = await get_redis().xread({_stream(run_id): after}, count=200, block=block_ms)
    return [
        RunEvent(event_id, fields["type"], json.loads(fields["data"]))
        for _, entries in result
        for event_id, fields in entries
    ]


async def follow(run_id: UUID, after: str = "0") -> AsyncIterator[RunEvent | None]:
    """Yield events until the run ends. Yields None when idle, so callers can check on the run."""
    while True:
        events = await read(run_id, after)
        if not events:
            yield None
        for event in events:
            after = event.id
            yield event
            if event.type in TERMINAL_EVENTS:
                return


async def reset(run_id: UUID) -> None:
    """Forget the events of a run that failed and is about to continue."""
    await get_redis().delete(_stream(run_id), _cancel_key(run_id))


async def request_cancel(run_id: UUID) -> None:
    await get_redis().set(_cancel_key(run_id), "1", ex=_ACTIVE_TTL_SECONDS)


async def cancel_requested(run_id: UUID) -> bool:
    return bool(await get_redis().exists(_cancel_key(run_id)))
