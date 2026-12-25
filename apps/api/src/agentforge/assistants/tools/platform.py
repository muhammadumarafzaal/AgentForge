"""What exists in the organization, as far as the person may see it."""

import json
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, Field

from agentforge.api.deps import OrgContext, PageParams
from agentforge.api.routes import agents, knowledge, mcp, projects, providers, workflows
from agentforge.api.schemas import Input, Page
from agentforge.assistants.toolkit import Found, Turn, tool
from agentforge.core.permissions import Permission
from agentforge.execution.tools import ToolError
from agentforge.gateway.types import CAPABILITIES

LISTED = PageParams(limit=30, offset=0)
_MAX_MODELS = 80
_MAX_DEFINITION = 28_000

Search = Annotated[str | None, Field(max_length=120, description="Part of the name.")]


class ProjectSearch(Input):
    name: Search = None


class ResourceSearch(Input):
    project_id: UUID | None = None
    name: Search = None


class ModelSearch(Input):
    name: Search = None


class AgentId(Input):
    agent_id: UUID


class WorkflowId(Input):
    workflow_id: UUID


class ProjectId(Input):
    project_id: UUID


class ProjectChoice(Input):
    project_id: UUID | None = None


def pick(item: BaseModel, *fields: str) -> dict[str, Any]:
    return item.model_dump(mode="json", include=set(fields))


def listed(page: Page[Any], *fields: str) -> dict[str, Any]:
    """A page of rows, with the total so that the model knows when it does not see everything."""
    return {"total": page.total, "items": [pick(item, *fields) for item in page.items]}


@tool(Permission.READ, ProjectSearch)
async def list_projects(ctx: OrgContext, _: Turn, arguments: ProjectSearch) -> Found:
    """List the projects this person can see. Agents, workflows and knowledge bases belong to a
    project."""
    page = await projects.list_projects(ctx, LISTED, q=arguments.name)
    return Found(listed(page, "id", "name", "description"))


@tool(Permission.READ, ResourceSearch)
async def list_agents(ctx: OrgContext, _: Turn, arguments: ResourceSearch) -> Found:
    """List agents, newest change first. latest_version_id is what a workflow step refers to."""
    page = await agents.list_agents(ctx, LISTED, project_id=arguments.project_id, q=arguments.name)
    fields = ("id", "project_id", "name", "description", "latest_version", "latest_version_id")
    return Found(listed(page, *fields))


@tool(Permission.READ, AgentId)
async def get_agent(ctx: OrgContext, _: Turn, arguments: AgentId) -> Found:
    """Read one agent with the full configuration of its latest version."""
    agent = await agents.read_agent(arguments.agent_id, ctx)
    version = await agents.read_version(agent.latest_version_id, ctx)
    data = agent.model_dump(mode="json") | {"config": version.config.model_dump(mode="json")}
    return Found(data, max_text=12_000)


@tool(Permission.READ, ModelSearch)
async def list_models(ctx: OrgContext, _: Turn, arguments: ModelSearch) -> Found:
    """List the models in this organization's catalog, with prices in US dollars per million tokens
    (null means unknown). Models of the kind "mock" call no model and only repeat their input."""
    connected = {provider.id: provider for provider in await providers.list_providers(ctx)}
    wanted = (arguments.name or "").casefold()
    found = [m for m in await providers.list_models(ctx) if wanted in m.model.casefold()]
    items = []
    for model in found[:_MAX_MODELS]:
        provider = connected[model.provider_id]
        supports = CAPABILITIES[provider.kind]
        items.append(
            pick(model, "model", "provider_id", "context_window", "input_price", "output_price")
            | {
                "provider": provider.name,
                "kind": provider.kind,
                "enabled": provider.enabled,
                "accepts_temperature": supports.temperature,
                "accepts_effort": supports.effort,
            }
        )
    return Found({"total": len(found), "items": items})


@tool(Permission.READ, ProjectId)
async def list_tools(ctx: OrgContext, _: Turn, arguments: ProjectId) -> Found:
    """List the tools that agents and workflows of a project may use: the built-in tools, named in
    "tools" of an agent, and MCP tools, given by id in "mcp_tools"."""
    external = await mcp.list_tools(ctx, LISTED, project_id=arguments.project_id)
    return Found(
        {
            "builtin": [item.model_dump() for item in await agents.list_tools(ctx)],
            "mcp": listed(external, "id", "name", "server_name", "description", "policy"),
        }
    )


@tool(Permission.READ, ProjectChoice)
async def list_knowledge_bases(ctx: OrgContext, _: Turn, arguments: ProjectChoice) -> Found:
    """List knowledge bases. The number of documents counts only those this person may read."""
    page = await knowledge.list_knowledge_bases(ctx, LISTED, project_id=arguments.project_id)
    return Found(
        listed(page, "id", "project_id", "name", "description", "documents", "ready", "failed")
    )


@tool(Permission.READ, ResourceSearch)
async def list_workflows(ctx: OrgContext, _: Turn, arguments: ResourceSearch) -> Found:
    """List workflows, newest change first."""
    page = await workflows.list_workflows(
        ctx, LISTED, project_id=arguments.project_id, q=arguments.name
    )
    return Found(listed(page, "id", "project_id", "name", "description", "latest_version"))


@tool(Permission.READ, WorkflowId)
async def get_workflow(ctx: OrgContext, _: Turn, arguments: WorkflowId) -> Found:
    """Read one workflow with the definition of its latest version."""
    workflow = await workflows.read_workflow(arguments.workflow_id, ctx)
    version = await workflows.read_workflow_version(workflow.latest_version_id, ctx)
    data = workflow.model_dump(mode="json") | {
        "definition": version.definition.model_dump(mode="json")
    }
    if len(json.dumps(data)) > _MAX_DEFINITION:
        # Drafting a new version from a part of it would lose the rest.
        raise ToolError("This workflow is too large to be read here. Use the workflow editor.")
    return Found(data, max_text=_MAX_DEFINITION)
