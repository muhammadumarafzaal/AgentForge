"""Resource lookups that apply workspace visibility. Routes should not query projects directly."""

from uuid import UUID

from sqlalchemy import ColumnElement, or_, select, true

from agentforge.api.deps import OrgContext
from agentforge.core.errors import NotFound
from agentforge.core.permissions import Permission
from agentforge.models import Project, Workspace, WorkspaceMember


def workspace_visible(ctx: OrgContext) -> ColumnElement[bool]:
    if ctx.can(Permission.WORKSPACES_MANAGE):
        return true()
    member_of = select(WorkspaceMember.workspace_id).where(WorkspaceMember.user_id == ctx.user.id)
    return or_(Workspace.restricted.is_(False), Workspace.id.in_(member_of))


async def get_workspace(ctx: OrgContext, workspace_id: UUID) -> Workspace:
    workspace = await ctx.session.scalar(
        select(Workspace).where(
            Workspace.id == workspace_id,
            Workspace.organization_id == ctx.org_id,
            workspace_visible(ctx),
        )
    )
    if workspace is None:
        raise NotFound("Workspace not found.")
    return workspace


def visible_projects(ctx: OrgContext):
    return (
        select(Project)
        .join(Workspace, Workspace.id == Project.workspace_id)
        .where(Project.organization_id == ctx.org_id, workspace_visible(ctx))
    )


async def get_project(ctx: OrgContext, project_id: UUID, *, active: bool = False) -> Project:
    query = visible_projects(ctx).where(Project.id == project_id)
    if active:
        query = query.where(Project.archived_at.is_(None))
    project = await ctx.session.scalar(query)
    if project is None:
        raise NotFound("Project not found.")
    return project
