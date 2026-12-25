from typing import Annotated
from uuid import UUID, uuid4

import structlog
from fastapi import APIRouter, Depends, Header
from sqlalchemy import Row, Select, func, select
from sqlalchemy.exc import IntegrityError
from sse_starlette import EventSourceResponse

from agentforge.api.deps import OrgContext, PageDep, require
from agentforge.api.routes.runs import LastEventId, stream_events
from agentforge.api.routes.workflows import (
    check_resources,
    get_workflow,
    invalid_workflow,
    latest_version,
)
from agentforge.api.schemas import InvocationOut, Page
from agentforge.api.workflow_schemas import (
    NodeExecutionOut,
    ResumeIn,
    WorkflowRunIn,
    WorkflowRunOut,
    WorkflowRunSummaryOut,
)
from agentforge.core.errors import AppError, Conflict, NotFound, Unprocessable
from agentforge.core.permissions import Permission
from agentforge.core.redis import enforce_rate_limit
from agentforge.execution import events
from agentforge.execution.queue import enqueue_workflow
from agentforge.models import (
    TERMINAL_STATUSES,
    AgentRun,
    ModelInvocation,
    NodeExecution,
    Project,
    RunStatus,
    Workflow,
    WorkflowRun,
    WorkflowVersion,
)
from agentforge.services.access import visible_projects
from agentforge.services.run_privacy import workflow_output_hidden
from agentforge.workflows import runs
from agentforge.workflows.definition import WorkflowDefinition
from agentforge.workflows.inputs import InvalidInput, read_input
from agentforge.workflows.nodes.base import RunContext

log = structlog.get_logger()
router = APIRouter(prefix="/workflow-runs", tags=["workflow runs"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]
RunCtx = Annotated[OrgContext, Depends(require(Permission.AGENTS_RUN))]


def _visible_runs(ctx: OrgContext) -> Select[WorkflowRun, str, int, bool]:
    projects = visible_projects(ctx).with_only_columns(Project.id)
    return (
        select(
            WorkflowRun,
            Workflow.name,
            WorkflowVersion.number,
            workflow_output_hidden(ctx.org_id, ctx.user.id),
        )
        .join(Workflow, Workflow.id == WorkflowRun.workflow_id)
        .join(WorkflowVersion, WorkflowVersion.id == WorkflowRun.workflow_version_id)
        .where(WorkflowRun.organization_id == ctx.org_id, WorkflowRun.project_id.in_(projects))
    )


def _summary(row: Row[WorkflowRun, str, int, bool]) -> WorkflowRunSummaryOut:
    run, name, number, hidden = row
    return WorkflowRunSummaryOut(
        id=run.id,
        trace_id=run.trace_id,
        project_id=run.project_id,
        workflow_id=run.workflow_id,
        workflow_name=name,
        workflow_version_id=run.workflow_version_id,
        version=number,
        status=run.status,
        stalled=runs.stalled(run),
        is_mock=run.is_mock,
        error_code=run.error_code,
        # It can quote what a tool answered.
        error_message=None if hidden else run.error_message,
        output_hidden=hidden,
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        cost_usd=run.cost_usd,
        active_ms=run.active_ms,
        created_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )


async def _find(ctx: OrgContext, run_id: UUID) -> Row[WorkflowRun, str, int, bool]:
    row = (
        await ctx.session.execute(
            _visible_runs(ctx)
            .where(WorkflowRun.id == run_id)
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        raise NotFound("Run not found.")
    return row


async def _detail(ctx: OrgContext, run_id: UUID) -> WorkflowRunOut:
    row = await _find(ctx, run_id)
    hidden = row[3]
    private = {"input": None, "output": None, "error_message": None} if hidden else {}
    executions = list(
        await ctx.session.scalars(
            select(NodeExecution)
            .where(NodeExecution.run_id == run_id)
            .order_by(NodeExecution.started_at, NodeExecution.attempt)
        )
    )
    ids = [execution.id for execution in executions]
    agent_runs = {
        node_execution_id: agent_run_id
        for node_execution_id, agent_run_id in await ctx.session.execute(
            select(AgentRun.node_execution_id, AgentRun.id).where(
                AgentRun.node_execution_id.in_(ids)
            )
        )
    }
    invocations: dict[UUID | None, list[InvocationOut]] = {}
    for call in await ctx.session.scalars(
        select(ModelInvocation)
        .where(ModelInvocation.node_execution_id.in_(ids))
        .order_by(ModelInvocation.started_at)
    ):
        invocations.setdefault(call.node_execution_id, []).append(
            InvocationOut.model_validate(call)
        )
    return WorkflowRunOut(
        **_summary(row).model_dump(),
        input=row[0].input,
        output=None if hidden else row[0].output,
        node_executions=[
            NodeExecutionOut.model_validate(execution).model_copy(
                update={
                    "agent_run_id": agent_runs.get(execution.id),
                    "model_invocations": invocations.get(execution.id, []),
                    **private,
                }
            )
            for execution in executions
        ],
    )


async def _enqueue(ctx: OrgContext, run: WorkflowRun, reason: str) -> None:
    try:
        await enqueue_workflow(ctx.org_id, run.id, reason)
    except Exception:
        log.exception("enqueue_failed", run_id=str(run.id))
        run.status = RunStatus.FAILED
        run.error_code = "queue_unavailable"
        run.error_message = "The run could not be queued."
        run.finished_at = func.now()
        await ctx.session.commit()
        error = AppError("The run could not be queued. Try again.", code="queue_unavailable")
        error.status_code = 503
        raise error from None


@router.post("", status_code=202)
async def start_workflow_run(
    body: WorkflowRunIn,
    ctx: RunCtx,
    idempotency_key: Annotated[str | None, Header(max_length=100)] = None,
) -> WorkflowRunOut:
    await enforce_rate_limit("workflow_runs", str(ctx.org_id), limit=60, window_seconds=60)
    workflow = await get_workflow(ctx, body.workflow_id)
    if workflow.archived_at is not None:
        raise Conflict("Restore this workflow before running it.", code="archived")
    if body.workflow_version_id is None:
        version = await latest_version(ctx, workflow.id)
    else:
        found = await ctx.session.scalar(
            select(WorkflowVersion).where(
                WorkflowVersion.id == body.workflow_version_id,
                WorkflowVersion.workflow_id == workflow.id,
            )
        )
        if found is None:
            raise NotFound("Version not found.")
        version = found
    definition = WorkflowDefinition.model_validate(version.definition)
    # An agent may have been archived, or a model removed, since the version was saved.
    if problems := await check_resources(ctx, workflow.project_id, definition):
        raise invalid_workflow(problems)
    try:
        run_input = read_input(definition, body.input)
    except InvalidInput as error:
        raise Unprocessable(str(error), code="invalid_input") from None

    run = WorkflowRun(
        id=uuid4(),
        organization_id=ctx.org_id,
        project_id=workflow.project_id,
        workflow_id=workflow.id,
        workflow_version_id=version.id,
        trace_id=uuid4().hex,
        status=RunStatus.QUEUED,
        input=run_input,
        idempotency_key=idempotency_key,
        created_by=ctx.user.id,
    )
    try:
        # A savepoint keeps the loaded user and workflow usable when the insert collides.
        async with ctx.session.begin_nested():
            ctx.session.add(run)
    except IntegrityError:
        # Only the idempotency key can collide, so this request was already accepted.
        existing = await ctx.session.scalar(
            select(WorkflowRun).where(
                WorkflowRun.organization_id == ctx.org_id,
                WorkflowRun.created_by == ctx.user.id,
                WorkflowRun.idempotency_key == idempotency_key,
            )
        )
        if existing is None:
            raise
        if existing.workflow_id != workflow.id or existing.input != run_input:
            raise Conflict(
                "This idempotency key was used for a different request.",
                code="idempotency_mismatch",
            ) from None
        return await _detail(ctx, existing.id)
    await ctx.session.commit()
    await _enqueue(ctx, run, "start")
    return await _detail(ctx, run.id)


@router.get("")
async def list_workflow_runs(
    ctx: ReadCtx,
    page: PageDep,
    workflow_id: UUID | None = None,
    project_id: UUID | None = None,
    status: RunStatus | None = None,
) -> Page[WorkflowRunSummaryOut]:
    query = _visible_runs(ctx)
    if workflow_id:
        query = query.where(WorkflowRun.workflow_id == workflow_id)
    if project_id:
        query = query.where(WorkflowRun.project_id == project_id)
    if status:
        query = query.where(WorkflowRun.status == status)
    total = await ctx.session.scalar(
        select(func.count()).select_from(query.with_only_columns(WorkflowRun.id).subquery())
    )
    rows = await ctx.session.execute(
        query.order_by(WorkflowRun.created_at.desc(), WorkflowRun.id)
        .limit(page.limit)
        .offset(page.offset)
    )
    return Page(
        items=[_summary(row) for row in rows],
        total=total or 0,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/{run_id}")
async def read_workflow_run(run_id: UUID, ctx: ReadCtx) -> WorkflowRunOut:
    return await _detail(ctx, run_id)


@router.get("/{run_id}/events")
async def stream_workflow_run(
    run_id: UUID, ctx: ReadCtx, last_event_id: LastEventId = "0"
) -> EventSourceResponse:
    await _find(ctx, run_id)
    return await stream_events(ctx, WorkflowRun, run_id, last_event_id)


@router.post("/{run_id}/cancel", status_code=202)
async def cancel_workflow_run(run_id: UUID, ctx: RunCtx) -> WorkflowRunOut:
    run = (await _find(ctx, run_id))[0]
    if run.status in TERMINAL_STATUSES:
        raise Conflict("This run has already finished.", code="already_finished")
    # Requested first, so a worker that is just pausing the run cannot miss it.
    await events.request_cancel(run_id)
    await runs.cancel_idle(ctx.session, run_id)
    return await _detail(ctx, run_id)


@router.post("/{run_id}/resume", status_code=202)
async def resume_workflow_run(run_id: UUID, body: ResumeIn, ctx: RunCtx) -> WorkflowRunOut:
    """Continue a failed or abandoned run from its last checkpoint."""
    await _find(ctx, run_id)
    run = await ctx.session.scalar(
        select(WorkflowRun)
        .where(WorkflowRun.id == run_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if run is None:
        raise NotFound("Run not found.")
    if run.status is not RunStatus.FAILED and not runs.stalled(run):
        raise Conflict("Only a failed run can be resumed.", code="not_resumable")
    version = await ctx.session.get_one(WorkflowVersion, run.workflow_version_id)
    definition = WorkflowDefinition.model_validate(version.definition)
    if problems := await check_resources(ctx, run.project_id, definition):
        raise invalid_workflow(problems)
    await runs.requeue(ctx.session, run)
    await ctx.session.flush()
    context = RunContext(ctx.org_id, run.project_id, run.id, run.created_by)
    if unsafe := await runs.unsafe_to_repeat(ctx.session, context, definition):
        if not body.repeat_interrupted:
            names = ", ".join(node.name for node in unsafe)
            raise Conflict(
                f"The run stopped while {names} was running, so its action may already have "
                "happened. Confirm that it may run again.",
                code="confirm_repeat",
            )
        await runs.accept_repeat(ctx.session, run_id, unsafe)
    await events.reset(run_id)
    await ctx.session.commit()
    await _enqueue(ctx, run, uuid4().hex)
    return await _detail(ctx, run_id)
