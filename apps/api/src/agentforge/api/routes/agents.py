from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Select, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.exc import IntegrityError

from agentforge.api.deps import OrgContext, PageDep, require
from agentforge.api.schemas import (
    AgentIn,
    AgentOut,
    AgentPatch,
    Page,
    ToolOut,
    VersionIn,
    VersionOut,
)
from agentforge.core.errors import Conflict, NotFound, Unprocessable
from agentforge.core.permissions import Permission
from agentforge.execution.config import AgentConfig
from agentforge.execution.mcp.calls import usable_tools
from agentforge.execution.tools import BUILTIN_TOOLS
from agentforge.gateway.types import CAPABILITIES
from agentforge.models import (
    Agent,
    AgentVersion,
    CatalogModel,
    McpTool,
    ModelProviderConfig,
    Project,
)
from agentforge.services.access import get_project, visible_projects
from agentforge.services.audit import record_audit
from agentforge.services.deployments import has_active_deployment
from agentforge.services.knowledge import check_knowledge

router = APIRouter(tags=["agents"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]
WriteCtx = Annotated[OrgContext, Depends(require(Permission.AGENTS_WRITE))]


def visible_agents(ctx: OrgContext) -> Select[Agent]:
    projects = visible_projects(ctx).with_only_columns(Project.id)
    return select(Agent).where(Agent.organization_id == ctx.org_id, Agent.project_id.in_(projects))


async def get_agent(ctx: OrgContext, agent_id: UUID, *, lock: bool = False) -> Agent:
    query = visible_agents(ctx).where(Agent.id == agent_id)
    agent = await ctx.session.scalar(query.with_for_update() if lock else query)
    if agent is None:
        raise NotFound("Agent not found.")
    return agent


async def latest_version(ctx: OrgContext, agent_id: UUID) -> AgentVersion:
    version = await ctx.session.scalar(
        select(AgentVersion)
        .where(AgentVersion.agent_id == agent_id, AgentVersion.organization_id == ctx.org_id)
        .order_by(AgentVersion.number.desc())
        .limit(1)
    )
    if version is None:
        raise NotFound("This agent has no saved version.")
    return version


async def _out(ctx: OrgContext, agents: list[Agent]) -> list[AgentOut]:
    rows = await ctx.session.execute(
        select(AgentVersion.agent_id, AgentVersion.id, AgentVersion.number)
        .where(AgentVersion.agent_id.in_([a.id for a in agents]))
        .ext(distinct_on(AgentVersion.agent_id))
        .order_by(AgentVersion.agent_id, AgentVersion.number.desc())
    )
    latest = {agent_id: (version_id, number) for agent_id, version_id, number in rows}
    return [
        AgentOut(
            id=a.id,
            project_id=a.project_id,
            name=a.name,
            description=a.description,
            created_at=a.created_at,
            updated_at=a.updated_at,
            archived_at=a.archived_at,
            latest_version_id=latest[a.id][0],
            latest_version=latest[a.id][1],
        )
        for a in agents
    ]


async def check_models(ctx: OrgContext, config: AgentConfig) -> None:
    """Checks that need the database: the models exist here and accept the chosen settings."""
    settings = config.model
    for index, ref in enumerate(settings.candidates):
        kind = await ctx.session.scalar(
            select(ModelProviderConfig.kind)
            .join(CatalogModel, CatalogModel.provider_id == ModelProviderConfig.id)
            .where(
                ModelProviderConfig.id == ref.provider_id,
                ModelProviderConfig.organization_id == ctx.org_id,
                CatalogModel.model == ref.model,
            )
        )
        if kind is None:
            raise Unprocessable(
                f"The model {ref.model} is not in your catalog.", code="unknown_model"
            )
        # Fallbacks may support less; the router leaves out what they do not accept.
        if index == 0:
            supports = CAPABILITIES[kind]
            if settings.temperature is not None and not supports.temperature:
                raise Unprocessable(
                    f"{kind} models do not accept a temperature.", code="unsupported_setting"
                )
            if settings.effort is not None and not supports.effort:
                raise Unprocessable(
                    f"{kind} models do not accept an effort level.", code="unsupported_setting"
                )


async def _check_mcp_tools(ctx: OrgContext, project_id: UUID, config: AgentConfig) -> None:
    if not config.mcp_tools:
        return
    usable = usable_tools(ctx.org_id, project_id).with_only_columns(McpTool.id)
    found = set(await ctx.session.scalars(usable.where(McpTool.id.in_(config.mcp_tools))))
    if missing := len(set(config.mcp_tools) - found):
        raise Unprocessable(
            f"{missing} of the attached MCP tools cannot be used in this project. Remove them, or"
            " ask an administrator to enable them.",
            code="mcp_tool_unavailable",
        )


async def check_config(ctx: OrgContext, project_id: UUID, config: AgentConfig) -> None:
    """Everything the configuration refers to exists and may be used in this project."""
    await check_models(ctx, config)
    await _check_mcp_tools(ctx, project_id, config)
    await check_knowledge(ctx, project_id, config)


def _audit(ctx: OrgContext, action: str, agent_id: UUID, **details: object) -> None:
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action=action,
        resource_type="agent",
        resource_id=agent_id,
        **details,
    )


def _version(ctx: OrgContext, agent_id: UUID, number: int, body: VersionIn) -> AgentVersion:
    return AgentVersion(
        id=uuid4(),
        organization_id=ctx.org_id,
        agent_id=agent_id,
        number=number,
        config=body.config.model_dump(mode="json"),
        note=body.note,
        created_by=ctx.user.id,
    )


async def _commit_unique_name(ctx: OrgContext) -> None:
    try:
        await ctx.session.commit()
    except IntegrityError:
        raise Conflict(
            "An agent with this name already exists in the project.", code="name_taken"
        ) from None


@router.get("/tools")
async def list_tools(_: ReadCtx) -> list[ToolOut]:
    return [
        ToolOut(name=t.spec.name, description=t.spec.description, parameters=t.spec.parameters)
        for t in BUILTIN_TOOLS.values()
    ]


@router.get("/agents")
async def list_agents(
    ctx: ReadCtx,
    page: PageDep,
    project_id: UUID | None = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
    archived: bool = False,
) -> Page[AgentOut]:
    query = visible_agents(ctx).where(
        Agent.archived_at.is_not(None) if archived else Agent.archived_at.is_(None)
    )
    if project_id:
        query = query.where(Agent.project_id == project_id)
    if q:
        query = query.where(Agent.name.icontains(q, autoescape=True))
    total = await ctx.session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await ctx.session.scalars(
        query.order_by(Agent.updated_at.desc(), Agent.id).limit(page.limit).offset(page.offset)
    )
    return Page(
        items=await _out(ctx, list(rows)), total=total or 0, limit=page.limit, offset=page.offset
    )


async def add_agent(ctx: OrgContext, body: AgentIn) -> Agent:
    """Add an agent with its first version to the transaction."""
    await get_project(ctx, body.project_id, active=True)
    await check_config(ctx, body.project_id, body.config)
    agent = Agent(
        id=uuid4(),
        organization_id=ctx.org_id,
        project_id=body.project_id,
        name=body.name,
        description=body.description,
        created_by=ctx.user.id,
    )
    ctx.session.add(agent)
    try:
        await ctx.session.flush()
    except IntegrityError:
        raise Conflict(
            "An agent with this name already exists in the project.", code="name_taken"
        ) from None
    ctx.session.add(_version(ctx, agent.id, 1, body))
    _audit(ctx, "agent.created", agent.id, name=body.name)
    return agent


@router.post("/agents", status_code=201)
async def create_agent(body: AgentIn, ctx: WriteCtx) -> AgentOut:
    agent = await add_agent(ctx, body)
    await ctx.session.commit()
    await ctx.session.refresh(agent)
    return (await _out(ctx, [agent]))[0]


@router.get("/agents/{agent_id}")
async def read_agent(agent_id: UUID, ctx: ReadCtx) -> AgentOut:
    return (await _out(ctx, [await get_agent(ctx, agent_id)]))[0]


@router.patch("/agents/{agent_id}")
async def update_agent(agent_id: UUID, body: AgentPatch, ctx: WriteCtx) -> AgentOut:
    agent = await get_agent(ctx, agent_id, lock=body.archived is not None)
    changes = body.model_dump(exclude_none=True)
    archived = changes.pop("archived", None)
    if archived and await has_active_deployment(ctx.session, agent.id):
        raise Conflict("Pause the deployments of this agent first.", code="agent_deployed")
    for field, value in changes.items():
        setattr(agent, field, value)
    if archived is not None:
        agent.archived_at = datetime.now(UTC) if archived else None
        changes["archived"] = archived
    _audit(ctx, "agent.updated", agent.id, **changes)
    await _commit_unique_name(ctx)
    await ctx.session.refresh(agent)
    return (await _out(ctx, [agent]))[0]


@router.get("/agents/{agent_id}/versions")
async def list_versions(agent_id: UUID, ctx: ReadCtx, page: PageDep) -> Page[VersionOut]:
    await get_agent(ctx, agent_id)
    scope = AgentVersion.agent_id == agent_id
    total = await ctx.session.scalar(select(func.count()).select_from(AgentVersion).where(scope))
    rows = await ctx.session.scalars(
        select(AgentVersion)
        .where(scope)
        .order_by(AgentVersion.number.desc())
        .limit(page.limit)
        .offset(page.offset)
    )
    return Page(
        items=[VersionOut.model_validate(row) for row in rows],
        total=total or 0,
        limit=page.limit,
        offset=page.offset,
    )


async def add_version(ctx: OrgContext, agent_id: UUID, body: VersionIn) -> AgentVersion:
    """Add the next version to the transaction."""
    # The row lock makes concurrent saves take consecutive numbers.
    agent = await get_agent(ctx, agent_id, lock=True)
    if agent.archived_at is not None:
        raise Conflict("Restore this agent before editing it.", code="archived")
    await check_config(ctx, agent.project_id, body.config)
    number = (await latest_version(ctx, agent_id)).number + 1
    version = _version(ctx, agent_id, number, body)
    ctx.session.add(version)
    agent.updated_at = datetime.now(UTC)
    _audit(ctx, "agent.version_saved", agent_id, number=number)
    return version


@router.post("/agents/{agent_id}/versions", status_code=201)
async def save_version(agent_id: UUID, body: VersionIn, ctx: WriteCtx) -> VersionOut:
    version = await add_version(ctx, agent_id, body)
    await ctx.session.commit()
    await ctx.session.refresh(version)
    return VersionOut.model_validate(version)


@router.get("/agent-versions/{version_id}")
async def read_version(version_id: UUID, ctx: ReadCtx) -> VersionOut:
    version = await ctx.session.scalar(
        select(AgentVersion).where(
            AgentVersion.id == version_id, AgentVersion.organization_id == ctx.org_id
        )
    )
    if version is None:
        raise NotFound("Version not found.")
    await get_agent(ctx, version.agent_id)
    return VersionOut.model_validate(version)
