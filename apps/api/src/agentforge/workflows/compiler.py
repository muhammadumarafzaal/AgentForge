"""Turns a workflow definition into a LangGraph state machine."""

import operator
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import START, StateGraph
from langgraph.types import Command

from agentforge.execution.graph import RunFailed
from agentforge.workflows.definition import BaseNode, Edge, NodeType, WorkflowDefinition
from agentforge.workflows.expressions import Scope
from agentforge.workflows.nodes.base import NodeResult
from agentforge.workflows.validation import Graph, parallel_branches


def _merge_arrivals(
    current: dict[str, list[int]], update: dict[str, list[int] | None]
) -> dict[str, list[int]]:
    """Collect the branches that reached a join. None empties the list for the next round."""
    merged = dict(current)
    for join, branches in update.items():
        merged[join] = sorted({*merged.get(join, []), *branches}) if branches is not None else []
    return merged


class WorkflowState(TypedDict):
    input: dict[str, Any]
    # The latest output of each node.
    outputs: Annotated[dict[str, Any], operator.or_]
    visits: Annotated[dict[str, int], operator.or_]
    # How often each limited connection was followed.
    loops: Annotated[dict[str, int], operator.or_]
    arrivals: Annotated[dict[str, list[int]], _merge_arrivals]
    # For a node behind an approval: the digest of the action that was approved.
    approved: Annotated[dict[str, str | None], operator.or_]


@dataclass(frozen=True)
class Visit:
    """One visit of the run to a node. A retry belongs to the same visit."""

    node: BaseNode
    number: int
    scope: Scope
    exhausted: frozenset[str]
    approved_digest: str | None


RunNode = Callable[[Visit], Awaitable[NodeResult]]


def initial_state(run_input: dict[str, Any]) -> WorkflowState:
    return {
        "input": run_input,
        "outputs": {},
        "visits": {},
        "loops": {},
        "arrivals": {},
        "approved": {},
    }


def step_limit(definition: WorkflowDefinition) -> int:
    """An upper bound on steps: every followed loop visits each node at most once more."""
    loops = sum(edge.max_iterations or 0 for edge in definition.edges)
    return (len(definition.nodes) + 1) * (loops + 1)


def _name(node_id: str) -> str:
    # LangGraph does not allow a node to share its name with a state key such as "input".
    return f"node_{node_id}"


def compile_workflow(
    definition: WorkflowDefinition, run_node: RunNode, checkpointer: BaseCheckpointSaver
) -> Any:
    graph = Graph.of(definition)
    # For each join: the branch that every node leading into it belongs to.
    lanes: dict[str, dict[str, int]] = {}
    for parallel, kind in graph.types.items():
        if kind is NodeType.PARALLEL:
            for lane, (region, joins) in enumerate(parallel_branches(graph, parallel)):
                for join in joins:
                    lanes.setdefault(join, {}).update(dict.fromkeys(region, lane))

    def follow(node: BaseNode, branch: str | None, edges: list[Edge]) -> list[Edge]:
        if branch is None:
            return edges
        chosen = [edge for edge in edges if edge.branch == branch]
        if not chosen:
            raise RunFailed("approval_rejected", f"{node.name} was not approved.")
        return chosen

    def step(node: BaseNode) -> Any:
        edges = graph.outgoing(node.id)
        expected = set(lanes.get(node.id, {}).values())

        async def run(state: WorkflowState) -> Command:
            if not expected <= set(state["arrivals"].get(node.id, [])):
                return Command(goto=[])
            loops = state["loops"]
            visit = Visit(
                node,
                state["visits"].get(node.id, 0) + 1,
                Scope(state["input"], state["outputs"]),
                frozenset(
                    edge.branch
                    for edge in edges
                    if edge.branch
                    and edge.max_iterations is not None
                    and loops.get(edge.id, 0) >= edge.max_iterations
                ),
                state["approved"].get(node.id),
            )
            result = await run_node(visit)
            available = [edge for edge in edges if edge.branch not in visit.exhausted]
            taken = follow(node, result.branch, available)
            update: dict[str, dict[str, Any]] = {
                "outputs": {node.id: result.output},
                "visits": {node.id: visit.number},
                "loops": {
                    edge.id: loops.get(edge.id, 0) + 1
                    for edge in taken
                    if edge.max_iterations is not None
                },
                "arrivals": {node.id: None} if expected else {},
                "approved": {node.id: None}
                | {edge.target: result.approved_digest for edge in taken if result.approved_digest},
            }
            for edge in taken:
                if graph.types[edge.target] is NodeType.JOIN:
                    update["arrivals"][edge.target] = [lanes[edge.target][node.id]]
            return Command(update=update, goto=[_name(edge.target) for edge in taken])

        return run

    builder = StateGraph(WorkflowState)
    for node in definition.nodes:
        builder.add_node(_name(node.id), step(node))
        if node.type is NodeType.START:
            builder.add_edge(START, _name(node.id))
    return builder.compile(checkpointer=checkpointer)
