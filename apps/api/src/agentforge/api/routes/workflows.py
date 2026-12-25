from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Select, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.exc import IntegrityError

from agentforge.api.deps import OrgContext, PageDep, require
from agentforge.api.routes.agents import check_models
from agentforge.api.schemas import Page
from agentforge.api.workflow_schemas import (
    RawDefinition,
    ValidateIn,
    ValidationOut,
    WorkflowIn,
    WorkflowOut,
    WorkflowPatch,
    WorkflowVersionIn,
    WorkflowVersionOut,
)
from agentforge.core.errors import AppError, Conflict, NotFound, Unprocessable
from agentforge.core.permissions import Permission
from agentforge.execution.config import AgentConfig
from agentforge.execution.mcp.calls import usable_tools
from agentforge.gateway.types import ToolSpec
from agentforge.models import (
    Agent,
    AgentVersion,
    KnowledgeBase,
    McpTool,
    Project,
    Workflow,
    WorkflowVersion,
)
from agentforge.services.access import get_project, visible_projects
from agentforge.services.audit import record_audit
from agentforge.workflows.definition import (
    AgentNode,
    LlmNode,
    McpToolNode,
    RetrieverNode,
    WorkflowDefinition,
)
from agentforge.workflows.nodes import HANDLERS
from agentforge.workflows.validation import Problem, check_mcp_arguments, validate

router = APIRouter(tags=["workflows"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]
WriteCtx = Annotated[OrgContext, Depends(require(Permission.AGENTS_WRITE))]


def visible_workflows(ctx: OrgContext) -> Select[Workflow]:
    projects = visible_projects(ctx).with_only_columns(Project.id)
    return select(Workflow).where(
        Workflow.organization_id == ctx.org_id, Workflow.project_id.in_(projects)
    )


async def get_workflow(ctx: OrgContext, workflow_id: UUID, *, lock: bool = False) -> Workflow:
    query = visible_workflows(ctx).where(Workflow.id == workflow_id)
    workflow = await ctx.session.scalar(query.with_for_update() if lock else query)
    if workflow is None:
        raise NotFound("Workflow not found.")
    return workflow


async def latest_version(ctx: OrgContext, workflow_id: UUID) -> WorkflowVersion:
    version = await ctx.session.scalar(
        select(WorkflowVersion)
        .where(
            WorkflowVersion.workflow_id == workflow_id,
            WorkflowVersion.organization_id == ctx.org_id,
        )
        .order_by(WorkflowVersion.number.desc())
        .limit(1)
    )
    if version is None:
        raise NotFound("This workflow has no saved version.")
    return version


async def check_resources(
    ctx: OrgContext, project_id: UUID, definition: WorkflowDefinition
) -> list[Problem]:
    """Checks that need the database: agents and models exist here and can be used."""
    problems = []
    for node in definition.nodes:
        if isinstance(node, AgentNode):
            row = (
                await ctx.session.execute(
                    select(Agent.name, Agent.archived_at)
                    .join(AgentVersion, AgentVersion.agent_id == Agent.id)
                    .where(
                        AgentVersion.id == node.config.agent_version_id,
                        Agent.organization_id == ctx.org_id,
                        # Access is granted by project, so a workflow stays inside its own.
                        Agent.project_id == project_id,
                    )
                )
            ).one_or_none()
            if row is None or row.archived_at is not None:
                problems.append(
                    Problem(
                        code="agent_archived" if row else "unknown_agent",
                        message=f"The agent {row.name} is archived."
                        if row
                        else "This agent version does not exist in the workflow's project.",
                        node_id=node.id,
                        field="config.agent_version_id",
                    )
                )
        elif isinstance(node, LlmNode):
            try:
                await check_models(ctx, AgentConfig(model=node.config.model))
            except AppError as error:
                problems.append(
                    Problem(
                        code=error.code,
                        message=error.message,
                        node_id=node.id,
                        field="config.model",
                    )
                )
        elif isinstance(node, McpToolNode):
            tool = await ctx.session.scalar(
                usable_tools(ctx.org_id, project_id).where(McpTool.id == node.config.tool_id)
            )
            if tool is None:
                problems.append(
                    Problem(
                        code="unknown_tool",
                        message="This MCP tool is not enabled for the workflow's project.",
                        node_id=node.id,
                        field="config.tool_id",
                    )
                )
            else:
                spec = ToolSpec(tool.model_name, tool.description, tool.input_schema)
                problems += check_mcp_arguments(node, spec)
        elif isinstance(node, RetrieverNode):
            found = await ctx.session.scalar(
                select(KnowledgeBase.id).where(
                    KnowledgeBase.id == node.config.knowledge_base_id,
                    KnowledgeBase.organization_id == ctx.org_id,
                    KnowledgeBase.project_id == project_id,
                )
            )
            if found is None:
                problems.append(
                    Problem(
                        code="unknown_knowledge_base",
                        message="This knowledge base does not exist in the workflow's project.",
                        node_id=node.id,
                        field="config.knowledge_base_id",
                    )
                )
    return problems


async def _checked(
    ctx: OrgContext, project_id: UUID, raw: RawDefinition
) -> tuple[WorkflowDefinition | None, list[Problem]]:
    definition, problems = validate(raw, HANDLERS.keys())
    if definition is not None:
        problems = await check_resources(ctx, project_id, definition)
    return definition, problems


async def require_valid(
    ctx: OrgContext, project_id: UUID, raw: RawDefinition
) -> WorkflowDefinition:
    definition, problems = await _checked(ctx, project_id, raw)
    if definition is None or problems:
        raise invalid_workflow(problems)
    return definition


def invalid_workflow(problems: list[Problem]) -> Unprocessable:
    return Unprocessable(
        "The workflow has problems.",
        code="invalid_workflow",
        details=[problem.model_dump() for problem in problems],
    )


async def _out(ctx: OrgContext, workflows: list[Workflow]) -> list[WorkflowOut]:
    rows = await ctx.session.execute(
        select(WorkflowVersion.workflow_id, WorkflowVersion.id, WorkflowVersion.number)
        .where(WorkflowVersion.workflow_id.in_([w.id for w in workflows]))
        .ext(distinct_on(WorkflowVersion.workflow_id))
        .order_by(WorkflowVersion.workflow_id, WorkflowVersion.number.desc())
    )
    latest = {workflow_id: (version_id, number) for workflow_id, version_id, number in rows}
    return [
        WorkflowOut(
            id=w.id,
            project_id=w.project_id,
            name=w.name,
            description=w.description,
            created_at=w.created_at,
            updated_at=w.updated_at,
            archived_at=w.archived_at,
            latest_version_id=latest[w.id][0],
            latest_version=latest[w.id][1],
        )
        for w in workflows
    ]


def _audit(ctx: OrgContext, action: str, workflow_id: UUID, **details: object) -> None:
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action=action,
        resource_type="workflow",
        resource_id=workflow_id,
        **details,
    )


def _version(
    ctx: OrgContext, workflow_id: UUID, number: int, definition: WorkflowDefinition, note: str
) -> WorkflowVersion:
    return WorkflowVersion(
        id=uuid4(),
        organization_id=ctx.org_id,
        workflow_id=workflow_id,
        number=number,
        definition=definition.model_dump(mode="json"),
        note=note,
        created_by=ctx.user.id,
    )


def _name_taken() -> Conflict:
    return Conflict("A workflow with this name already exists in the project.", code="name_taken")


@router.post("/workflows/validate")
async def validate_workflow(body: ValidateIn, ctx: ReadCtx) -> ValidationOut:
    await get_project(ctx, body.project_id)
    _, problems = await _checked(ctx, body.project_id, body.definition)
    return ValidationOut(valid=not problems, problems=problems)


@router.get("/workflows")
async def list_workflows(
    ctx: ReadCtx,
    page: PageDep,
    project_id: UUID | None = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
    archived: bool = False,
) -> Page[WorkflowOut]:
    query = visible_workflows(ctx).where(
        Workflow.archived_at.is_not(None) if archived else Workflow.archived_at.is_(None)
    )
    if project_id:
        query = query.where(Workflow.project_id == project_id)
    if q:
        query = query.where(Workflow.name.icontains(q, autoescape=True))
    total = await ctx.session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await ctx.session.scalars(
        query.order_by(Workflow.updated_at.desc(), Workflow.id)
        .limit(page.limit)
        .offset(page.offset)
    )
    return Page(
        items=await _out(ctx, list(rows)), total=total or 0, limit=page.limit, offset=page.offset
    )


async def add_workflow(ctx: OrgContext, body: WorkflowIn) -> Workflow:
    """Add a workflow with its first version to the transaction."""
    await get_project(ctx, body.project_id, active=True)
    definition = await require_valid(ctx, body.project_id, body.definition)
    workflow = Workflow(
        id=uuid4(),
        organization_id=ctx.org_id,
        project_id=body.project_id,
        name=body.name,
        description=body.description,
        created_by=ctx.user.id,
    )
    ctx.session.add(workflow)
    try:
        await ctx.session.flush()
    except IntegrityError:
        raise _name_taken() from None
    ctx.session.add(_version(ctx, workflow.id, 1, definition, body.note))
    _audit(ctx, "workflow.created", workflow.id, name=body.name)
    return workflow


@router.post("/workflows", status_code=201)
async def create_workflow(body: WorkflowIn, ctx: WriteCtx) -> WorkflowOut:
    workflow = await add_workflow(ctx, body)
    await ctx.session.commit()
    await ctx.session.refresh(workflow)
    return (await _out(ctx, [workflow]))[0]


@router.get("/workflows/{workflow_id}")
async def read_workflow(workflow_id: UUID, ctx: ReadCtx) -> WorkflowOut:
    return (await _out(ctx, [await get_workflow(ctx, workflow_id)]))[0]


@router.patch("/workflows/{workflow_id}")
async def update_workflow(workflow_id: UUID, body: WorkflowPatch, ctx: WriteCtx) -> WorkflowOut:
    workflow = await get_workflow(ctx, workflow_id)
    changes = body.model_dump(exclude_none=True)
    archived = changes.pop("archived", None)
    for field, value in changes.items():
        setattr(workflow, field, value)
    if archived is not None:
        workflow.archived_at = datetime.now(UTC) if archived else None
        changes["archived"] = archived
    _audit(ctx, "workflow.updated", workflow.id, **changes)
    try:
        await ctx.session.commit()
    except IntegrityError:
        raise _name_taken() from None
    await ctx.session.refresh(workflow)
    return (await _out(ctx, [workflow]))[0]


@router.get("/workflows/{workflow_id}/versions")
async def list_workflow_versions(
    workflow_id: UUID, ctx: ReadCtx, page: PageDep
) -> Page[WorkflowVersionOut]:
    await get_workflow(ctx, workflow_id)
    scope = WorkflowVersion.workflow_id == workflow_id
    total = await ctx.session.scalar(select(func.count()).select_from(WorkflowVersion).where(scope))
    rows = await ctx.session.scalars(
        select(WorkflowVersion)
        .where(scope)
        .order_by(WorkflowVersion.number.desc())
        .limit(page.limit)
        .offset(page.offset)
    )
    return Page(
        items=[WorkflowVersionOut.model_validate(row) for row in rows],
        total=total or 0,
        limit=page.limit,
        offset=page.offset,
    )


async def add_workflow_version(
    ctx: OrgContext, workflow_id: UUID, body: WorkflowVersionIn
) -> WorkflowVersion:
    """Add the next version to the transaction."""
    # The row lock makes concurrent saves take consecutive numbers.
    workflow = await get_workflow(ctx, workflow_id, lock=True)
    if workflow.archived_at is not None:
        raise Conflict("Restore this workflow before editing it.", code="archived")
    definition = await require_valid(ctx, workflow.project_id, body.definition)
    number = (await latest_version(ctx, workflow_id)).number + 1
    version = _version(ctx, workflow_id, number, definition, body.note)
    ctx.session.add(version)
    workflow.updated_at = datetime.now(UTC)
    _audit(ctx, "workflow.version_saved", workflow_id, number=number)
    return version


@router.post("/workflows/{workflow_id}/versions", status_code=201)
async def save_workflow_version(
    workflow_id: UUID, body: WorkflowVersionIn, ctx: WriteCtx
) -> WorkflowVersionOut:
    version = await add_workflow_version(ctx, workflow_id, body)
    await ctx.session.commit()
    await ctx.session.refresh(version)
    return WorkflowVersionOut.model_validate(version)


@router.get("/workflow-versions/{version_id}")
async def read_workflow_version(version_id: UUID, ctx: ReadCtx) -> WorkflowVersionOut:
    version = await ctx.session.scalar(
        select(WorkflowVersion).where(
            WorkflowVersion.id == version_id, WorkflowVersion.organization_id == ctx.org_id
        )
    )
    if version is None:
        raise NotFound("Version not found.")
    await get_workflow(ctx, version.workflow_id)
    return WorkflowVersionOut.model_validate(version)
