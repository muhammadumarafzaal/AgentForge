from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import ColumnElement, Row, Select, func, select, true
from sqlalchemy.orm import aliased

from agentforge.api.deps import OrgContext, PageDep, require
from agentforge.api.schemas import Page
from agentforge.api.workflow_schemas import ApprovalOut, DecisionIn
from agentforge.core.errors import NotFound
from agentforge.core.permissions import Permission
from agentforge.models import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    NodeExecution,
    Project,
    User,
    WorkflowRun,
)
from agentforge.services.access import visible_projects
from agentforge.services.approvals import decide
from agentforge.services.run_privacy import (
    APPROVAL_TITLE_HIDDEN,
    output_hidden,
    workflow_output_hidden,
)

router = APIRouter(prefix="/approvals", tags=["approvals"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]
DecideCtx = Annotated[OrgContext, Depends(require(Permission.APPROVALS_DECIDE))]

_Requester, _Decider = aliased(User), aliased(User)
type _Row = Row[Approval, str | None, str | None, bool]


def _visible(ctx: OrgContext) -> Select[Approval, str | None, str | None, bool]:
    projects = visible_projects(ctx).with_only_columns(Project.id)
    return (
        select(Approval, _Requester.name, _Decider.name, _visible_action(ctx))
        .outerjoin(_Requester, _Requester.id == Approval.requested_by)
        .outerjoin(_Decider, _Decider.id == Approval.decided_by)
        .where(Approval.organization_id == ctx.org_id, Approval.project_id.in_(projects))
        .execution_options(populate_existing=True)
    )


def _visible_action(ctx: OrgContext) -> ColumnElement[bool]:
    """An action can repeat what a private run read. Whoever decides has to see it in full."""
    if ctx.can(Permission.APPROVALS_DECIDE):
        return true()
    agent_run = select(AgentRun.id).where(
        AgentRun.id == Approval.agent_run_id, output_hidden(ctx.org_id, ctx.user.id)
    )
    workflow_run = select(WorkflowRun.id).where(
        WorkflowRun.id == Approval.workflow_run_id, workflow_output_hidden(ctx.org_id, ctx.user.id)
    )
    return ~(agent_run.exists() | workflow_run.exists())


def _out(row: _Row) -> ApprovalOut:
    approval, requester, decider, visible = row
    status = approval.status
    if status is ApprovalStatus.PENDING and approval.expires_at <= datetime.now(UTC):
        status = ApprovalStatus.EXPIRED
    return ApprovalOut(
        id=approval.id,
        project_id=approval.project_id,
        kind=approval.kind,
        status=status,
        title=approval.title if visible else APPROVAL_TITLE_HIDDEN,
        action=approval.action if visible else None,
        agent_run_id=approval.agent_run_id,
        workflow_run_id=approval.workflow_run_id,
        requested_by=requester,
        decided_by=decider,
        comment=approval.comment,
        created_at=approval.created_at,
        decided_at=approval.decided_at,
        expires_at=approval.expires_at,
    )


async def _find(ctx: OrgContext, approval_id: UUID) -> _Row:
    row = (await ctx.session.execute(_visible(ctx).where(Approval.id == approval_id))).one_or_none()
    if row is None:
        raise NotFound("Approval not found.")
    return row


@router.get("")
async def list_approvals(
    ctx: ReadCtx,
    page: PageDep,
    status: ApprovalStatus | None = None,
    kind: ApprovalKind | None = None,
    project_id: UUID | None = None,
    agent_run_id: UUID | None = None,
    workflow_run_id: UUID | None = None,
) -> Page[ApprovalOut]:
    query = _visible(ctx)
    overdue = (Approval.status == ApprovalStatus.PENDING) & (Approval.expires_at <= func.now())
    if status is ApprovalStatus.EXPIRED:
        query = query.where((Approval.status == status) | overdue)
    elif status:
        query = query.where(Approval.status == status, ~overdue)
    if workflow_run_id:
        # Also what the agents of the workflow ask for.
        agent_runs = (
            select(AgentRun.id)
            .join(NodeExecution, NodeExecution.id == AgentRun.node_execution_id)
            .where(NodeExecution.run_id == workflow_run_id)
        )
        query = query.where(
            (Approval.workflow_run_id == workflow_run_id) | Approval.agent_run_id.in_(agent_runs)
        )
    for column, value in (
        (Approval.kind, kind),
        (Approval.project_id, project_id),
        (Approval.agent_run_id, agent_run_id),
    ):
        if value is not None:
            query = query.where(column == value)
    total = await ctx.session.scalar(
        select(func.count()).select_from(query.with_only_columns(Approval.id).subquery())
    )
    rows = await ctx.session.execute(
        query.order_by(Approval.created_at.desc(), Approval.id)
        .limit(page.limit)
        .offset(page.offset)
    )
    return Page(
        items=[_out(row) for row in rows], total=total or 0, limit=page.limit, offset=page.offset
    )


@router.get("/{approval_id}")
async def read_approval(approval_id: UUID, ctx: ReadCtx) -> ApprovalOut:
    return _out(await _find(ctx, approval_id))


@router.post("/{approval_id}/decision")
async def decide_approval(approval_id: UUID, body: DecisionIn, ctx: DecideCtx) -> ApprovalOut:
    """Approve or reject. The first decision is final."""
    approval = (await _find(ctx, approval_id))[0]
    await decide(
        ctx.session,
        approval,
        user_id=ctx.user.id,
        approved=body.approved,
        comment=body.comment,
    )
    return _out(await _find(ctx, approval_id))
