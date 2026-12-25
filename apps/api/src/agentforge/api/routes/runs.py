import json
from collections.abc import AsyncIterator
from typing import Annotated, Any
from uuid import UUID, uuid4

import structlog
from fastapi import APIRouter, Depends, Header
from sqlalchemy import Row, Select, func, select
from sqlalchemy.exc import IntegrityError
from sse_starlette import EventSourceResponse, ServerSentEvent

from agentforge.api.deps import OrgContext, PageDep, require
from agentforge.api.routes.agents import get_agent, latest_version
from agentforge.api.schemas import (
    InvocationOut,
    Page,
    RunIn,
    RunOut,
    RunSummaryOut,
    ToolExecutionOut,
)
from agentforge.core.db import session_scope
from agentforge.core.errors import AppError, Conflict, NotFound
from agentforge.core.permissions import Permission
from agentforge.core.redis import enforce_rate_limit
from agentforge.execution import events
from agentforge.execution.queue import enqueue_run
from agentforge.models import (
    TERMINAL_STATUSES,
    Agent,
    AgentRun,
    AgentVersion,
    ModelInvocation,
    NodeExecution,
    Project,
    RunStatus,
    ToolExecution,
    WorkflowRun,
)
from agentforge.services.access import visible_projects
from agentforge.services.approvals import (
    cancel_idle_agent_run,
    latest_approval,
    notify_workflow,
)

log = structlog.get_logger()
router = APIRouter(prefix="/agent-runs", tags=["agent runs"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]
RunCtx = Annotated[OrgContext, Depends(require(Permission.AGENTS_RUN))]

LastEventId = Annotated[str, Header(pattern=r"^\d{1,20}(-\d{1,20})?$")]

_PREVIEW = 200


def visible_runs(ctx: OrgContext) -> Select[AgentRun, str, int]:
    projects = visible_projects(ctx).with_only_columns(Project.id)
    return (
        select(AgentRun, Agent.name, AgentVersion.number)
        .join(Agent, Agent.id == AgentRun.agent_id)
        .join(AgentVersion, AgentVersion.id == AgentRun.agent_version_id)
        .where(AgentRun.organization_id == ctx.org_id, AgentRun.project_id.in_(projects))
    )


def summary(row: Row[AgentRun, str, int]) -> RunSummaryOut:
    run, agent_name, number = row
    return RunSummaryOut(
        id=run.id,
        trace_id=run.trace_id,
        project_id=run.project_id,
        agent_id=run.agent_id,
        agent_name=agent_name,
        agent_version_id=run.agent_version_id,
        version=number,
        status=run.status,
        is_mock=run.is_mock,
        input_preview=run.input[:_PREVIEW],
        error_code=run.error_code,
        error_message=run.error_message,
        iterations=run.iterations,
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        cost_usd=run.cost_usd,
        created_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )


async def _detail(ctx: OrgContext, run_id: UUID) -> RunOut:
    row = (await ctx.session.execute(visible_runs(ctx).where(AgentRun.id == run_id))).one_or_none()
    if row is None:
        raise NotFound("Run not found.")
    invocations = await ctx.session.scalars(
        select(ModelInvocation)
        .where(ModelInvocation.run_id == run_id)
        .order_by(ModelInvocation.started_at)
    )
    tools = await ctx.session.scalars(
        select(ToolExecution)
        .where(ToolExecution.run_id == run_id)
        .order_by(ToolExecution.started_at)
    )
    approval = await latest_approval(ctx.session, run_id)
    waiting = row[0].status is RunStatus.WAITING_APPROVAL
    workflow_run_id = await ctx.session.scalar(
        select(NodeExecution.run_id).where(NodeExecution.id == row[0].node_execution_id)
    )
    return RunOut(
        **summary(row).model_dump(),
        input=row[0].input,
        output=row[0].output,
        pending_approval_id=approval.id if approval and waiting else None,
        workflow_run_id=workflow_run_id,
        model_invocations=[InvocationOut.model_validate(i) for i in invocations],
        tool_executions=[ToolExecutionOut.model_validate(t) for t in tools],
    )


@router.post("", status_code=202)
async def start_run(
    body: RunIn,
    ctx: RunCtx,
    idempotency_key: Annotated[str | None, Header(max_length=100)] = None,
) -> RunOut:
    await enforce_rate_limit("runs", str(ctx.org_id), limit=120, window_seconds=60)
    agent = await get_agent(ctx, body.agent_id)
    if agent.archived_at is not None:
        raise Conflict("Restore this agent before running it.", code="archived")
    if body.agent_version_id is None:
        version_id = (await latest_version(ctx, agent.id)).id
    else:
        found = await ctx.session.scalar(
            select(AgentVersion.id).where(
                AgentVersion.id == body.agent_version_id, AgentVersion.agent_id == agent.id
            )
        )
        if found is None:
            raise NotFound("Version not found.")
        version_id = found

    run = AgentRun(
        id=uuid4(),
        organization_id=ctx.org_id,
        project_id=agent.project_id,
        agent_id=agent.id,
        agent_version_id=version_id,
        trace_id=uuid4().hex,
        status=RunStatus.QUEUED,
        input=body.input,
        idempotency_key=idempotency_key,
        created_by=ctx.user.id,
    )
    try:
        # A savepoint keeps the loaded user and agent usable when the insert collides.
        async with ctx.session.begin_nested():
            ctx.session.add(run)
    except IntegrityError:
        # Only the idempotency key can collide, so this request was already accepted.
        existing = await ctx.session.scalar(
            select(AgentRun).where(
                AgentRun.organization_id == ctx.org_id,
                AgentRun.created_by == ctx.user.id,
                AgentRun.idempotency_key == idempotency_key,
            )
        )
        if existing is None:
            raise
        if existing.agent_id != agent.id or existing.input != body.input:
            raise Conflict(
                "This idempotency key was used for a different request.",
                code="idempotency_mismatch",
            ) from None
        return await _detail(ctx, existing.id)
    await ctx.session.commit()

    try:
        await enqueue_run(ctx.org_id, run.id)
    except Exception:
        log.exception("enqueue_failed", run_id=str(run.id))
        run.status = RunStatus.FAILED
        run.error_code = "queue_unavailable"
        run.error_message = "The run could not be queued."
        await ctx.session.commit()
        error = AppError("The run could not be queued. Try again.", code="queue_unavailable")
        error.status_code = 503
        raise error from None
    return await _detail(ctx, run.id)


@router.get("")
async def list_runs(
    ctx: ReadCtx,
    page: PageDep,
    agent_id: UUID | None = None,
    project_id: UUID | None = None,
    status: RunStatus | None = None,
) -> Page[RunSummaryOut]:
    query = visible_runs(ctx)
    if agent_id:
        query = query.where(AgentRun.agent_id == agent_id)
    if project_id:
        query = query.where(AgentRun.project_id == project_id)
    if status:
        query = query.where(AgentRun.status == status)
    total = await ctx.session.scalar(
        select(func.count()).select_from(query.with_only_columns(AgentRun.id).subquery())
    )
    rows = await ctx.session.execute(
        query.order_by(AgentRun.created_at.desc(), AgentRun.id)
        .limit(page.limit)
        .offset(page.offset)
    )
    return Page(
        items=[summary(row) for row in rows],
        total=total or 0,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/{run_id}")
async def read_run(run_id: UUID, ctx: ReadCtx) -> RunOut:
    return await _detail(ctx, run_id)


@router.post("/{run_id}/cancel", status_code=202)
async def cancel_run(run_id: UUID, ctx: RunCtx) -> RunOut:
    run = await _detail(ctx, run_id)
    if run.status in TERMINAL_STATUSES:
        raise Conflict("This run has already finished.", code="already_finished")
    # Requested first, so a worker that is just pausing the run cannot miss it.
    await events.request_cancel(run_id)
    cancelled = await cancel_idle_agent_run(ctx.session, run_id)
    await ctx.session.commit()
    if cancelled:
        await events.publish(run_id, "run.cancelled")
        await notify_workflow(ctx.org_id, run_id)
    return await _detail(ctx, run_id)


async def _final_event(
    model: type[AgentRun] | type[WorkflowRun], org_id: UUID, run_id: UUID
) -> ServerSentEvent | None:
    """Build the closing event from the database, for streams that have already expired."""
    async with session_scope(org_id=org_id) as session:
        run: AgentRun | WorkflowRun | None = await session.get(model, run_id)
    if run is None or run.status not in TERMINAL_STATUSES:
        return None
    data = {
        "output": run.output,
        "error_code": run.error_code,
        "error_message": run.error_message,
    }
    return ServerSentEvent(json.dumps(data), event=f"run.{run.status}")


async def _event_stream(
    model: type[AgentRun] | type[WorkflowRun], org_id: UUID, run_id: UUID, after: str
) -> AsyncIterator[Any]:
    finished = await _final_event(model, org_id, run_id)
    if finished is not None and not await events.read(run_id, after, block_ms=1):
        yield finished
        return
    async for event in events.follow(run_id, after):
        if event is not None:
            yield ServerSentEvent(json.dumps(event.data), event=event.type, id=event.id)
        elif final := await _final_event(model, org_id, run_id):
            yield final
            return


@router.get("/{run_id}/events")
async def stream_run(
    run_id: UUID,
    ctx: ReadCtx,
    last_event_id: LastEventId = "0",
) -> EventSourceResponse:
    await _detail(ctx, run_id)
    return await stream_events(ctx, AgentRun, run_id, last_event_id)


async def stream_events(
    ctx: OrgContext,
    model: type[AgentRun] | type[WorkflowRun],
    run_id: UUID,
    last_event_id: str,
) -> EventSourceResponse:
    # A stream can stay open for minutes, so give the connection back before it starts.
    await ctx.session.close()
    return EventSourceResponse(
        _event_stream(model, ctx.org_id, run_id, last_event_id),
        headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"},
        ping=15,
    )
