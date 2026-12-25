"""The versioned workflow graph. Stored as JSON and validated on save and before execution."""

from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, JsonValue, StringConstraints

from agentforge.execution.config import ModelSettings, RetryPolicy, Strict
from agentforge.workflows.expressions import Operation, RuleSet, Template


class NodeType(StrEnum):
    START = "start"
    END = "end"
    AGENT = "agent"
    LLM = "llm"
    TOOL = "tool"
    MCP_TOOL = "mcp_tool"
    RETRIEVER = "retriever"
    CONDITION = "condition"
    ROUTER = "router"
    TRANSFORM = "transform"
    PARALLEL = "parallel"
    JOIN = "join"
    HUMAN_APPROVAL = "human_approval"


# Ids appear in references, so they are limited to what a reference can contain.
NodeId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
FieldName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,39}$")]
Coordinate = Annotated[float, Field(ge=-100_000, le=100_000)]


class Position(Strict):
    x: Coordinate = 0
    y: Coordinate = 0


class InputField(Strict):
    name: FieldName
    type: Literal["text", "number", "boolean"] = "text"
    required: bool = True


class StartConfig(Strict):
    inputs: list[InputField] = Field(default=[], max_length=20)


class EndConfig(Strict):
    output: Template = ""


class AgentNodeConfig(Strict):
    agent_version_id: UUID
    input: Annotated[Template, StringConstraints(min_length=1)]


class LlmNodeConfig(Strict):
    model: ModelSettings
    system_prompt: Template = ""
    prompt: Annotated[Template, StringConstraints(min_length=1)]


class ToolNodeConfig(Strict):
    tool: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    arguments: dict[str, JsonValue] = {}


class McpToolNodeConfig(Strict):
    server_id: UUID
    tool: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    arguments: dict[str, JsonValue] = {}


class RetrieverNodeConfig(Strict):
    knowledge_base_id: UUID
    query: Annotated[Template, StringConstraints(min_length=1)]
    top_k: int = Field(default=5, ge=1, le=50)


class Route(Strict):
    key: NodeId
    when: RuleSet


class RouterConfig(Strict):
    routes: list[Route] = Field(min_length=1, max_length=20)


class TransformField(Strict):
    name: FieldName
    value: Template
    operation: Operation = Operation.KEEP


class TransformConfig(Strict):
    fields: list[TransformField] = Field(min_length=1, max_length=50)


class ApprovalNodeConfig(Strict):
    title: Annotated[Template, StringConstraints(min_length=1, max_length=300)]
    message: Template = ""
    expires_hours: int = Field(default=72, ge=1, le=168)


class NoConfig(Strict):
    pass


class BaseNode(Strict):
    id: NodeId
    type: NodeType
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    position: Position = Position()
    retry: RetryPolicy = RetryPolicy(max_attempts=1)
    timeout_seconds: int = Field(default=120, ge=1, le=900)


class StartNode(BaseNode):
    type: Literal[NodeType.START]
    config: StartConfig = StartConfig()


class EndNode(BaseNode):
    type: Literal[NodeType.END]
    config: EndConfig = EndConfig()


class AgentNode(BaseNode):
    type: Literal[NodeType.AGENT]
    config: AgentNodeConfig


class LlmNode(BaseNode):
    type: Literal[NodeType.LLM]
    config: LlmNodeConfig


class ToolNode(BaseNode):
    type: Literal[NodeType.TOOL]
    config: ToolNodeConfig


class McpToolNode(BaseNode):
    type: Literal[NodeType.MCP_TOOL]
    config: McpToolNodeConfig


class RetrieverNode(BaseNode):
    type: Literal[NodeType.RETRIEVER]
    config: RetrieverNodeConfig


class ConditionNode(BaseNode):
    type: Literal[NodeType.CONDITION]
    config: RuleSet


class RouterNode(BaseNode):
    type: Literal[NodeType.ROUTER]
    config: RouterConfig


class TransformNode(BaseNode):
    type: Literal[NodeType.TRANSFORM]
    config: TransformConfig


class ParallelNode(BaseNode):
    type: Literal[NodeType.PARALLEL]
    config: NoConfig = NoConfig()


class JoinNode(BaseNode):
    type: Literal[NodeType.JOIN]
    config: NoConfig = NoConfig()


class ApprovalNode(BaseNode):
    type: Literal[NodeType.HUMAN_APPROVAL]
    config: ApprovalNodeConfig


Node = Annotated[
    StartNode
    | EndNode
    | AgentNode
    | LlmNode
    | ToolNode
    | McpToolNode
    | RetrieverNode
    | ConditionNode
    | RouterNode
    | TransformNode
    | ParallelNode
    | JoinNode
    | ApprovalNode,
    Field(discriminator="type"),
]


class Edge(Strict):
    id: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    source: NodeId
    target: NodeId
    # The outcome this edge is for: "true", a route key, "approved". None for a single way out.
    branch: Annotated[str, StringConstraints(max_length=40)] | None = None
    # Allows the edge to close a loop, and limits how often one run follows it.
    max_iterations: int | None = Field(default=None, ge=1, le=50)


class WorkflowLimits(Strict):
    timeout_seconds: int = Field(default=600, ge=5, le=900)


MAX_NODES = 100
MAX_EDGES = 300


class WorkflowDefinition(Strict):
    schema_version: Literal[1] = 1
    nodes: list[Node] = Field(max_length=MAX_NODES)
    edges: list[Edge] = Field(max_length=MAX_EDGES)
    limits: WorkflowLimits = WorkflowLimits()


def branches(node: BaseNode) -> tuple[list[str], list[str]]:
    """The outcomes a node can have, as (must be connected, may be connected)."""
    match node:
        case ConditionNode():
            return ["true", "false"], []
        case RouterNode():
            return [*(route.key for route in node.config.routes), "default"], []
        case ApprovalNode():
            return ["approved"], ["rejected"]
        case _:
            return [], []


def output_fields(node: BaseNode) -> frozenset[str]:
    """The fields later nodes can read, as in `nodes.<id>.<field>`."""
    match node:
        case StartNode():
            return frozenset(field.name for field in node.config.inputs)
        case AgentNode():
            return frozenset({"text", "run_id"})
        case LlmNode() | ToolNode() | McpToolNode():
            return frozenset({"text"})
        case RetrieverNode():
            return frozenset({"text", "results"})
        case ConditionNode() | RouterNode():
            return frozenset({"branch", "loop_limit_reached"})
        case TransformNode():
            return frozenset(field.name for field in node.config.fields)
        case ApprovalNode():
            return frozenset({"decision", "comment"})
        case _:
            return frozenset()
