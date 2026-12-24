from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from agentforge.api.deps import OrgContext, require
from agentforge.api.schemas import WorkspaceIn, WorkspaceMemberIn, WorkspaceOut, WorkspacePatch
from agentforge.core.errors import Conflict, NotFound
from agentforge.core.permissions import Permission
from agentforge.models import OrganizationMember, Workspace, WorkspaceMember
from agentforge.services.access import get_workspace, workspace_visible
from agentforge.services.audit import record_audit

router = APIRouter(prefix="/workspaces", tags=["workspaces"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]
ManageCtx = Annotated[OrgContext, Depends(require(Permission.WORKSPACES_MANAGE))]


def _audit(ctx: OrgContext, action: str, workspace_id: UUID, **details: object) -> None:
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action=action,
        resource_type="workspace",
        resource_id=workspace_id,
        **details,
    )


async def _commit_unique_name(ctx: OrgContext) -> None:
    try:
        await ctx.session.commit()
    except IntegrityError:
        raise Conflict("A workspace with this name already exists.", code="name_taken") from None


@router.get("")
async def list_workspaces(ctx: ReadCtx) -> list[WorkspaceOut]:
    rows = await ctx.session.scalars(
        select(Workspace)
        .where(Workspace.organization_id == ctx.org_id, workspace_visible(ctx))
        .order_by(Workspace.created_at)
    )
    return [WorkspaceOut.model_validate(row) for row in rows]


@router.post("", status_code=201)
async def create_workspace(body: WorkspaceIn, ctx: ManageCtx) -> WorkspaceOut:
    workspace = Workspace(
        id=uuid4(), organization_id=ctx.org_id, name=body.name, restricted=body.restricted
    )
    ctx.session.add(workspace)
    _audit(ctx, "workspace.created", workspace.id, name=body.name)
    await _commit_unique_name(ctx)
    await ctx.session.refresh(workspace)
    return WorkspaceOut.model_validate(workspace)


@router.patch("/{workspace_id}")
async def update_workspace(
    workspace_id: UUID, body: WorkspacePatch, ctx: ManageCtx
) -> WorkspaceOut:
    workspace = await get_workspace(ctx, workspace_id)
    changes = body.model_dump(exclude_none=True)
    for field, value in changes.items():
        setattr(workspace, field, value)
    _audit(ctx, "workspace.updated", workspace.id, **changes)
    await _commit_unique_name(ctx)
    return WorkspaceOut.model_validate(workspace)


@router.get("/{workspace_id}/members")
async def list_workspace_members(workspace_id: UUID, ctx: ReadCtx) -> list[UUID]:
    await get_workspace(ctx, workspace_id)
    rows = await ctx.session.scalars(
        select(WorkspaceMember.user_id).where(WorkspaceMember.workspace_id == workspace_id)
    )
    return list(rows)


@router.post("/{workspace_id}/members", status_code=204)
async def add_workspace_member(workspace_id: UUID, body: WorkspaceMemberIn, ctx: ManageCtx) -> None:
    await get_workspace(ctx, workspace_id)
    member = await ctx.session.scalar(
        select(OrganizationMember.id).where(
            OrganizationMember.organization_id == ctx.org_id,
            OrganizationMember.user_id == body.user_id,
        )
    )
    if member is None:
        raise NotFound("Member not found.")
    ctx.session.add(
        WorkspaceMember(organization_id=ctx.org_id, workspace_id=workspace_id, user_id=body.user_id)
    )
    _audit(ctx, "workspace.member_added", workspace_id, user_id=str(body.user_id))
    try:
        await ctx.session.commit()
    except IntegrityError:
        raise Conflict("This person is already in the workspace.", code="already_member") from None


@router.delete("/{workspace_id}/members/{user_id}", status_code=204)
async def remove_workspace_member(workspace_id: UUID, user_id: UUID, ctx: ManageCtx) -> None:
    await get_workspace(ctx, workspace_id)
    removed = await ctx.session.scalar(
        delete(WorkspaceMember)
        .where(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == user_id)
        .returning(WorkspaceMember.id)
    )
    if removed is None:
        raise NotFound("Member not found.")
    _audit(ctx, "workspace.member_removed", workspace_id, user_id=str(user_id))
    await ctx.session.commit()
