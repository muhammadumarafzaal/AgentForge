from functools import lru_cache
from uuid import UUID

from arq.connections import ArqRedis
from redis.asyncio import ConnectionPool

from agentforge.core.config import get_settings


@lru_cache
def get_queue() -> ArqRedis:
    # Separate from get_redis(): arq needs undecoded responses.
    return ArqRedis(connection_pool=ConnectionPool.from_url(get_settings().redis_url))


async def enqueue_run(org_id: UUID, run_id: UUID) -> None:
    # The job id makes a repeated enqueue of the same run a no-op.
    await get_queue().enqueue_job("run_agent", str(org_id), str(run_id), _job_id=f"run:{run_id}")
