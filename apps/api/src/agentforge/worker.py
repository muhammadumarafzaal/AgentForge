"""Execution worker. Start with `arq agentforge.worker.WorkerSettings`."""

from typing import Any
from uuid import UUID

import structlog
from arq.connections import RedisSettings

from agentforge.core.config import get_settings
from agentforge.core.db import get_engine
from agentforge.core.logging import configure_logging
from agentforge.core.redis import get_redis
from agentforge.execution.mcp.jobs import check_mcp_server, try_mcp_tool
from agentforge.execution.runner import RunExecutor


async def run_agent(_ctx: dict[str, Any], org_id: str, run_id: str) -> None:
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(run_id=run_id)
    await RunExecutor(UUID(org_id), UUID(run_id)).execute()


async def startup(_ctx: dict[str, Any]) -> None:
    configure_logging(json=get_settings().environment == "production")


async def shutdown(_ctx: dict[str, Any]) -> None:
    await get_engine().dispose()
    await get_redis().aclose()


class WorkerSettings:
    functions = [run_agent, check_mcp_server, try_mcp_tool]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 10
    # Above the longest agent timeout (900 s), which the executor enforces itself.
    job_timeout = 960
    max_tries = 2
    keep_result = 0
    poll_delay = 0.2
