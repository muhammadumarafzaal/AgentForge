from datetime import timedelta
from typing import Any

from agentforge.execution.actions import describe
from agentforge.execution.tools import ToolError
from agentforge.models import ApprovalKind, ApprovalStatus
from agentforge.workflows.definition import ApprovalNode, NodeType
from agentforge.workflows.expressions import Scope, render
from agentforge.workflows.nodes.base import NodeContext, NodeFailed, NodeHandler, NodeResult


class ApprovalHandler(NodeHandler[ApprovalNode]):
    """Pauses the run until a person decides.

    When the approved path leads straight to a tool or an agent, the reviewer sees that exact
    action, and the engine refuses to run anything else in its place.
    """

    type = NodeType.HUMAN_APPROVAL

    def resolve(self, node: ApprovalNode, scope: Scope) -> dict[str, Any]:
        return {
            "title": render(node.config.title, scope),
            "message": render(node.config.message, scope),
        }

    async def run(self, ctx: NodeContext, node: ApprovalNode, inputs: dict[str, Any]) -> NodeResult:
        try:
            following = await ctx.next_action("approved")
            details: dict[str, Any] = {"message": inputs["message"]}
            if following:
                details["next"] = following.details
            action = describe(inputs["title"], details, following.digest if following else None)
        except ToolError as error:
            raise NodeFailed("action_too_long", str(error)) from None
        approval = await ctx.decision(
            ApprovalKind.WORKFLOW_NODE, action, timedelta(hours=node.config.expires_hours)
        )
        if approval.digest != action.digest:
            raise NodeFailed("approval_mismatch", "The request differs from the one that was made.")
        output = {"decision": approval.status.value, "comment": approval.comment}
        if approval.status is not ApprovalStatus.APPROVED:
            return NodeResult(output, "rejected")
        return NodeResult(output, "approved", following.digest if following else None)
