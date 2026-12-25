"""Starting workflow runs, for people and for API keys."""

from uuid import UUID

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.core.errors import AppError, Conflict, Unprocessable
from agentforge.execution.config import AgentConfig
from agentforge.execution.mcp.calls import usable_tools
from agentforge.execution.queue import enqueue_workflow
from agentforge.gateway.types import ToolSpec
from agentforge.models import (
    Agent,
    AgentVersion,
    KnowledgeBase,
    McpTool,
    RunStatus,
    WorkflowRun,
    WorkflowVersion,
)
from agentforge.services.models import check_models
from agentforge.services.usage import admit_run, lock_usage
from agentforge.workflows.definition import (
    AgentNode,
    LlmNode,
    McpToolNode,
    RetrieverNode,
    WorkflowDefinition,
)
from agentforge.workflows.inputs import InvalidInput, read_input
from agentforge.workflows.validation import Problem, check_mcp_arguments

log = structlog.get_logger()


class InvalidWorkflow(Unprocessable):
    code = "invalid_workflow"

    def __init__(self, problems: list[Problem]) -> None:
        super().__init__(
            "The workflow has problems.", details=[problem.model_dump() for problem in problems]
        )


async def check_resources(
    session: AsyncSession, org_id: UUID, project_id: UUID, definition: WorkflowDefinition
) -> list[Problem]:
    """Checks that need the database: agents and models exist here and can be used."""
    problems = []
    for node in definition.nodes:
        if isinstance(node, AgentNode):
            row = (
                await session.execute(
                    select(Agent.name, Agent.archived_at)
                    .join(AgentVersion, AgentVersion.agent_id == Agent.id)
                    .where(
                        AgentVersion.id == node.config.agent_version_id,
                        Agent.organization_id == org_id,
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
                await check_models(session, org_id, AgentConfig(model=node.config.model))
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
            tool = await session.scalar(
                usable_tools(org_id, project_id).where(McpTool.id == node.config.tool_id)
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
            found = await session.scalar(
                select(KnowledgeBase.id).where(
                    KnowledgeBase.id == node.config.knowledge_base_id,
                    KnowledgeBase.organization_id == org_id,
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


async def runnable_definition(
    session: AsyncSession, project_id: UUID, version: WorkflowVersion
) -> WorkflowDefinition:
    """An agent may have been archived, or a model removed, since the version was saved."""
    definition = WorkflowDefinition.model_validate(version.definition)
    if problems := await check_resources(session, version.organization_id, project_id, definition):
        raise InvalidWorkflow(problems)
    return definition


async def _accepted_before(session: AsyncSession, run: WorkflowRun) -> WorkflowRun | None:
    if run.idempotency_key is None:
        return None
    caller = (
        WorkflowRun.created_by == run.created_by
        if run.api_key_id is None
        else WorkflowRun.api_key_id == run.api_key_id
    )
    earlier = await session.scalar(
        select(WorkflowRun).where(
            WorkflowRun.organization_id == run.organization_id,
            WorkflowRun.idempotency_key == run.idempotency_key,
            caller,
        )
    )
    if earlier is None:
        return None
    # Read as it was then: a version that went live since may declare other fields.
    version = await session.get_one(WorkflowVersion, earlier.workflow_version_id)
    definition = WorkflowDefinition.model_validate(version.definition)
    try:
        same_input = read_input(definition, run.input) == earlier.input
    except InvalidInput:
        same_input = False
    if (
        not same_input
        or earlier.workflow_id != run.workflow_id
        or earlier.deployment_id != run.deployment_id
    ):
        raise Conflict(
            "This idempotency key was used for a different request.", code="idempotency_mismatch"
        )
    return earlier


async def submit_workflow_run(session: AsyncSession, run: WorkflowRun) -> UUID:
    """Check, store and queue a new run. Its `input` is what the caller sent.

    A run is started by a person (`created_by`) or by an API key (`api_key_id`). A key acts for no
    person: it can use what belongs to the workflow's project, and no restricted documents.

    Returns the id of the earlier run when the request repeats its idempotency key.
    """
    await lock_usage(session, run.organization_id)
    if earlier := await _accepted_before(session, run):
        # A repeated request starts nothing, so a used-up quota does not refuse it.
        await session.commit()
        return earlier.id
    version = await session.get_one(WorkflowVersion, run.workflow_version_id)
    definition = await runnable_definition(session, run.project_id, version)
    try:
        run.input = read_input(definition, run.input)
    except InvalidInput as error:
        raise Unprocessable(str(error), code="invalid_input") from None
    await admit_run(session, run.organization_id)
    session.add(run)
    await session.commit()
    await queue_workflow_run(session, run, "start")
    return run.id


async def queue_workflow_run(session: AsyncSession, run: WorkflowRun, reason: str) -> None:
    try:
        await enqueue_workflow(run.organization_id, run.id, reason)
    except Exception:
        log.exception("enqueue_failed", run_id=str(run.id))
        run.status = RunStatus.FAILED
        run.error_code = "queue_unavailable"
        run.error_message = "The run could not be queued."
        run.finished_at = func.now()
        await session.commit()
        error = AppError("The run could not be queued. Try again.", code="queue_unavailable")
        error.status_code = 503
        raise error from None
