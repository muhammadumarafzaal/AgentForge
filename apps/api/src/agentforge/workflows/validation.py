"""Finds every problem in a workflow graph, each tied to the node or connection that causes it."""

from collections import Counter
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator
from pydantic import BaseModel, Field, JsonValue, TypeAdapter, ValidationError

from agentforge.execution.config import Strict
from agentforge.execution.tools import BUILTIN_TOOLS, ToolError, validate_arguments
from agentforge.gateway.types import ToolSpec
from agentforge.workflows.definition import (
    MAX_EDGES,
    MAX_NODES,
    AgentNode,
    ApprovalNode,
    BaseNode,
    ConditionNode,
    Edge,
    EndNode,
    LlmNode,
    McpToolNode,
    Node,
    NodeType,
    RetrieverNode,
    RouterNode,
    StartNode,
    ToolNode,
    TransformNode,
    WorkflowDefinition,
    WorkflowLimits,
    branches,
    output_fields,
)
from agentforge.workflows.expressions import (
    UNARY,
    ExpressionError,
    RuleSet,
    parse_reference,
    value_references,
)


class Problem(BaseModel):
    code: str
    message: str
    node_id: str | None = None
    edge_id: str | None = None
    # The setting inside the node, for example "config.prompt".
    field: str | None = None


class _Envelope(Strict):
    schema_version: int = Field(default=1, ge=1, le=1)
    nodes: list[JsonValue] = Field(max_length=MAX_NODES)
    edges: list[JsonValue] = Field(max_length=MAX_EDGES)
    limits: WorkflowLimits = WorkflowLimits()


_NODE: TypeAdapter[Node] = TypeAdapter(Node)
_EDGE = TypeAdapter(Edge)
_NODE_TYPES = {t.value for t in NodeType}


@dataclass(frozen=True)
class Graph:
    """What is known about the graph, even when some of its nodes are not valid themselves."""

    types: dict[str, NodeType]
    nodes: dict[str, BaseNode]
    edges: list[Edge]

    @classmethod
    def of(cls, definition: WorkflowDefinition) -> "Graph":
        nodes: dict[str, BaseNode] = {node.id: node for node in definition.nodes}
        return cls({n.id: n.type for n in definition.nodes}, nodes, definition.edges)

    def outgoing(self, node_id: str) -> list[Edge]:
        return [edge for edge in self.edges if edge.source == node_id]

    def incoming(self, node_id: str) -> list[Edge]:
        return [edge for edge in self.edges if edge.target == node_id]

    def successors(self) -> dict[str, list[str]]:
        return {node: [edge.target for edge in self.outgoing(node)] for node in self.types}

    def predecessors(self) -> dict[str, list[str]]:
        return {node: [edge.source for edge in self.incoming(node)] for node in self.types}


def _reach(starts: Collection[str], neighbours: Mapping[str, Sequence[str]]) -> set[str]:
    """Every node that can be reached, including the starting ones."""
    seen, queue = set(starts), list(starts)
    while queue:
        for node in neighbours[queue.pop()]:
            if node not in seen:
                seen.add(node)
                queue.append(node)
    return seen


def _messages(error: ValidationError, *, skip: int = 0) -> Iterator[tuple[str, str]]:
    for item in error.errors(include_url=False):
        message = "This is required." if item["input"] in ("", []) else item["msg"]
        yield ".".join(str(part) for part in item["loc"][skip:]), message


def _read(raw: object) -> tuple[Graph | None, list[Problem]]:
    """Read as much of the graph as possible, so one broken node does not hide the others."""
    try:
        envelope = _Envelope.model_validate(raw)
    except ValidationError as error:
        return None, [
            Problem(code="invalid_definition", message=f"{field}: {message}", field=field)
            for field, message in _messages(error)
        ]
    problems: list[Problem] = []
    graph = Graph({}, {}, [])
    for index, item in enumerate(envelope.nodes):
        fields = item if isinstance(item, dict) else {}
        node_id, kind = fields.get("id"), fields.get("type")
        named = str(node_id)[:40] if isinstance(node_id, str) else None
        if named in graph.types:
            problems.append(
                Problem(code="duplicate_id", message=f"Two nodes are both called {named}.")
            )
            continue
        if named and kind in _NODE_TYPES:
            graph.types[named] = NodeType(kind)
        try:
            node = _NODE.validate_python(item)
            graph.nodes[node.id] = node
        except ValidationError as error:
            for field, message in _messages(error, skip=1):
                where = "" if named else f"Node {index + 1}: "
                problems.append(
                    Problem(
                        code="invalid_config", message=where + message, node_id=named, field=field
                    )
                )
    edge_ids: set[str] = set()
    for index, item in enumerate(envelope.edges):
        try:
            edge = _EDGE.validate_python(item)
        except ValidationError as error:
            edge_id = item.get("id") if isinstance(item, dict) else None
            problems.extend(
                Problem(
                    code="invalid_edge",
                    message=f"Connection {index + 1}: {message}",
                    edge_id=str(edge_id)[:100] if edge_id else None,
                    field=field,
                )
                for field, message in _messages(error)
            )
            continue
        if edge.id in edge_ids:
            problems.append(
                Problem(
                    code="duplicate_id",
                    message="Two connections have the same id.",
                    edge_id=edge.id,
                )
            )
            continue
        edge_ids.add(edge.id)
        if missing := [end for end in (edge.source, edge.target) if end not in graph.types]:
            problems.append(
                Problem(
                    code="dangling_edge",
                    message=f"This connection refers to a node that does not exist: {missing[0]}.",
                    edge_id=edge.id,
                )
            )
            continue
        graph.edges.append(edge)
    return graph, problems


def _check_start_and_ends(graph: Graph) -> Iterator[Problem]:
    starts = [node for node, kind in graph.types.items() if kind is NodeType.START]
    if not starts:
        yield Problem(code="missing_start", message="Add a Start node.")
    for extra in starts[1:]:
        yield Problem(
            code="multiple_starts",
            message="A workflow can have only one Start node.",
            node_id=extra,
        )
    if NodeType.END not in graph.types.values():
        yield Problem(code="missing_end", message="Add an End node.")
    for edge in graph.edges:
        if graph.types[edge.target] is NodeType.START:
            yield Problem(
                code="edge_into_start", message="Nothing can lead into Start.", edge_id=edge.id
            )
        if graph.types[edge.source] is NodeType.END:
            yield Problem(
                code="edge_out_of_end", message="Nothing can follow End.", edge_id=edge.id
            )


def _check_reachability(graph: Graph) -> Iterator[Problem]:
    starts = [node for node, kind in graph.types.items() if kind is NodeType.START]
    ends = [node for node, kind in graph.types.items() if kind is NodeType.END]
    if starts:
        reachable = _reach(starts[:1], graph.successors())
        for node in graph.types:
            if node not in reachable and node not in starts:
                yield Problem(
                    code="unreachable", message="No path from Start leads here.", node_id=node
                )
    if ends:
        finishing = _reach(ends, graph.predecessors())
        for node in graph.types:
            if node not in finishing:
                yield Problem(
                    code="no_path_to_end", message="No path leads from here to End.", node_id=node
                )


def _check_branches(graph: Graph) -> Iterator[Problem]:
    for node_id, node in graph.nodes.items():
        required, optional = branches(node)
        kind = graph.types[node_id]
        taken: Counter[str | None] = Counter()
        for edge in graph.outgoing(node_id):
            taken[edge.branch] += 1
            if required and edge.branch not in (*required, *optional):
                yield Problem(
                    code="unknown_branch",
                    message=f"{node.name} has no outcome called {edge.branch or 'none'}.",
                    edge_id=edge.id,
                )
            elif not required and edge.branch is not None:
                yield Problem(
                    code="unknown_branch",
                    message=f"{node.name} does not choose between outcomes.",
                    edge_id=edge.id,
                )
            elif taken[edge.branch] > 1 and kind is not NodeType.PARALLEL:
                yield Problem(
                    code="ambiguous_edge",
                    message="Only one connection can leave here. "
                    "Use a Parallel node to continue in several directions.",
                    edge_id=edge.id,
                )
        for branch in required:
            if not taken[branch]:
                yield Problem(
                    code="missing_branch",
                    message=f"The outcome {branch!r} is not connected.",
                    node_id=node_id,
                )


def _check_loops(graph: Graph) -> Iterator[Problem]:
    for edge in graph.edges:
        if edge.max_iterations is None:
            continue
        source = graph.nodes.get(edge.source)
        allowed = (
            isinstance(source, ConditionNode)
            or (isinstance(source, RouterNode) and edge.branch != "default")
            or (isinstance(source, ApprovalNode) and edge.branch == "rejected")
        )
        if source is not None and not allowed:
            yield Problem(
                code="invalid_loop",
                message="A repeat limit belongs on an outcome of a Condition, on a Router route "
                "other than default, or on a rejection, so that the run can leave the loop.",
                edge_id=edge.id,
            )
        elif isinstance(source, ConditionNode) and any(
            other.max_iterations for other in graph.outgoing(edge.source) if other.id != edge.id
        ):
            yield Problem(
                code="invalid_loop",
                message="Only one outcome of a Condition can repeat. The other leaves the loop.",
                edge_id=edge.id,
            )

    # Without the limited connections nothing may repeat. An edge back to a node that is still
    # being explored closes a cycle.
    done: set[str] = set()
    for root in graph.types:
        if root in done:
            continue
        active = [root]
        stack = [iter(graph.outgoing(root))]
        while stack:
            edge_or_none = next(stack[-1], None)
            if edge_or_none is None:
                stack.pop()
                done.add(active.pop())
            elif edge_or_none.max_iterations is None:
                if edge_or_none.target in active:
                    yield Problem(
                        code="unbounded_loop",
                        message="This connection closes a loop without a limit. Set a maximum "
                        "number of repeats on the outcome that starts the loop.",
                        edge_id=edge_or_none.id,
                    )
                elif edge_or_none.target not in done:
                    active.append(edge_or_none.target)
                    stack.append(iter(graph.outgoing(edge_or_none.target)))


def _branch_region(graph: Graph, start: str) -> tuple[set[str], set[str]]:
    """The nodes of one parallel branch, and the joins at which it ends.

    Nested parallels are part of the branch, so their joins do not end it.
    """
    region: set[str] = set()
    joins: set[str] = set()
    seen = {(start, 0)}
    queue = [(start, 0)]
    while queue:
        node, depth = queue.pop()
        kind = graph.types[node]
        if kind is NodeType.JOIN:
            if depth == 0:
                joins.add(node)
                continue
            depth -= 1
        region.add(node)
        if kind is NodeType.PARALLEL:
            depth += 1
        for edge in graph.outgoing(node):
            # A valid graph is never deeper than it has parallels; a broken one could be endless.
            step = (edge.target, min(depth, len(graph.types)))
            if step not in seen:
                seen.add(step)
                queue.append(step)
    return region, joins


def parallel_branches(graph: Graph, parallel: str) -> list[tuple[set[str], set[str]]]:
    return [_branch_region(graph, edge.target) for edge in graph.outgoing(parallel)]


def _check_parallels(graph: Graph) -> Iterator[Problem]:
    joined: Counter[str] = Counter()
    for parallel, kind in graph.types.items():
        if kind is not NodeType.PARALLEL:
            continue
        found = parallel_branches(graph, parallel)
        if len(found) < 2:
            yield Problem(
                code="too_few_branches",
                message="Connect at least two branches.",
                node_id=parallel,
            )
        shared = Counter(node for region, _ in found for node in region)
        for (region, joins), edge in zip(found, graph.outgoing(parallel), strict=True):
            if not joins or any(graph.types[node] is NodeType.END for node in region):
                yield Problem(
                    code="branch_never_joins",
                    message="This branch does not always lead to a Join node.",
                    node_id=parallel,
                    edge_id=edge.id,
                )
            elif not region:
                yield Problem(
                    code="empty_branch",
                    message="A branch needs a node between Parallel and Join.",
                    node_id=parallel,
                    edge_id=edge.id,
                )
            inside = region | {parallel}
            for node in sorted(region):
                if any(edge.source not in inside for edge in graph.incoming(node)):
                    yield Problem(
                        code="edge_into_branch",
                        message="A parallel branch can only be entered from its Parallel node.",
                        node_id=node,
                    )
        for node, count in shared.items():
            if count > 1:
                yield Problem(
                    code="branches_overlap",
                    message="Parallel branches can only meet in a Join node.",
                    node_id=node,
                )
        joins = set().union(*(joins for _, joins in found))
        if len(joins) > 1:
            yield Problem(
                code="several_joins",
                message="All branches have to meet in the same Join node.",
                node_id=parallel,
            )
        joined.update(joins)
    for node, kind in graph.types.items():
        if kind is NodeType.JOIN and joined[node] != 1:
            yield Problem(
                code="join_without_parallel",
                message="A Join node ends the branches of exactly one Parallel node.",
                node_id=node,
            )


def _in_template(field: str, value: JsonValue) -> Iterator[tuple[str, str | ExpressionError]]:
    try:
        for reference in value_references(value):
            yield field, reference
    except ExpressionError as error:
        yield field, error


def _in_rules(field: str, rules: RuleSet) -> Iterator[tuple[str, str | ExpressionError]]:
    for index, rule in enumerate(rules.rules):
        yield f"{field}.rules.{index}.left", rule.left
        if rule.operator not in UNARY:
            yield from _in_template(f"{field}.rules.{index}.right", rule.right)


def _references(node: BaseNode) -> Iterator[tuple[str, str | ExpressionError]]:
    """Every reference in a node's settings with its field, or why a template is malformed."""
    templates: dict[str, JsonValue] = {}
    match node:
        case ConditionNode():
            yield from _in_rules("config", node.config)
        case RouterNode():
            for index, route in enumerate(node.config.routes):
                yield from _in_rules(f"config.routes.{index}.when", route.when)
        case TransformNode():
            for index, item in enumerate(node.config.fields):
                templates[f"config.fields.{index}.value"] = item.value
        case EndNode():
            templates = {"config.output": node.config.output}
        case AgentNode():
            templates = {"config.input": node.config.input}
        case LlmNode():
            templates = {
                "config.system_prompt": node.config.system_prompt,
                "config.prompt": node.config.prompt,
            }
        case ToolNode() | McpToolNode():
            templates = {f"config.arguments.{k}": v for k, v in node.config.arguments.items()}
        case RetrieverNode():
            templates = {"config.query": node.config.query}
        case ApprovalNode():
            templates = {"config.title": node.config.title, "config.message": node.config.message}
    for field, template in templates.items():
        yield from _in_template(field, template)


def _check_reference(
    graph: Graph, node_id: str, reference: str | ExpressionError
) -> tuple[str, str] | None:
    """Return the code and message of what is wrong with a reference, if anything."""
    try:
        if isinstance(reference, ExpressionError):
            raise reference
        root, target, *path = parse_reference(reference)
    except ExpressionError as error:
        return "invalid_reference", str(error)
    if root == "input":
        start = next((n for n in graph.nodes.values() if isinstance(n, StartNode)), None)
        if start and target not in output_fields(start):
            return "unknown_reference", f"Start has no input called {target}."
        return None
    if target not in graph.types:
        return "unknown_reference", f"There is no node with the id {target}."
    successors = graph.successors()
    if node_id not in _reach(successors[target], successors):
        return "reference_too_early", f"{target} cannot have run before this node."
    source = graph.nodes.get(target)
    if source and path and path[0] not in output_fields(source):
        return "unknown_reference", f"{target} has no output called {path[0]}."
    # The reviewer sees the exact action, so it has to be known before the review.
    if (
        isinstance(source, ApprovalNode)
        and isinstance(graph.nodes[node_id], ToolNode | McpToolNode | AgentNode)
        and any(edge.source == target for edge in graph.incoming(node_id))
    ):
        return (
            "reference_to_approval",
            "The action a reviewer approves cannot depend on the review itself.",
        )
    return None


def _check_references(graph: Graph) -> Iterator[Problem]:
    for node_id, node in graph.nodes.items():
        for field, reference in _references(node):
            if found := _check_reference(graph, node_id, reference):
                code, message = found
                yield Problem(code=code, message=message, node_id=node_id, field=field)


def _duplicates(names: Sequence[str]) -> list[str]:
    return [name for name, count in Counter(names).items() if count > 1]


def _check_required(
    node_id: str, schema: dict[str, Any], arguments: dict[str, JsonValue]
) -> Iterator[Problem]:
    for name in schema.get("required", []):
        if name not in arguments:
            yield Problem(
                code="invalid_config",
                message=f"The argument {name} is required.",
                node_id=node_id,
                field=f"config.arguments.{name}",
            )


def check_mcp_arguments(node: McpToolNode, spec: ToolSpec) -> list[Problem]:
    """Check what is known before the run. The whole of it is checked again before every call."""
    arguments = node.config.arguments
    problems = list(_check_required(node.id, spec.parameters, arguments))
    if not problems and all(_is_literal(value) for value in arguments.values()):
        try:
            validate_arguments(spec, arguments)
        except ToolError as error:
            problems.append(
                Problem(
                    code="invalid_config",
                    message=str(error),
                    node_id=node.id,
                    field="config.arguments",
                )
            )
    return problems


def _check_tool(node: ToolNode) -> Iterator[Problem]:
    tool = BUILTIN_TOOLS.get(node.config.tool)
    if tool is None:
        yield Problem(
            code="unknown_tool",
            message=f"There is no tool called {node.config.tool}.",
            node_id=node.id,
            field="config.tool",
        )
        return
    schema = tool.spec.parameters
    arguments = node.config.arguments
    yield from _check_required(node.id, schema, arguments)
    for name, value in arguments.items():
        field = f"config.arguments.{name}"
        if name not in schema["properties"]:
            message = f"{node.config.tool} has no argument called {name}."
        elif _is_literal(value) and (
            error := next(
                iter(Draft202012Validator(schema["properties"][name]).iter_errors(value)), None
            )
        ):
            message = error.message[:300]
        else:
            continue
        yield Problem(code="invalid_config", message=message, node_id=node.id, field=field)


def _is_literal(value: JsonValue) -> bool:
    """True when nothing in the value has to be filled in at run time."""
    try:
        return not any(True for _ in value_references(value))
    except ExpressionError:
        return False


def _check_configs(graph: Graph, available: Collection[NodeType]) -> Iterator[Problem]:
    for node_id, kind in graph.types.items():
        if kind not in available:
            yield Problem(
                code="not_available",
                message=f"{kind.value.replace('_', ' ').capitalize()} nodes are not available yet.",
                node_id=node_id,
            )
    for node_id, node in graph.nodes.items():
        names: list[str] = []
        match node:
            case ToolNode():
                yield from _check_tool(node)
            case StartNode():
                names = [field.name for field in node.config.inputs]
            case TransformNode():
                names = [field.name for field in node.config.fields]
            case RouterNode():
                names = [*(route.key for route in node.config.routes), "default"]
        for name in _duplicates(names):
            yield Problem(
                code="duplicate_name",
                message=f"The name {name!r} is used more than once.",
                node_id=node_id,
            )


def validate(
    raw: object, available: Collection[NodeType]
) -> tuple[WorkflowDefinition | None, list[Problem]]:
    """Check a definition without touching the database.

    `available` are the node types that have a handler. The definition is returned only when there
    are no problems.
    """
    graph, problems = _read(raw)
    if graph is None:
        return None, problems
    for check in (
        _check_start_and_ends,
        _check_reachability,
        _check_branches,
        _check_loops,
        _check_parallels,
        _check_references,
    ):
        problems.extend(check(graph))
    problems.extend(_check_configs(graph, available))
    return (None, problems) if problems else (WorkflowDefinition.model_validate(raw), [])
