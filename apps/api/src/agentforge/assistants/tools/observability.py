"""Runs, their failures, latency and cost. Output that is hidden from the person stays hidden."""

from dataclasses import asdict
from typing import Annotated
from uuid import UUID

from pydantic import Field

from agentforge.api.deps import OrgContext, PageParams
from agentforge.api.routes import runs, usage, workflow_runs
from agentforge.api.schemas import Input
from agentforge.assistants.toolkit import Found, NoArguments, Turn, tool
from agentforge.assistants.tools.platform import listed
from agentforge.core.permissions import Permission
from agentforge.models import RunStatus
from agentforge.services.run_statistics import run_statistics


class Period(Input):
    days: int = Field(default=7, ge=1, le=90)
    project_id: UUID | None = None
    agent_id: UUID | None = None


class RunSearch(Input):
    status: RunStatus | None = None
    project_id: UUID | None = None
    agent_id: UUID | None = None
    limit: int = Field(default=15, ge=1, le=30)


class WorkflowRunSearch(Input):
    status: RunStatus | None = None
    project_id: UUID | None = None
    workflow_id: UUID | None = None
    limit: int = Field(default=15, ge=1, le=30)


class RunId(Input):
    run_id: Annotated[UUID, Field(description="The id of a run, as a list of runs gives it.")]


@tool(Permission.READ, Period)
async def get_run_statistics(ctx: OrgContext, _: Turn, arguments: Period) -> Found:
    """Summarize agent runs of the last days: runs, failures, duration, tokens and cost by agent,
    failures by error code, and the latency and failures of models and tools. Durations include the
    time a run waited for an approval. known_cost_usd leaves out calls without a known price."""
    found = await run_statistics(
        ctx, days=arguments.days, project_id=arguments.project_id, agent_id=arguments.agent_id
    )
    return Found(asdict(found))


@tool(Permission.READ, RunSearch)
async def list_runs(ctx: OrgContext, _: Turn, arguments: RunSearch) -> Found:
    """List agent runs, newest first. A cost of null is unknown, not zero."""
    page = await runs.list_runs(
        ctx,
        PageParams(arguments.limit, 0),
        agent_id=arguments.agent_id,
        project_id=arguments.project_id,
        status=arguments.status,
    )
    fields = ("id", "agent_name", "version", "status", "is_mock", "error_code", "error_message")
    figures = ("iterations", "input_tokens", "output_tokens", "cost_usd")
    return Found(listed(page, *fields, *figures, "created_at", "started_at", "finished_at"))


@tool(Permission.READ, RunId)
async def get_run(ctx: OrgContext, _: Turn, arguments: RunId) -> Found:
    """Read one agent run step by step: every model call and tool call with its duration, tokens,
    cost and error. When output_hidden is true, this person may not see what the run produced."""
    run = await runs.read_run(arguments.run_id, ctx)
    return Found(run.model_dump(mode="json"))


@tool(Permission.READ, WorkflowRunSearch)
async def list_workflow_runs(ctx: OrgContext, _: Turn, arguments: WorkflowRunSearch) -> Found:
    """List workflow runs, newest first."""
    page = await workflow_runs.list_workflow_runs(
        ctx,
        PageParams(arguments.limit, 0),
        workflow_id=arguments.workflow_id,
        project_id=arguments.project_id,
        status=arguments.status,
    )
    fields = ("id", "workflow_name", "version", "status", "is_mock", "error_code", "error_message")
    figures = ("input_tokens", "output_tokens", "cost_usd", "active_ms")
    return Found(listed(page, *fields, *figures, "created_at", "finished_at"))


@tool(Permission.READ, RunId)
async def get_workflow_run(ctx: OrgContext, _: Turn, arguments: RunId) -> Found:
    """Read one workflow run with every attempt of its steps, their durations and errors. When
    output_hidden is true, this person may not see what the run produced."""
    run = await workflow_runs.read_workflow_run(arguments.run_id, ctx)
    return Found(run.model_dump(mode="json"), max_text=1000)


@tool(Permission.READ, NoArguments)
async def get_usage(ctx: OrgContext, _turn: Turn, _: NoArguments) -> Found:
    """Read this month's usage of the whole organization against its limits: runs, tokens and cost,
    by day and for the agents with the most runs."""
    return Found((await usage.read_usage(ctx)).model_dump(mode="json"))
