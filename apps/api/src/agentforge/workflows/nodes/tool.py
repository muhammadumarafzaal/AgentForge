from typing import Any

from agentforge.execution.actions import Action, tool_action
from agentforge.execution.toolbox import BoundTool, bind_builtin
from agentforge.execution.tools import BUILTIN_TOOLS, ToolError
from agentforge.models import ApprovalKind, ApprovalStatus
from agentforge.services.approvals import DEFAULT_EXPIRY
from agentforge.workflows.definition import NodeType, ToolNode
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


class ToolHandler(NodeHandler[ToolNode]):
    type = NodeType.TOOL
    acts = True

    def resolve(self, node: ToolNode, scope: Scope) -> dict[str, Any]:
        return render_value(node.config.arguments, scope)

    def action(self, node: ToolNode, inputs: dict[str, Any]) -> Action:
        return tool_action(find_tool(node.config.tool).spec, inputs)

    async def repeatable(self, run: RunContext, node: ToolNode) -> bool:
        return find_tool(node.config.tool).read_only

    async def run(self, ctx: NodeContext, node: ToolNode, inputs: dict[str, Any]) -> NodeResult:
        tool = find_tool(node.config.tool)
        try:
            if tool.requires_approval and ctx.approved_digest is None:
                action = self.action(node, inputs)
                approval = await ctx.decision(ApprovalKind.TOOL_CALL, action, DEFAULT_EXPIRY)
                if approval.status is not ApprovalStatus.APPROVED:
                    raise NodeFailed(
                        "approval_rejected", f"The use of {tool.spec.name} was not approved."
                    )
                if approval.digest != action.digest:
                    raise NodeFailed(
                        "approval_mismatch", "The action differs from the approved one."
                    )
            return NodeResult({"text": await tool(inputs)})
        except ToolError as error:
            raise NodeFailed("tool_failed", str(error), retryable=True) from None
