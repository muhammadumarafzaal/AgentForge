"""Counters for the operator, shared by all processes. They contain nothing about tenants."""

import structlog

from agentforge.core.redis import get_redis

log = structlog.get_logger()

_KEY = "metrics:counters"


async def count(name: str, amount: int = 1) -> None:
    try:
        async with get_redis().pipeline() as pipe:
            pipe.hincrby(_KEY, name, amount)
            await pipe.execute()
    except Exception as error:
        # A number that is missing must not fail the work it was counting.
        log.warning("metric_not_counted", metric=name, error=type(error).__name__)


async def counters() -> dict[str, int]:
    async with get_redis().pipeline() as pipe:
        pipe.hgetall(_KEY)
        (stored,) = await pipe.execute()
    return {name: int(value) for name, value in stored.items()}
