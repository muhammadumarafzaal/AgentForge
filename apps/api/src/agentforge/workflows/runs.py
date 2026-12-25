"""The state transitions of a workflow run. Each one is a single transaction.

While a worker executes a run it holds a lease. The lease's expiry time doubles as its token: every
write by the worker requires the exact value it set last, so a worker that lost the run to another
one cannot change it any more.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.execution import events, spans
from agentforge.gateway.types import ProviderKind
from agentforge.knowledge.embedding import embedding_usage
from agentforge.models import (
    TERMINAL_STATUSES,
    AgentRun,
    Approval,
    ApprovalStatus,
    CallStatus,
    Checkpoint,
    CheckpointBlob,
    CheckpointWrite,
    EmbeddingInvocation,
    ModelInvocation,
    NodeExecution,
    NodeStatus,
    RunStatus,
    WorkflowRun,
    WorkflowVersion,
)
from agentforge.services.approvals import cancel_idle_agent_run, cancel_pending
from agentforge.services.webhooks import add_run_event, send_soon
from agentforge.workflows.definition import BaseNode, WorkflowDefinition
from agentforge.workflows.nodes import HANDLERS
from agentforge.workflows.nodes.base import RunContext

LEASE = timedelta(seconds=60)


def new_lease() -> datetime:
    return datetime.now(UTC) + LEASE


def stalled(run: WorkflowRun) -> bool:
    """Whether the worker of a running run has disappeared."""
    return (
        run.status is RunStatus.RUNNING
        and run.lease_expires_at is not None
        and run.lease_expires_at < datetime.now(UTC)
    )


@dataclass(frozen=True)
class Claimed:
    context: RunContext
    definition: WorkflowDefinition
    input: dict[str, Any]
    active_ms: int
    lease: datetime
    continued: bool


async def claim(session: AsyncSession, run_id: UUID) -> Claimed | None:
    """Take a run that is ready or was abandoned. Only one worker can succeed."""
    run = await session.scalar(
        select(WorkflowRun).where(WorkflowRun.id == run_id).with_for_update()
    )
    if run is None:
        return None
    if stalled(run):
        await _recover(session, run_id)
    elif run.status not in (RunStatus.QUEUED, RunStatus.WAITING_APPROVAL):
        return None
    version = await session.get_one(WorkflowVersion, run.workflow_version_id)
    claimed = Claimed(
        RunContext(run.organization_id, run.project_id, run.id, run.created_by),
        WorkflowDefinition.model_validate(version.definition),
        run.input,
        run.active_ms,
        new_lease(),
        continued=run.started_at is not None,
    )
    await spans.bind_trace(session, run)
    run.status = RunStatus.RUNNING
    run.started_at = run.started_at or datetime.now(UTC)
    run.lease_expires_at = claimed.lease
    await session.commit()
    return claimed


async def _recover(session: AsyncSession, run_id: UUID) -> None:
    """Settle what a lost worker left open. What it was doing may or may not have happened."""
    open_attempts = list(
        await session.scalars(
            select(NodeExecution.id).where(
                NodeExecution.run_id == run_id, NodeExecution.status == NodeStatus.RUNNING
            )
        )
    )
    await session.execute(
        update(AgentRun)
        .where(
            AgentRun.node_execution_id.in_(open_attempts),
            AgentRun.status.in_([RunStatus.QUEUED, RunStatus.RUNNING]),
        )
        .values(
            status=RunStatus.FAILED,
            error_code="worker_lost",
            error_message="The worker stopped before the run finished.",
            finished_at=func.now(),
        )
    )
    # The worker stopped after it asked for an approval, and before it noted that it was waiting.
    asked = or_(
        select(Approval.id)
        .where(
            Approval.node_execution_id == NodeExecution.id,
            Approval.status == ApprovalStatus.PENDING,
        )
        .exists(),
        select(AgentRun.id)
        .where(
            AgentRun.node_execution_id == NodeExecution.id,
            AgentRun.status == RunStatus.WAITING_APPROVAL,
        )
        .exists(),
    )
    attempts = update(NodeExecution).where(NodeExecution.id.in_(open_attempts))
    await session.execute(attempts.where(asked).values(status=NodeStatus.WAITING))
    await session.execute(
        attempts.where(~asked).values(
            status=NodeStatus.INTERRUPTED,
            error_code="worker_lost",
            error_message="The worker stopped while this node was running.",
            finished_at=func.now(),
        )
    )


async def unsafe_to_repeat(
    session: AsyncSession, context: RunContext, definition: WorkflowDefinition
) -> list[BaseNode]:
    """Nodes that were cut off, and that could take effect a second time if they ran again."""
    latest = (
        select(NodeExecution.node_id, NodeExecution.status)
        .where(NodeExecution.run_id == context.run_id)
        .ext(distinct_on(NodeExecution.node_id))
        .order_by(NodeExecution.node_id, NodeExecution.visit.desc(), NodeExecution.attempt.desc())
    )
    cut_off = {
        node_id
        for node_id, status in await session.execute(latest)
        if status is NodeStatus.INTERRUPTED
    }
    return [
        node
        for node in definition.nodes
        if node.id in cut_off and not await HANDLERS[node.type].repeatable(context, node)
    ]


async def accept_repeat(session: AsyncSession, run_id: UUID, nodes: list[BaseNode]) -> None:
    """Note that a person agreed to run nodes again whose first outcome is unknown."""
    await session.execute(
        update(NodeExecution)
        .where(
            NodeExecution.run_id == run_id,
            NodeExecution.node_id.in_([node.id for node in nodes]),
            NodeExecution.status == NodeStatus.INTERRUPTED,
        )
        .values(status=NodeStatus.FAILED)
    )


async def renew(session: AsyncSession, run_id: UUID, lease: datetime) -> datetime | None:
    """Extend the lease. Returns None when it was lost."""
    renewed = await session.scalar(
        update(WorkflowRun)
        .where(WorkflowRun.id == run_id, WorkflowRun.lease_expires_at == lease)
        .values(lease_expires_at=new_lease())
        .returning(WorkflowRun.lease_expires_at)
    )
    await session.commit()
    return renewed


async def release(session: AsyncSession, run_id: UUID, lease: datetime, active_ms: int) -> None:
    """Let another worker take over at once, because this one is shutting down."""
    await session.execute(
        update(WorkflowRun)
        .where(WorkflowRun.id == run_id, WorkflowRun.lease_expires_at == lease)
        .values(lease_expires_at=datetime.now(UTC), active_ms=active_ms)
    )
    await session.commit()


async def _totals(session: AsyncSession, run_id: UUID) -> dict[str, Any]:
    """Usage of all calls to models the run caused, directly or through its agents."""
    call = ModelInvocation
    unpriced = call.cost_usd.is_(None) & (
        (call.status == CallStatus.SUCCEEDED) | (call.input_tokens + call.output_tokens > 0)
    )
    nodes = select(NodeExecution.id).where(NodeExecution.run_id == run_id)
    agent_runs = select(AgentRun.id).where(AgentRun.node_execution_id.in_(nodes))
    row = (
        await session.execute(
            select(
                func.coalesce(func.sum(call.input_tokens), 0),
                func.coalesce(func.sum(call.output_tokens), 0),
                func.coalesce(func.sum(call.cost_usd), 0),
                func.coalesce(func.bool_or(unpriced), False),
                func.coalesce(func.bool_or(call.provider_kind == ProviderKind.MOCK), False),
            ).where(or_(call.node_execution_id.in_(nodes), call.run_id.in_(agent_runs)))
        )
    ).one()
    search_cost, mock_search = await embedding_usage(
        session,
        or_(
            EmbeddingInvocation.node_execution_id.in_(nodes),
            EmbeddingInvocation.run_id.in_(agent_runs),
        ),
    )
    return {
        "input_tokens": row[0],
        "output_tokens": row[1],
        "cost_usd": None if row[3] or search_cost is None else row[2] + search_cost,
        "is_mock": row[4] or mock_search,
    }


def _open_agent_runs(run_id: UUID) -> Any:
    return (
        select(AgentRun.id)
        .join(NodeExecution, NodeExecution.id == AgentRun.node_execution_id)
        .where(NodeExecution.run_id == run_id, AgentRun.status.not_in(TERMINAL_STATUSES))
    )


async def pause(
    session: AsyncSession, run_id: UUID, lease: datetime, active_ms: int
) -> bool | None:
    """Set the run aside until a person decided.

    Returns False when somebody already has, and None when the worker lost the run.
    """
    run = await session.scalar(
        select(WorkflowRun)
        .where(WorkflowRun.id == run_id, WorkflowRun.lease_expires_at == lease)
        .with_for_update()
    )
    if run is None:
        return None
    # A decision can be made as soon as it is requested, while other nodes still run. Its job finds
    # this run busy, so this check picks the decision up. The row lock orders the two.
    settled = await session.scalar(
        select(NodeExecution.id)
        .where(
            NodeExecution.run_id == run_id,
            NodeExecution.status == NodeStatus.WAITING,
            ~select(Approval.id)
            .where(
                Approval.node_execution_id == NodeExecution.id,
                Approval.status == ApprovalStatus.PENDING,
            )
            .exists(),
            ~select(AgentRun.id)
            .where(
                AgentRun.node_execution_id == NodeExecution.id,
                AgentRun.status.not_in(TERMINAL_STATUSES),
            )
            .exists(),
        )
        .limit(1)
    )
    if settled:
        await session.rollback()
        return False
    run.status = RunStatus.WAITING_APPROVAL
    run.lease_expires_at = None
    run.active_ms = active_ms
    for name, value in (await _totals(session, run_id)).items():
        setattr(run, name, value)
    await session.commit()
    return True


async def _close(session: AsyncSession, run_id: UUID) -> list[UUID]:
    """End what a finished run left open. Returns the agent runs that a worker still executes."""
    await cancel_pending(session, workflow_run_id=run_id)
    busy = [
        agent_run_id
        for agent_run_id in list(await session.scalars(_open_agent_runs(run_id)))
        if not await cancel_idle_agent_run(session, agent_run_id)
    ]
    await session.execute(
        update(NodeExecution)
        .where(
            NodeExecution.run_id == run_id,
            NodeExecution.status.in_([NodeStatus.RUNNING, NodeStatus.WAITING]),
        )
        .values(status=NodeStatus.INTERRUPTED, finished_at=func.now())
    )
    return busy


async def _forget(session: AsyncSession, run_id: UUID) -> None:
    """Delete the unredacted working data of a run that will not continue."""
    for table in (CheckpointWrite, CheckpointBlob, Checkpoint):
        await session.execute(delete(table).where(table.run_id == run_id))
    await session.execute(
        update(NodeExecution).where(NodeExecution.run_id == run_id).values(sealed_result=None)
    )


async def finish(
    session: AsyncSession,
    run_id: UUID,
    lease: datetime,
    status: RunStatus,
    *,
    active_ms: int,
    output: Any = None,
    error: tuple[str, str] | None = None,
) -> bool:
    """Record the outcome. Returns False when the worker no longer holds the run."""
    code, message = error or (None, None)
    run = await session.scalar(
        update(WorkflowRun)
        .where(WorkflowRun.id == run_id, WorkflowRun.lease_expires_at == lease)
        .values(
            status=status,
            output=output,
            error_code=code,
            error_message=message[:1000] if message else None,
            active_ms=active_ms,
            lease_expires_at=None,
            finished_at=func.now(),
            **await _totals(session, run_id),
        )
        .returning(WorkflowRun)
    )
    if run is None:
        await session.rollback()
        return False
    busy = await _close(session, run_id)
    if status is not RunStatus.FAILED:
        await _forget(session, run_id)
    deliveries = await add_run_event(session, run)
    await session.commit()
    await send_soon(run.organization_id, deliveries)
    for agent_run_id in busy:
        await events.request_cancel(agent_run_id)
    return True


async def cancel_idle(session: AsyncSession, run_id: UUID) -> bool:
    """Cancel a run that no worker is executing. Returns False when one is."""
    cancelled = await session.scalar(
        update(WorkflowRun)
        .where(
            WorkflowRun.id == run_id,
            or_(
                WorkflowRun.status.in_([RunStatus.QUEUED, RunStatus.WAITING_APPROVAL]),
                (WorkflowRun.status == RunStatus.RUNNING)
                & (WorkflowRun.lease_expires_at < func.now()),
            ),
        )
        .values(status=RunStatus.CANCELLED, lease_expires_at=None, finished_at=func.now())
        .returning(WorkflowRun.id)
    )
    if cancelled is None:
        # Nothing changed. A rollback would expire the signed-in user, which the caller still needs.
        await session.commit()
        return False
    busy = await _close(session, run_id)
    await _forget(session, run_id)
    await session.commit()
    for agent_run_id in busy:
        await events.request_cancel(agent_run_id)
    await events.publish(run_id, "run.cancelled")
    return True


async def requeue(session: AsyncSession, run: WorkflowRun) -> None:
    """Make a failed or abandoned run ready to continue, with a new time budget."""
    if run.status is RunStatus.RUNNING:
        await _recover(session, run.id)
    run.status = RunStatus.QUEUED
    run.error_code = run.error_message = run.finished_at = run.lease_expires_at = None
    run.active_ms = 0
