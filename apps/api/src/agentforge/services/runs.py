from uuid import UUID

import structlog
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.core.errors import AppError, Conflict
from agentforge.execution.queue import enqueue_run
from agentforge.models import AgentRun, RunStatus
from agentforge.services.usage import admit_run, lock_usage

log = structlog.get_logger()


async def _accepted_before(session: AsyncSession, run: AgentRun) -> AgentRun | None:
    if run.idempotency_key is None:
        return None
    caller = (
        AgentRun.created_by == run.created_by
        if run.api_key_id is None
        else AgentRun.api_key_id == run.api_key_id
    )
    earlier = await session.scalar(
        select(AgentRun).where(
            AgentRun.organization_id == run.organization_id,
            AgentRun.idempotency_key == run.idempotency_key,
            caller,
        )
    )
    if earlier is None:
        return None
    if any(
        getattr(earlier, name) != getattr(run, name)
        for name in ("agent_id", "deployment_id", "thread_id", "input")
    ):
        raise Conflict(
            "This idempotency key was used for a different request.", code="idempotency_mismatch"
        )
    return earlier


async def submit_run(session: AsyncSession, run: AgentRun, *, queue: bool = True) -> UUID:
    """Store and queue a new run. Every agent run that a person, an API key or a job asks for goes
    through here, because this is where quotas are enforced.

    Returns the id of the earlier run when the request repeats its idempotency key. With
    `queue=False` the caller executes the run itself, and commits it together with its own changes.
    """
    await lock_usage(session, run.organization_id)
    if earlier := await _accepted_before(session, run):
        # A repeated request starts nothing, so a used-up quota does not refuse it.
        await session.commit()
        return earlier.id
    await admit_run(session, run.organization_id)
    try:
        # A savepoint keeps the loaded user usable when the insert collides.
        async with session.begin_nested():
            session.add(run)
    except IntegrityError:
        if run.thread_id is None:
            raise
        # Nothing was committed, so the refused run is not counted.
        raise Conflict(
            "This conversation is still waiting for an answer.", code="thread_busy"
        ) from None
    if not queue:
        return run.id
    await session.commit()
    try:
        await enqueue_run(run.organization_id, run.id)
    except Exception:
        log.exception("enqueue_failed", run_id=str(run.id))
        run.status = RunStatus.FAILED
        run.error_code = "queue_unavailable"
        run.error_message = "The run could not be queued."
        await session.commit()
        error = AppError("The run could not be queued. Try again.", code="queue_unavailable")
        error.status_code = 503
        raise error from None
    return run.id
