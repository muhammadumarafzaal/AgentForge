"""The node types that can run.

To add one, write its handler in a module here and list it below. Until then the validator reports
nodes of that type as not available.
"""

from typing import Any

from agentforge.workflows.definition import NodeType
from agentforge.workflows.nodes.agent import AgentHandler
from agentforge.workflows.nodes.approval import ApprovalHandler
from agentforge.workflows.nodes.base import NodeHandler
from agentforge.workflows.nodes.flow import (
    ConditionHandler,
    EndHandler,
    JoinHandler,
    ParallelHandler,
    RouterHandler,
    StartHandler,
    TransformHandler,
)
from agentforge.workflows.nodes.llm import LlmHandler
from agentforge.workflows.nodes.retriever import RetrieverHandler
from agentforge.workflows.nodes.tool import McpToolHandler, ToolHandler

HANDLERS: dict[NodeType, NodeHandler[Any]] = {
    handler.type: handler
    for handler in (
        StartHandler(),
        EndHandler(),
        AgentHandler(),
        LlmHandler(),
        ToolHandler(),
        McpToolHandler(),
        RetrieverHandler(),
        ConditionHandler(),
        RouterHandler(),
        TransformHandler(),
        ParallelHandler(),
        JoinHandler(),
        ApprovalHandler(),
    )
}
