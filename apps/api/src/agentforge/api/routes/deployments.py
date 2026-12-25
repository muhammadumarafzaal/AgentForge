from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from sqlalchemy import Select, func, select
from sqlalchemy.exc import IntegrityError

from agentforge.api.deployment_schemas import (
    DeploymentIn,
    DeploymentOut,
    DeploymentPatch,
    RevisionIn,
    RevisionOut,
    RollbackIn,
)
from agentforge.api.deps import OrgContext, PageDep, require
from agentforge.api.routes import workflows
from agentforge.api.routes.agents import get_agent, latest_version
from agentforge.api.schemas import Page
from agentforge.core.errors import Conflict, NotFound
from agentforge.core.permissions import Permission
from agentforge.models import (
    Agent,
    AgentVersion,
    Deployment,
    DeploymentRevision,
    DeploymentStatus,
    Project,
    User,
    Workflow,
    WorkflowVersion,
)
from agentforge.services.access import visible_projects
from agentforge.services.audit import record_audit
from agentforge.services.deployments import live_revision, live_revisions
from agentforge.services.workflows import runnable_definition

Version = AgentVersion | WorkflowVersion

router = APIRouter(prefix="/deployments", tags=["deployments"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]
WriteCtx = Annotated[OrgContext, Depends(require(Permission.DEPLOYMENTS_WRITE))]


def visible_deployments(ctx: OrgContext) -> Select[Deployment]:
    projects = visible_projects(ctx).with_only_columns(Project.id)
    return select(Deployment).where(
        Deployment.organization_id == ctx.org_id, Deployment.project_id.in_(projects)
    )


async def get_deployment(ctx: OrgContext, deployment_id: UUID, *, lock: bool = False) -> Deployment:
    query = visible_deployments(ctx).where(Deployment.id == deployment_id)
    deployment = await ctx.session.scalar(query.with_for_update() if lock else query)
    if deployment is None:
        raise NotFound("Deployment not found.")
    return deployment


def _revisions() -> Select[DeploymentRevision, int, str | None]:
    return (
        select(
            DeploymentRevision,
            func.coalesce(AgentVersion.number, WorkflowVersion.number),
            User.name,
        )
        .outerjoin(AgentVersion, AgentVersion.id == DeploymentRevision.agent_version_id)
        .outerjoin(WorkflowVersion, WorkflowVersion.id == DeploymentRevision.workflow_version_id)
        .outerjoin(User, User.id == DeploymentRevision.created_by)
    )


def _revision_out(revision: DeploymentRevision, version: int, author: str | None) -> RevisionOut:
    return RevisionOut(
        id=revision.id,
        number=revision.number,
        version_id=revision.version_id,
        version=version,
        rollback_of=revision.rollback_of,
        note=revision.note,
        created_by_name=author,
        created_at=revision.created_at,
    )


async def _out(ctx: OrgContext, deployments: list[Deployment]) -> list[DeploymentOut]:
    rows = await ctx.session.execute(
        _revisions().where(
            DeploymentRevision.id.in_(
                live_revisions().where(Deployment.id.in_([d.id for d in deployments]))
            )
        )
    )
    live = {row[0].deployment_id: _revision_out(*row) for row in rows}
    targets = [d.target_id for d in deployments]
    names = {
        target_id: name
        for target_id, name in await ctx.session.execute(
            select(Agent.id, Agent.name)
            .where(Agent.id.in_(targets))
            .union_all(select(Workflow.id, Workflow.name).where(Workflow.id.in_(targets)))
        )
    }
    return [
        DeploymentOut(
            id=d.id,
            project_id=d.project_id,
            agent_id=d.agent_id,
            workflow_id=d.workflow_id,
            target_name=names[d.target_id],
            name=d.name,
            slug=d.slug,
            status=d.status,
            requests_per_minute=d.requests_per_minute,
            live=live[d.id],
            created_at=d.created_at,
        )
        for d in deployments
    ]


def _audit(ctx: OrgContext, action: str, deployment_id: UUID, **details: object) -> None:
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action=action,
        resource_type="deployment",
        resource_id=deployment_id,
        **details,
    )


async def _deployable(
    ctx: OrgContext, agent_id: UUID | None, workflow_id: UUID | None
) -> Agent | Workflow:
    # The lock keeps the agent or workflow from being archived at the same moment.
    target: Agent | Workflow
    if workflow_id is not None:
        target = await workflows.get_workflow(ctx, workflow_id, lock=True)
    elif agent_id is not None:
        target = await get_agent(ctx, agent_id, lock=True)
    else:
        raise RuntimeError("A deployment has an agent or a workflow")
    if target.archived_at is not None:
        kind = "workflow" if workflow_id else "agent"
        raise Conflict(f"Restore this {kind} before deploying it.", code="archived")
    return target


async def _version(ctx: OrgContext, deployment: Deployment, version_id: UUID | None) -> Version:
    """Find a version of what is deployed. Versions of anything else do not exist here."""
    found: Version | None
    if deployment.workflow_id is not None:
        if version_id is None:
            return await workflows.latest_version(ctx, deployment.workflow_id)
        found = await ctx.session.scalar(
            select(WorkflowVersion).where(
                WorkflowVersion.id == version_id,
                WorkflowVersion.workflow_id == deployment.workflow_id,
            )
        )
    else:
        if version_id is None:
            return await latest_version(ctx, deployment.target_id)
        found = await ctx.session.scalar(
            select(AgentVersion).where(
                AgentVersion.id == version_id, AgentVersion.agent_id == deployment.agent_id
            )
        )
    if found is None:
        raise NotFound("Version not found.")
    return found


async def _add_revision(
    ctx: OrgContext,
    deployment: Deployment,
    version: Version,
    number: int,
    note: str,
    rollback_of: int | None = None,
) -> None:
    if isinstance(version, WorkflowVersion):
        await runnable_definition(ctx.session, deployment.project_id, version)
    ctx.session.add(
        DeploymentRevision(
            organization_id=ctx.org_id,
            deployment_id=deployment.id,
            number=number,
            agent_version_id=version.id if isinstance(version, AgentVersion) else None,
            workflow_version_id=version.id if isinstance(version, WorkflowVersion) else None,
            rollback_of=rollback_of,
            note=note,
            created_by=ctx.user.id,
        )
    )


@router.get("")
async def list_deployments(
    ctx: ReadCtx,
    page: PageDep,
    project_id: UUID | None = None,
    agent_id: UUID | None = None,
    workflow_id: UUID | None = None,
) -> Page[DeploymentOut]:
    query = visible_deployments(ctx)
    if project_id:
        query = query.where(Deployment.project_id == project_id)
    if agent_id:
        query = query.where(Deployment.agent_id == agent_id)
    if workflow_id:
        query = query.where(Deployment.workflow_id == workflow_id)
    total = await ctx.session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await ctx.session.scalars(
        query.order_by(Deployment.name, Deployment.id).limit(page.limit).offset(page.offset)
    )
    return Page(
        items=await _out(ctx, list(rows)), total=total or 0, limit=page.limit, offset=page.offset
    )


@router.post("", status_code=201)
async def create_deployment(body: DeploymentIn, ctx: WriteCtx) -> DeploymentOut:
    target = await _deployable(ctx, body.agent_id, body.workflow_id)
    deployment = Deployment(
        id=uuid4(),
        organization_id=ctx.org_id,
        project_id=target.project_id,
        agent_id=body.agent_id,
        workflow_id=body.workflow_id,
        name=body.name,
        slug=body.slug,
        requests_per_minute=body.requests_per_minute,
        created_by=ctx.user.id,
    )
    version = await _version(ctx, deployment, body.version_id)
    ctx.session.add(deployment)
    try:
        await ctx.session.flush()
    except IntegrityError:
        raise Conflict("Another deployment uses this address.", code="slug_taken") from None
    await _add_revision(ctx, deployment, version, 1, body.note)
    _audit(
        ctx,
        "deployment.created",
        deployment.id,
        name=body.name,
        slug=body.slug,
        version=version.number,
    )
    await ctx.session.commit()
    await ctx.session.refresh(deployment)
    return (await _out(ctx, [deployment]))[0]


@router.get("/{deployment_id}")
async def read_deployment(deployment_id: UUID, ctx: ReadCtx) -> DeploymentOut:
    return (await _out(ctx, [await get_deployment(ctx, deployment_id)]))[0]


@router.patch("/{deployment_id}")
async def update_deployment(
    deployment_id: UUID, body: DeploymentPatch, ctx: WriteCtx
) -> DeploymentOut:
    deployment = await get_deployment(ctx, deployment_id, lock=True)
    changes = body.model_dump(exclude_none=True)
    if body.status is DeploymentStatus.ACTIVE:
        await _deployable(ctx, deployment.agent_id, deployment.workflow_id)
    for field, value in changes.items():
        setattr(deployment, field, value)
    _audit(ctx, "deployment.updated", deployment.id, **changes)
    await ctx.session.commit()
    return (await _out(ctx, [deployment]))[0]


@router.get("/{deployment_id}/revisions")
async def list_revisions(deployment_id: UUID, ctx: ReadCtx, page: PageDep) -> Page[RevisionOut]:
    await get_deployment(ctx, deployment_id)
    scope = DeploymentRevision.deployment_id == deployment_id
    total = await ctx.session.scalar(
        select(func.count()).select_from(DeploymentRevision).where(scope)
    )
    rows = await ctx.session.execute(
        _revisions()
        .where(scope)
        .order_by(DeploymentRevision.number.desc())
        .limit(page.limit)
        .offset(page.offset)
    )
    return Page(
        items=[_revision_out(*row) for row in rows],
        total=total or 0,
        limit=page.limit,
        offset=page.offset,
    )


async def _go_live(
    ctx: OrgContext,
    deployment: Deployment,
    version: Version,
    action: str,
    note: str,
    rollback_of: int | None = None,
) -> DeploymentOut:
    """Add a revision. The caller holds the deployment's row lock, so numbers are consecutive."""
    live = await live_revision(ctx.session, deployment.id)
    if live.version_id == version.id:
        raise Conflict(f"Version {version.number} is already live.", code="already_live")
    number = live.number + 1
    await _add_revision(ctx, deployment, version, number, note, rollback_of)
    _audit(ctx, action, deployment.id, revision=number, version=version.number)
    await ctx.session.commit()
    return (await _out(ctx, [deployment]))[0]


@router.post("/{deployment_id}/revisions", status_code=201)
async def deploy_version(deployment_id: UUID, body: RevisionIn, ctx: WriteCtx) -> DeploymentOut:
    deployment = await get_deployment(ctx, deployment_id, lock=True)
    version = await _version(ctx, deployment, body.version_id)
    return await _go_live(ctx, deployment, version, "deployment.version_deployed", body.note)


@router.post("/{deployment_id}/rollback", status_code=201)
async def roll_back(deployment_id: UUID, body: RollbackIn, ctx: WriteCtx) -> DeploymentOut:
    deployment = await get_deployment(ctx, deployment_id, lock=True)
    revision = await ctx.session.scalar(
        select(DeploymentRevision).where(
            DeploymentRevision.deployment_id == deployment.id,
            DeploymentRevision.number == body.revision,
        )
    )
    if revision is None:
        raise NotFound("Revision not found.")
    version = await _version(ctx, deployment, revision.version_id)
    return await _go_live(
        ctx, deployment, version, "deployment.rolled_back", body.note, rollback_of=body.revision
    )
