"""Requests for a person to allow one exact action.

A decision is a single conditional UPDATE, so it is final and only one can succeed. Only the API
calls `decide`, for a signed-in user with the approvals:decide permission. Execution code can
request, expire and cancel approvals, but has no way to approve one.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.core.db import session_scope
from agentforge.core.errors import Conflict, NotFound
from agentforge.core.logging import redact
from agentforge.execution import events
from agentforge.execution.actions import Action
from agentforge.execution.queue import enqueue_agent_resume, enqueue_expiry, enqueue_workflow
from agentforge.models import (
    TERMINAL_STATUSES,
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    NodeExecution,
    RunStatus,
)
from agentforge.services.audit import record_audit
from agentforge.services.webhooks import add_approval_event, send_event

log = structlog.get_logger()

DEFAULT_EXPIRY = timedelta(hours=72)


async def add_approval(
    session: AsyncSession,
    *,
    org_id: UUID,
    project_id: UUID,
    requested_by: UUID | None,
    kind: ApprovalKind,
    action: Action,
    agent_run_id: UUID | None = None,
    workflow_run_id: UUID | None = None,
    node_execution_id: UUID | None = None,
    expires_in: timedelta = DEFAULT_EXPIRY,
) -> Approval:
    """Add a pending approval to the current transaction. Call announce() after the commit."""
    approval = Approval(
        id=uuid4(),
        organization_id=org_id,
        project_id=project_id,
        kind=kind,
        agent_run_id=agent_run_id,
        workflow_run_id=workflow_run_id,
        node_execution_id=node_execution_id,
        title=redact(action.title)[:300],
        action=redact(action.details),
        digest=action.digest,
        status=ApprovalStatus.PENDING,
        requested_by=requested_by,
        expires_at=datetime.now(UTC) + expires_in,
    )
    session.add(approval)
    await session.flush()
    await add_approval_event(session, approval)
    return approval


async def announce(run_id: UUID, approval: Approval, **details: object) -> None:
    """Tell clients about a committed approval, and make sure it ends by itself."""
    await events.publish(
        run_id,
        events.APPROVAL_REQUESTED,
        approval_id=approval.id,
        title=approval.title,
        expires_at=approval.expires_at,
        **details,
    )
    await enqueue_expiry(approval.organization_id, approval.id, approval.expires_at)
    await send_event(approval.organization_id, approval.id)


async def latest_approval(session: AsyncSession, agent_run_id: UUID) -> Approval | None:
    return await session.scalar(
        select(Approval)
        .where(Approval.agent_run_id == agent_run_id)
        .order_by(Approval.created_at.desc())
        .limit(1)
    )


async def _settle(
    session: AsyncSession, approval_id: UUID, status: ApprovalStatus, **values: object
) -> Approval | None:
    """Move an approval out of pending. Returns None when it was not pending any more."""
    expired = Approval.expires_at <= func.now()
    return await session.scalar(
        update(Approval)
        .where(
            Approval.id == approval_id,
            Approval.status == ApprovalStatus.PENDING,
            expired if status is ApprovalStatus.EXPIRED else ~expired,
        )
        .values(status=status, decided_at=func.now(), **values)
        .returning(Approval)
    )


async def decide(
    session: AsyncSession, approval: Approval, *, user_id: UUID, approved: bool, comment: str
) -> Approval:
    status = ApprovalStatus.APPROVED if approved else ApprovalStatus.REJECTED
    decided = await _settle(session, approval.id, status, decided_by=user_id, comment=comment)
    if decided is None:
        if await expire(approval.organization_id, approval.id):
            raise Conflict("This request has expired.", code="approval_expired")
        raise Conflict("This request was already settled.", code="already_decided")
    record_audit(
        session,
        org_id=approval.organization_id,
        actor_id=user_id,
        action=f"approval.{status}",
        resource_type="approval",
        resource_id=approval.id,
        title=approval.title,
    )
    await session.commit()
    await _continue(decided)
    return decided


async def expire(org_id: UUID, approval_id: UUID) -> bool:
    """End an approval whose time is up, and let its run go on without it.

    Runs at the expiry time of every approval. It also continues a run whose decision was saved
    while the queue was unavailable.
    """
    async with session_scope(org_id=org_id) as session:
        expired = await _settle(session, approval_id, ApprovalStatus.EXPIRED)
        approval = expired or await session.get(Approval, approval_id)
        await session.commit()
    if approval is None:
        raise NotFound("Approval not found.")
    if approval.status not in (ApprovalStatus.PENDING, ApprovalStatus.CANCELLED):
        await _continue(approval)
    return expired is not None


async def _continue(approval: Approval) -> None:
    """Queue the waiting run. Harmless when it is not waiting any more."""
    org_id = approval.organization_id
    try:
        if approval.agent_run_id:
            await enqueue_agent_resume(org_id, approval.agent_run_id, approval.id)
        elif approval.workflow_run_id:
            await enqueue_workflow(org_id, approval.workflow_run_id, str(approval.id))
    except Exception:
        # The decision stands. The expiry job continues the run later.
        log.exception("resume_not_queued", approval_id=str(approval.id))


async def cancel_pending(
    session: AsyncSession, *, agent_run_id: UUID | None = None, workflow_run_id: UUID | None = None
) -> None:
    of_run = (
        Approval.agent_run_id == agent_run_id
        if agent_run_id
        else Approval.workflow_run_id == workflow_run_id
    )
    await session.execute(
        update(Approval)
        .where(of_run, Approval.status == ApprovalStatus.PENDING)
        .values(status=ApprovalStatus.CANCELLED, decided_at=func.now())
    )


async def cancel_idle_agent_run(session: AsyncSession, run_id: UUID) -> bool:
    """Cancel an agent run that no worker is executing. Returns False when one is."""
    cancelled = await session.scalar(
        update(AgentRun)
        .where(
            AgentRun.id == run_id,
            AgentRun.status.in_([RunStatus.QUEUED, RunStatus.WAITING_APPROVAL]),
        )
        .values(status=RunStatus.CANCELLED, finished_at=func.now(), paused_state=None)
        .returning(AgentRun.id)
    )
    if cancelled is None:
        return False
    await cancel_pending(session, agent_run_id=run_id)
    return True


async def notify_workflow(org_id: UUID, agent_run_id: UUID) -> None:
    """Continue the workflow that waits for an agent run, once that run has ended."""
    async with session_scope(org_id=org_id) as session:
        workflow_run_id = await session.scalar(
            select(NodeExecution.run_id)
            .join(AgentRun, AgentRun.node_execution_id == NodeExecution.id)
            .where(AgentRun.id == agent_run_id, AgentRun.status.in_(TERMINAL_STATUSES))
        )
    if workflow_run_id:
        await enqueue_workflow(org_id, workflow_run_id, str(agent_run_id))
