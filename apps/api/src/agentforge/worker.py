"""Execution worker. Start with `arq agentforge.worker.WorkerSettings`."""

from typing import Any
from uuid import UUID

import structlog
from arq import cron
from arq.connections import RedisSettings
from sqlalchemy import text

from agentforge.core.config import get_settings
from agentforge.core.db import get_engine, session_scope
from agentforge.core.logging import configure_logging
from agentforge.core.redis import get_redis
from agentforge.execution.runner import RunExecutor
from agentforge.knowledge.ingestion import ingest_document


async def run_agent(_ctx: dict[str, Any], org_id: str, run_id: str) -> None:
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(run_id=run_id)
    await RunExecutor(UUID(org_id), UUID(run_id)).execute()


async def ingest(_ctx: dict[str, Any], org_id: str, document_id: str, generation: int) -> None:
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(document_id=document_id)
    await ingest_document(UUID(org_id), UUID(document_id), generation)


async def purge_memories(_ctx: dict[str, Any]) -> None:
    async with session_scope() as session:
        purged = await session.scalar(text("SELECT purge_expired_memories()"))
        await session.commit()
    if purged:
        structlog.get_logger().info("memories_purged", count=purged)


async def startup(_ctx: dict[str, Any]) -> None:
    configure_logging(json=get_settings().environment == "production")


async def shutdown(_ctx: dict[str, Any]) -> None:
    await get_engine().dispose()
    await get_redis().aclose()


class WorkerSettings:
    functions = [run_agent, ingest]
    # Hourly. arq declares the context as a keyword argument, which it never uses as one.
    cron_jobs = [cron(purge_memories, minute=17)]  # type: ignore[arg-type]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 10
    # Above the longest agent timeout (900 s), which the executor enforces itself.
    job_timeout = 960
    max_tries = 2
    keep_result = 0
    poll_delay = 0.2
