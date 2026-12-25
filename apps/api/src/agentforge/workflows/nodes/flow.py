"""Nodes that direct the run or reshape data. They have no effects outside of it."""

from typing import Any

from agentforge.workflows.definition import (
    ConditionNode,
    EndNode,
    JoinNode,
    NodeType,
    ParallelNode,
    RouterNode,
    StartNode,
    TransformNode,
)
from agentforge.workflows.expressions import (
    UNARY,
    RuleSet,
    Scope,
    apply_operation,
    holds,
    render_value,
)
from agentforge.workflows.nodes.base import NodeContext, NodeHandler, NodeResult


class StartHandler(NodeHandler[StartNode]):
    type = NodeType.START

    def resolve(self, node: StartNode, scope: Scope) -> dict[str, Any]:
        return scope.input

    async def run(self, ctx: NodeContext, node: StartNode, inputs: dict[str, Any]) -> NodeResult:
        return NodeResult(inputs)


class EndHandler(NodeHandler[EndNode]):
    type = NodeType.END

    def resolve(self, node: EndNode, scope: Scope) -> dict[str, Any]:
        return {"output": render_value(node.config.output, scope)}

    async def run(self, ctx: NodeContext, node: EndNode, inputs: dict[str, Any]) -> NodeResult:
        return NodeResult(inputs)


def _explain(rules: RuleSet, scope: Scope) -> dict[str, Any]:
    """The values a decision was based on, and what it came to."""
    values = []
    for rule in rules.rules:
        value = {
            "reference": rule.left,
            "value": scope.resolve(rule.left),
            "operator": rule.operator,
        }
        if rule.operator not in UNARY:
            value["compared_with"] = render_value(rule.right, scope)
        values.append(value)
    return {"match": rules.match, "rules": values, "holds": holds(rules, scope)}


class ConditionHandler(NodeHandler[ConditionNode]):
    type = NodeType.CONDITION

    def resolve(self, node: ConditionNode, scope: Scope) -> dict[str, Any]:
        return _explain(node.config, scope)

    async def run(
        self, ctx: NodeContext, node: ConditionNode, inputs: dict[str, Any]
    ) -> NodeResult:
        wanted, other = ("true", "false") if inputs["holds"] else ("false", "true")
        limited = wanted in ctx.exhausted
        branch = other if limited else wanted
        return NodeResult({"branch": branch, "loop_limit_reached": limited}, branch)


class RouterHandler(NodeHandler[RouterNode]):
    type = NodeType.ROUTER

    def resolve(self, node: RouterNode, scope: Scope) -> dict[str, Any]:
        """Evaluate the routes in order, up to the first that matches."""
        routes: dict[str, Any] = {}
        for route in node.config.routes:
            routes[route.key] = _explain(route.when, scope)
            if routes[route.key]["holds"]:
                break
        return {"routes": routes}

    async def run(self, ctx: NodeContext, node: RouterNode, inputs: dict[str, Any]) -> NodeResult:
        wanted = next((key for key, r in inputs["routes"].items() if r["holds"]), "default")
        limited = wanted in ctx.exhausted
        branch = "default" if limited else wanted
        return NodeResult({"branch": branch, "loop_limit_reached": limited}, branch)


class TransformHandler(NodeHandler[TransformNode]):
    type = NodeType.TRANSFORM

    def resolve(self, node: TransformNode, scope: Scope) -> dict[str, Any]:
        return {field.name: render_value(field.value, scope) for field in node.config.fields}

    async def run(
        self, ctx: NodeContext, node: TransformNode, inputs: dict[str, Any]
    ) -> NodeResult:
        return NodeResult(
            {
                field.name: apply_operation(field.operation, inputs[field.name])
                for field in node.config.fields
            }
        )


class ParallelHandler(NodeHandler[ParallelNode]):
    type = NodeType.PARALLEL

    async def run(self, ctx: NodeContext, node: ParallelNode, inputs: dict[str, Any]) -> NodeResult:
        return NodeResult({})


class JoinHandler(NodeHandler[JoinNode]):
    """Runs once all branches have arrived. The compiled graph does the waiting."""

    type = NodeType.JOIN

    async def run(self, ctx: NodeContext, node: JoinNode, inputs: dict[str, Any]) -> NodeResult:
        return NodeResult({})
