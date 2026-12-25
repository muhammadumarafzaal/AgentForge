"""Execution worker. Start with `arq agentforge.worker.WorkerSettings`."""

import asyncio
import json
import smtplib
from contextlib import suppress
from typing import Any
from uuid import UUID

import structlog
from arq import Retry, cron, func
from arq.connections import RedisSettings
from sqlalchemy import select, text

from agentforge.assistants.executor import AssistantExecutor
from agentforge.core.config import get_settings
from agentforge.core.db import get_engine, session_scope
from agentforge.core.logging import configure_logging
from agentforge.core.redis import get_redis
from agentforge.core.security import create_reset_token, decrypt_secret
from agentforge.evaluation.runner import ExperimentExecutor
from agentforge.execution import spans
from agentforge.execution.mcp.jobs import check_mcp_server, try_mcp_tool
from agentforge.execution.runner import RunExecutor
from agentforge.knowledge.ingestion import ingest_document
from agentforge.models import User
from agentforge.services.approvals import expire, notify_workflow
from agentforge.services.email import deliver, enqueue_email
from agentforge.services.exports import build_export
from agentforge.services.lifecycle import delete_due_organizations, remove_expired_exports
from agentforge.services.recovery import requeue_stranded
from agentforge.services.retention import purge_expired_runs
from agentforge.services.trace_export import export_finished_traces
from agentforge.services.webhooks import deliver as attempt_delivery
from agentforge.services.webhooks import enqueue_due
from agentforge.workflows.executor import WorkflowExecutor

log = structlog.get_logger()


async def run_agent(_ctx: dict[str, Any], org_id: str, run_id: str) -> None:
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(run_id=run_id)
    await RunExecutor(UUID(org_id), UUID(run_id)).execute()


async def send_email(ctx: dict[str, Any], payload: bytes) -> None:
    message = json.loads(decrypt_secret(payload))
    try:
        await asyncio.to_thread(deliver, **message)
    except (OSError, smtplib.SMTPException) as exc:
        # Neither the address nor the text is logged.
        log.warning("email_failed", error=type(exc).__name__, attempt=ctx["job_try"])
        raise Retry(defer=30 * ctx["job_try"]) from None


async def send_password_reset(_ctx: dict[str, Any], email: str) -> None:
    async with session_scope() as session:
        user = await session.scalar(select(User).where(User.email == email, User.is_active))
    if user is None:
        return
    token = create_reset_token(user.id, user.password_hash)
    await enqueue_email(
        user.email,
        "Reset your AgentForge password",
        f"Hello {user.name},\n\n"
        "Someone asked to reset the password of your AgentForge account. To choose a new one, open "
        f"this link within 30 minutes:\n\n{get_settings().web_origin}/reset#{token}\n\n"
        "If this was not you, ignore this message. Your password has not changed.\n",
    )


async def deliver_webhook(_ctx: dict[str, Any], org_id: str, delivery_id: str) -> None:
    await attempt_delivery(UUID(org_id), UUID(delivery_id))


async def send_due_webhooks(_ctx: dict[str, Any]) -> None:
    await enqueue_due()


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


async def ingest(_ctx: dict[str, Any], org_id: str, document_id: str, generation: int) -> None:
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(document_id=document_id)
    await ingest_document(UUID(org_id), UUID(document_id), generation)


async def run_experiment(_ctx: dict[str, Any], org_id: str, experiment_id: str) -> None:
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(experiment_id=experiment_id)
    await ExperimentExecutor(UUID(org_id), UUID(experiment_id)).execute()


async def export_data(_ctx: dict[str, Any], org_id: str, export_id: str) -> None:
    await build_export(UUID(org_id), UUID(export_id))


async def remove_scheduled(_ctx: dict[str, Any]) -> None:
    await remove_expired_exports()
    await delete_due_organizations()


async def recover(_ctx: dict[str, Any]) -> None:
    await requeue_stranded()


async def run_assistant(_ctx: dict[str, Any], org_id: str, user_id: str, run_id: str) -> None:
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(run_id=run_id)
    await AssistantExecutor(UUID(org_id), UUID(user_id), UUID(run_id)).execute()


async def purge_memories(_ctx: dict[str, Any]) -> None:
    async with session_scope() as session:
        purged = await session.scalar(text("SELECT purge_expired_memories()"))
        await session.commit()
    if purged:
        log.info("memories_purged", count=purged)


async def purge_runs(_ctx: dict[str, Any]) -> None:
    await purge_expired_runs()


async def export_traces(_ctx: dict[str, Any]) -> None:
    await export_finished_traces()


async def startup(_ctx: dict[str, Any]) -> None:
    configure_logging(json=get_settings().environment == "production")


async def shutdown(_ctx: dict[str, Any]) -> None:
    # Bounded, because the database may be what is failing.
    with suppress(TimeoutError):
        await asyncio.wait_for(spans.flush(), 5)
    await get_engine().dispose()
    await get_redis().aclose()


class WorkerSettings:
    functions = [
        run_agent,
        resume_agent,
        run_workflow,
        expire_approval,
        func(send_email, max_tries=5),
        send_password_reset,
        check_mcp_server,
        try_mcp_tool,
        ingest,
        run_experiment,
        export_data,
        run_assistant,
        deliver_webhook,
    ]
    # arq declares the context as a keyword argument, which it never uses as one.
    cron_jobs = [
        cron(purge_memories, minute=17),  # type: ignore[arg-type]
        cron(remove_scheduled, minute=37),  # type: ignore[arg-type]
        cron(recover, minute=set(range(3, 60, 5))),  # type: ignore[arg-type]
        cron(send_due_webhooks, second={0, 30}),  # type: ignore[arg-type]
        cron(purge_runs, minute=43),  # type: ignore[arg-type]
        cron(export_traces, second={15, 45}),  # type: ignore[arg-type]
    ]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 10
    # Above the longest agent timeout (900 s), which the executor enforces itself.
    job_timeout = 960
    max_tries = 2
    keep_result = 0
    poll_delay = 0.2
