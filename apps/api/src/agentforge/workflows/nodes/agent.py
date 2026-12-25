import asyncio
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select

from agentforge.core.db import session_scope
from agentforge.execution import events
from agentforge.execution.actions import Action, describe
from agentforge.execution.config import AgentConfig
from agentforge.execution.runner import RunExecutor
from agentforge.execution.toolbox import ToolContext, load_tools
from agentforge.models import (
    TERMINAL_STATUSES,
    AgentRun,
    AgentVersion,
    RunStatus,
    ToolExecution,
)
from agentforge.workflows.definition import AgentNode, NodeType
from agentforge.workflows.expressions import Scope, render
from agentforge.workflows.nodes.base import (
    NodeContext,
    NodeFailed,
    NodeHandler,
    NodeResult,
    NodeWaiting,
    RunContext,
)


class AgentHandler(NodeHandler[AgentNode]):
    """Runs a pinned agent version as an ordinary agent run that belongs to this node."""

    type = NodeType.AGENT
    acts = True

    def resolve(self, node: AgentNode, scope: Scope) -> dict[str, Any]:
        return {"input": render(node.config.input, scope)}

    async def action(self, run: RunContext, node: AgentNode, inputs: dict[str, Any]) -> Action:
        version = str(node.config.agent_version_id)
        details = {"agent": node.name, "agent_version_id": version, "input": inputs["input"]}
        return describe(f"Run the agent {node.name}", details)

    async def repeatable(self, run: RunContext, node: AgentNode) -> bool:
        async with session_scope(org_id=run.org_id) as session:
            version = await session.get_one(AgentVersion, node.config.agent_version_id)
            context = ToolContext(
                run.org_id, run.project_id, run.run_id, run.user_id, version.agent_id
            )
            config = AgentConfig.model_validate(version.config)
            tools = await load_tools(session, context, config)
        return all(tool.read_only for tool in tools.values())

    async def run(self, ctx: NodeContext, node: AgentNode, inputs: dict[str, Any]) -> NodeResult:
        if not inputs["input"].strip():
            raise NodeFailed("empty_input", "There is no input for the agent.")
        run_id = await self._started(ctx) or await self._start(ctx, node, inputs["input"])
        async with session_scope(org_id=ctx.run.org_id) as session:
            run = await session.get_one(AgentRun, run_id)
            used_tools = await session.scalar(
                select(func.count(ToolExecution.id)).where(ToolExecution.run_id == run_id)
            )
        if run.status not in TERMINAL_STATUSES:
            raise NodeWaiting
        if run.status is RunStatus.SUCCEEDED:
            return NodeResult({"text": run.output or "", "run_id": str(run_id)})
        raise NodeFailed(
            run.error_code or "agent_cancelled",
            run.error_message or "The agent run was cancelled.",
            # Another attempt would repeat every tool call of this one.
            retryable=run.status is RunStatus.FAILED
            and (not used_tools or await self.repeatable(ctx.run, node)),
        )

    async def _started(self, ctx: NodeContext) -> UUID | None:
        """The run this attempt already started before it had to wait."""
        async with session_scope(org_id=ctx.run.org_id) as session:
            return await session.scalar(
                select(AgentRun.id).where(AgentRun.node_execution_id == ctx.execution_id)
            )

    async def _start(self, ctx: NodeContext, node: AgentNode, text: str) -> UUID:
        run_id = uuid4()
        async with session_scope(org_id=ctx.run.org_id) as session:
            version = await session.get_one(AgentVersion, node.config.agent_version_id)
            session.add(
                AgentRun(
                    id=run_id,
                    organization_id=ctx.run.org_id,
                    project_id=ctx.run.project_id,
                    agent_id=version.agent_id,
                    agent_version_id=version.id,
                    node_execution_id=ctx.execution_id,
                    trace_id=uuid4().hex,
                    status=RunStatus.QUEUED,
                    input=text,
                    created_by=ctx.run.user_id,
                )
            )
            await session.commit()
        executor = RunExecutor(ctx.run.org_id, run_id, ctx.provider_factory)
        task = asyncio.create_task(executor.execute())
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            # Let the agent run stop on its own terms, so that it records why and what it used.
            await events.request_cancel(run_id)
            await asyncio.shield(task)
            raise
        return run_id
