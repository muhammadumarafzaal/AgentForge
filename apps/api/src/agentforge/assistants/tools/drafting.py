"""Drafts of agents and workflows. Each is checked like an API request, and then only stored."""

from typing import Annotated, Any
from uuid import UUID

from pydantic import Field, JsonValue, ValidationError, WithJsonSchema
from sqlalchemy import select

from agentforge.api.deps import OrgContext
from agentforge.api.routes import agents, workflows
from agentforge.api.schemas import AgentIn, Input, VersionIn
from agentforge.api.workflow_schemas import RawDefinition, WorkflowIn, WorkflowVersionIn
from agentforge.assistants import proposals
from agentforge.assistants.toolkit import (
    Found,
    Turn,
    describe_problems,
    inline_references,
    tool,
)
from agentforge.core.errors import Conflict
from agentforge.core.permissions import Permission
from agentforge.execution.config import AgentConfig
from agentforge.execution.tools import ToolError
from agentforge.models import Agent, AssistantProposal, ProposalKind, Workflow
from agentforge.services.access import get_project

# Drafts of one turn, valid or not. A model that cannot get one right would otherwise go on until
# its step limit.
MAX_DRAFTS = 6


def _change_schema() -> dict[str, Any]:
    schema = inline_references(AgentConfig.model_json_schema())
    return {
        "type": "object",
        "description": "Only the settings to replace. Each one replaces the current setting as a "
        "whole, and all others stay as they are.",
        "properties": schema["properties"],
        "additionalProperties": False,
    }


class AgentVersionDraft(Input):
    agent_id: UUID
    changes: Annotated[dict[str, JsonValue], Field(min_length=1), WithJsonSchema(_change_schema())]
    note: str = Field(default="", max_length=500, description="What changes and why, briefly.")


class WorkflowVersionDraft(Input):
    workflow_id: UUID
    definition: RawDefinition
    note: str = Field(default="", max_length=500, description="What changes and why, briefly.")


class ProposalId(Input):
    proposal_id: UUID


def _count_draft(turn: Turn) -> None:
    if turn.drafts >= MAX_DRAFTS:
        raise ToolError(
            f"This was tried {MAX_DRAFTS} times. Stop drafting and tell the person what is open."
        )
    turn.drafts += 1


async def _require_free_name(
    ctx: OrgContext, model: type[Agent] | type[Workflow], project_id: UUID, name: str
) -> None:
    taken = await ctx.session.scalar(
        select(model.id).where(
            model.project_id == project_id, model.name == name, model.archived_at.is_(None)
        )
    )
    if taken is not None:
        raise Conflict(f"The name {name!r} is already used in this project. Choose another one.")


def _stored(proposal: AssistantProposal) -> Found:
    return Found(
        {
            "proposal_id": proposal.id,
            "status": "Nothing has changed yet. The person sees this draft with a button to "
            "confirm it, and only that carries it out.",
        },
        proposal_id=proposal.id,
    )


@tool(Permission.AGENTS_WRITE, AgentIn)
async def propose_agent(ctx: OrgContext, turn: Turn, arguments: AgentIn) -> Found:
    """Draft a new agent for this person to review. It is checked like a real one, and problems come
    back to you. Take every id from the tools that list projects, models, tools and knowledge
    bases."""
    _count_draft(turn)
    await get_project(ctx, arguments.project_id, active=True)
    await agents.check_config(ctx, arguments.project_id, arguments.config)
    await _require_free_name(ctx, Agent, arguments.project_id, arguments.name)
    return _stored(await proposals.propose(ctx, turn, ProposalKind.CREATE_AGENT, arguments))


@tool(Permission.AGENTS_WRITE, AgentVersionDraft)
async def propose_agent_version(ctx: OrgContext, turn: Turn, arguments: AgentVersionDraft) -> Found:
    """Draft a new version of an existing agent for this person to review. Read the agent first, and
    give only the settings that change."""
    _count_draft(turn)
    agent = await agents.get_agent(ctx, arguments.agent_id)
    if agent.archived_at is not None:
        raise Conflict("This agent is archived.")
    base = await agents.latest_version(ctx, agent.id)
    current = AgentConfig.model_validate(base.config)
    try:
        config = AgentConfig.model_validate(current.model_dump(mode="json") | arguments.changes)
    except ValidationError as error:
        raise ToolError(describe_problems(error)) from None
    if config == current:
        raise ToolError("These settings are the same as in the current version.")
    await agents.check_config(ctx, agent.project_id, config)
    change = proposals.AgentChange(
        agent_id=agent.id,
        base_version_id=base.id,
        body=VersionIn(config=config, note=arguments.note),
    )
    return _stored(await proposals.propose(ctx, turn, ProposalKind.SAVE_AGENT_VERSION, change))


@tool(Permission.AGENTS_WRITE, WorkflowIn)
async def propose_workflow(ctx: OrgContext, turn: Turn, arguments: WorkflowIn) -> Found:
    """Draft a new workflow for this person to review. The server validates the definition, and
    problems come back to you with the step they belong to."""
    _count_draft(turn)
    await get_project(ctx, arguments.project_id, active=True)
    definition = await workflows.require_valid(ctx, arguments.project_id, arguments.definition)
    await _require_free_name(ctx, Workflow, arguments.project_id, arguments.name)
    complete = arguments.model_copy(update={"definition": definition.model_dump(mode="json")})
    return _stored(await proposals.propose(ctx, turn, ProposalKind.CREATE_WORKFLOW, complete))


@tool(Permission.AGENTS_WRITE, WorkflowVersionDraft)
async def propose_workflow_version(
    ctx: OrgContext, turn: Turn, arguments: WorkflowVersionDraft
) -> Found:
    """Draft a new version of an existing workflow for this person to review. Read the workflow
    first, and give the complete new definition."""
    _count_draft(turn)
    workflow = await workflows.get_workflow(ctx, arguments.workflow_id)
    if workflow.archived_at is not None:
        raise Conflict("This workflow is archived.")
    base = await workflows.latest_version(ctx, workflow.id)
    definition = await workflows.require_valid(ctx, workflow.project_id, arguments.definition)
    complete = definition.model_dump(mode="json")
    if complete == base.definition:
        raise ToolError("This definition is the same as the current version.")
    change = proposals.WorkflowChange(
        workflow_id=workflow.id,
        base_version_id=base.id,
        body=WorkflowVersionIn(definition=complete, note=arguments.note),
    )
    return _stored(await proposals.propose(ctx, turn, ProposalKind.SAVE_WORKFLOW_VERSION, change))


@tool(Permission.READ, ProposalId)
async def get_proposal(ctx: OrgContext, _: Turn, arguments: ProposalId) -> Found:
    """Read an earlier proposal of this conversation: what it contains, and whether the person
    confirmed or dismissed it."""
    proposal = await proposals.get_proposal(ctx, arguments.proposal_id)
    data = {
        "kind": proposal.kind,
        "status": proposals.state(proposal),
        "created_or_changed_id": proposal.resource_id,
        "content": proposals.read_payload(proposal).model_dump(mode="json"),
    }
    return Found(data, max_text=12_000)
