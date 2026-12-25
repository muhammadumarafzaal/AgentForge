"""Queues work again that the database expects to be done and that no queue holds any more.

Normally the queue delivers a job again when its worker disappears. This is for the rest: Redis lost
its data, or was unavailable at the moment when something should have been queued.
"""

from collections import Counter
from datetime import timedelta
from uuid import UUID

import structlog
from sqlalchemy import text

from agentforge.core.db import session_scope
from agentforge.execution.queue import (
    enqueue_agent_resume,
    enqueue_assistant,
    enqueue_experiment,
    enqueue_ingestion,
    enqueue_run,
    enqueue_workflow,
)
from agentforge.services.approvals import expire, latest_approval

log = structlog.get_logger()

# Longer than any job may take, so nothing that is still being worked on is touched.
IDLE = timedelta(minutes=20)


async def _requeue(org_id: UUID, kind: str, item_id: UUID, part: int) -> None:
    """Every job has the id it had before, so queuing it is harmless when the queue still has it.
    The job itself then decides what is left to do."""
    match kind:
        case "agent_run":
            async with session_scope(org_id=org_id) as session:
                approval = await latest_approval(session, item_id)
            if approval:
                await enqueue_agent_resume(org_id, item_id, approval.id)
            else:
                await enqueue_run(org_id, item_id)
        case "workflow_run":
            await enqueue_workflow(org_id, item_id, "recover")
        case "approval":
            await expire(org_id, item_id)
        case "experiment":
            await enqueue_experiment(org_id, item_id, part)
        case "document":
            await enqueue_ingestion(org_id, item_id, part)


async def requeue_stranded(idle: timedelta = IDLE) -> None:
    async with session_scope() as session:
        rows = await session.execute(
            text("SELECT organization_id, kind, id, part FROM stranded_work(:idle)"),
            {"idle": idle},
        )
        found = list(rows)
        answers = list(
            await session.execute(
                text("SELECT organization_id, user_id, id FROM stranded_assistant_runs(:idle)"),
                {"idle": idle},
            )
        )
    for org_id, kind, item_id, part in found:
        try:
            await _requeue(org_id, kind, item_id, part)
        except Exception:
            log.exception("not_requeued", kind=kind, id=str(item_id))
    for org_id, user_id, run_id in answers:
        try:
            await enqueue_assistant(org_id, user_id, run_id)
        except Exception:
            log.exception("not_requeued", kind="assistant_run", id=str(run_id))
    if found or answers:
        kinds = Counter(row.kind for row in found)
        log.warning("stranded_work", **kinds, assistant_run=len(answers))
