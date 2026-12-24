"""Execution worker. Start with `arq agentforge.worker.WorkerSettings`."""

from typing import Any
from uuid import UUID

import structlog
from arq.connections import RedisSettings

from agentforge.core.config import get_settings
from agentforge.core.db import get_engine
from agentforge.core.logging import configure_logging
from agentforge.core.redis import get_redis
from agentforge.execution.runner import RunExecutor
from agentforge.services.approvals import expire, notify_workflow
from agentforge.workflows.executor import WorkflowExecutor


async def run_agent(_ctx: dict[str, Any], org_id: str, run_id: str) -> None:
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(run_id=run_id)
    await RunExecutor(UUID(org_id), UUID(run_id)).execute()


async def resume_agent(_ctx: dict[str, Any], org_id: str, run_id: str, approval_id: str) -> None:
    """Continue an agent run after a decision, and then the workflow it belongs to."""
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(run_id=run_id)
    await RunExecutor(UUID(org_id), UUID(run_id), approval_id=UUID(approval_id)).execute()
    await notify_workflow(UUID(org_id), UUID(run_id))


async def run_workflow(_ctx: dict[str, Any], org_id: str, run_id: str) -> None:
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(run_id=run_id)
    await WorkflowExecutor(UUID(org_id), UUID(run_id)).execute()


async def expire_approval(_ctx: dict[str, Any], org_id: str, approval_id: str) -> None:
    await expire(UUID(org_id), UUID(approval_id))


async def startup(_ctx: dict[str, Any]) -> None:
    configure_logging(json=get_settings().environment == "production")


async def shutdown(_ctx: dict[str, Any]) -> None:
    await get_engine().dispose()
    await get_redis().aclose()


class WorkerSettings:
    functions = [run_agent, resume_agent, run_workflow, expire_approval]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 10
    # Above the longest agent timeout (900 s), which the executor enforces itself.
    job_timeout = 960
    max_tries = 2
    keep_result = 0
    poll_delay = 0.2
