from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from agentforge.api.deps import OrgContext, PageDep, require
from agentforge.api.schemas import Page, ProjectIn, ProjectOut, ProjectPatch
from agentforge.core.errors import Conflict
from agentforge.core.permissions import Permission
from agentforge.models import Project
from agentforge.services.access import get_project, get_workspace, visible_projects
from agentforge.services.audit import record_audit

router = APIRouter(prefix="/projects", tags=["projects"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]
WriteCtx = Annotated[OrgContext, Depends(require(Permission.PROJECTS_WRITE))]


async def _commit_unique_name(ctx: OrgContext) -> None:
    try:
        await ctx.session.commit()
    except IntegrityError:
        raise Conflict(
            "A project with this name already exists in the workspace.", code="name_taken"
        ) from None


@router.get("")
async def list_projects(
    ctx: ReadCtx,
    page: PageDep,
    workspace_id: UUID | None = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
    archived: bool = False,
) -> Page[ProjectOut]:
    query = visible_projects(ctx).where(
        Project.archived_at.is_not(None) if archived else Project.archived_at.is_(None)
    )
    if workspace_id:
        query = query.where(Project.workspace_id == workspace_id)
    if q:
        query = query.where(Project.name.icontains(q, autoescape=True))
    total = await ctx.session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await ctx.session.scalars(
        query.order_by(Project.updated_at.desc(), Project.id).limit(page.limit).offset(page.offset)
    )
    return Page(
        items=[ProjectOut.model_validate(row) for row in rows],
        total=total or 0,
        limit=page.limit,
        offset=page.offset,
    )


@router.post("", status_code=201)
async def create_project(body: ProjectIn, ctx: WriteCtx) -> ProjectOut:
    await get_workspace(ctx, body.workspace_id)
    project = Project(
        id=uuid4(), organization_id=ctx.org_id, created_by=ctx.user.id, **body.model_dump()
    )
    ctx.session.add(project)
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action="project.created",
        resource_type="project",
        resource_id=project.id,
        name=body.name,
    )
    await _commit_unique_name(ctx)
    await ctx.session.refresh(project)
    return ProjectOut.model_validate(project)


@router.get("/{project_id}")
async def read_project(project_id: UUID, ctx: ReadCtx) -> ProjectOut:
    return ProjectOut.model_validate(await get_project(ctx, project_id))


@router.patch("/{project_id}")
async def update_project(project_id: UUID, body: ProjectPatch, ctx: WriteCtx) -> ProjectOut:
    project = await get_project(ctx, project_id)
    changes = body.model_dump(exclude_none=True)
    archived = changes.pop("archived", None)
    for field, value in changes.items():
        setattr(project, field, value)
    if archived is not None:
        project.archived_at = datetime.now(UTC) if archived else None
        changes["archived"] = archived
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action="project.updated",
        resource_type="project",
        resource_id=project.id,
        **changes,
    )
    await _commit_unique_name(ctx)
    await ctx.session.refresh(project)
    return ProjectOut.model_validate(project)
