from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

from agentforge.core.db import session_scope
from agentforge.execution.actions import Action, tool_action
from agentforge.execution.mcp.calls import offered_tools
from agentforge.execution.mcp.session import ServerFailure, SessionPool
from agentforge.execution.toolbox import BoundTool, bind_builtin
from agentforge.execution.tools import BUILTIN_TOOLS, ToolError
from agentforge.models import ApprovalKind, ApprovalStatus
from agentforge.services.approvals import DEFAULT_EXPIRY
from agentforge.workflows.definition import McpToolNode, NodeType, ToolNode
from agentforge.workflows.expressions import Scope, render_value
from agentforge.workflows.nodes.base import (
    NodeContext,
    NodeFailed,
    NodeHandler,
    NodeResult,
    RunContext,
)


def find_tool(name: str) -> BoundTool:
    return bind_builtin(BUILTIN_TOOLS[name])


class _ToolHandler[N: ToolNode | McpToolNode](NodeHandler[N]):
    acts = True

    def open(self, run: RunContext, node: N) -> AbstractAsyncContextManager[BoundTool]:
        """The tool of the node, as it may be used now. Raises NodeFailed when it may not."""
        raise NotImplementedError

    def resolve(self, node: N, scope: Scope) -> dict[str, Any]:
        return render_value(node.config.arguments, scope)

    async def action(self, run: RunContext, node: N, inputs: dict[str, Any]) -> Action:
        async with self.open(run, node) as tool:
            return tool_action(tool.spec, inputs)

    async def run(self, ctx: NodeContext, node: N, inputs: dict[str, Any]) -> NodeResult:
        async with self.open(ctx.run, node) as tool:
            try:
                if tool.requires_approval and ctx.approved_digest is None:
                    await self._approved(ctx, tool, inputs)
                return NodeResult({"text": await tool(inputs)})
            except ToolError as error:
                # When the connection failed, the tool may still have acted. Repeating the call
                # could then make it take effect twice.
                repeatable = tool.read_only or not isinstance(error, ServerFailure)
                raise NodeFailed("tool_failed", str(error), retryable=repeatable) from None

    async def _approved(self, ctx: NodeContext, tool: BoundTool, inputs: dict[str, Any]) -> None:
        action = tool_action(tool.spec, inputs)
        approval = await ctx.decision(ApprovalKind.TOOL_CALL, action, DEFAULT_EXPIRY)
        if approval.status is not ApprovalStatus.APPROVED:
            raise NodeFailed("approval_rejected", f"The use of {tool.spec.name} was not approved.")
        if approval.digest != action.digest:
            raise NodeFailed("approval_mismatch", "The action differs from the approved one.")


class ToolHandler(_ToolHandler[ToolNode]):
    type = NodeType.TOOL

    @asynccontextmanager
    async def open(self, run: RunContext, node: ToolNode) -> AsyncIterator[BoundTool]:
        yield find_tool(node.config.tool)

    async def repeatable(self, run: RunContext, node: ToolNode) -> bool:
        return find_tool(node.config.tool).read_only


class McpToolHandler(_ToolHandler[McpToolNode]):
    type = NodeType.MCP_TOOL

    @asynccontextmanager
    async def open(self, run: RunContext, node: McpToolNode) -> AsyncIterator[BoundTool]:
        async with SessionPool() as sessions:
            async with session_scope(org_id=run.org_id) as session:
                offered = await offered_tools(
                    session, sessions, run.org_id, run.project_id, [node.config.tool_id]
                )
            if not offered:
                raise NodeFailed(
                    "tool_unavailable",
                    "The tool is disabled, was changed by its server or is not for this project.",
                )
            tool = offered[0]
            yield BoundTool(tool.spec, tool.run, tool.requires_approval)

    async def repeatable(self, run: RunContext, node: McpToolNode) -> bool:
        # A server's claim that its tool only reads is not to be trusted.
        return False
