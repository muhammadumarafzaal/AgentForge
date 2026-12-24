"""The agent loop as a LangGraph state machine: call the model, run its tools, repeat."""

import operator
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph

from agentforge.execution.actions import Action
from agentforge.execution.config import AgentConfig
from agentforge.gateway.types import Completed, Message, StopReason, ToolCall, ToolSpec


class RunFailed(Exception):
    """An expected failure with a code and a message that is safe to show to the user."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ApprovalRequired(Exception):
    """Raised instead of running a tool that needs a person's approval first."""

    def __init__(self, call: ToolCall, action: Action) -> None:
        super().__init__(action.title)
        self.call = call
        self.action = action


class AgentState(TypedDict):
    messages: Annotated[list[Message], operator.add]
    iterations: Annotated[int, operator.add]
    total_tokens: Annotated[int, operator.add]
    stop_reason: StopReason | None


class Paused(Exception):
    """The run cannot go on without a decision. `state` is where it continues afterwards."""

    def __init__(self, state: AgentState, needed: ApprovalRequired) -> None:
        super().__init__(needed.action.title)
        self.state = state
        self.needed = needed


def pending_calls(messages: list[Message]) -> list[ToolCall]:
    """The calls of the last model turn that have no result yet."""
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].role == "assistant":
            answered = len(messages) - index - 1
            return list(messages[index].tool_calls[answered:])
    return []


ModelCall = Callable[[list[Message], list[ToolSpec]], Awaitable[Completed]]
ToolRun = Callable[[ToolCall, int], Awaitable[Message]]


def build_agent_graph(
    config: AgentConfig, tools: list[ToolSpec], call_model: ModelCall, run_tool: ToolRun
) -> Any:
    limits = config.limits

    async def model_node(state: AgentState) -> dict[str, Any]:
        if state["iterations"] >= limits.max_iterations:
            raise RunFailed(
                "iteration_limit", f"The agent reached its limit of {limits.max_iterations} steps."
            )
        if state["total_tokens"] >= limits.max_total_tokens:
            raise RunFailed(
                "token_limit", f"The agent reached its limit of {limits.max_total_tokens} tokens."
            )
        completed = await call_model(state["messages"], tools)
        return {
            "messages": [completed.message],
            "iterations": 1,
            "total_tokens": completed.usage.input_tokens + completed.usage.output_tokens,
            "stop_reason": completed.stop_reason,
        }

    async def tools_node(state: AgentState) -> dict[str, Any]:
        # Sequential: tool effects then happen in the order the model asked for.
        results: list[Message] = []
        for call in pending_calls(state["messages"]):
            try:
                results.append(await run_tool(call, state["iterations"]))
            except ApprovalRequired as needed:
                messages = [*state["messages"], *results]
                raise Paused({**state, "messages": messages}, needed) from None
        return {"messages": results}

    def after_model(state: AgentState) -> Literal["tools", "__end__"]:
        if state["stop_reason"] is StopReason.MAX_TOKENS:
            # Tool arguments may be cut off here, so they are never executed.
            raise RunFailed(
                "output_limit", "The model reached its output token limit before finishing."
            )
        return "tools" if state["messages"][-1].tool_calls else "__end__"

    graph = StateGraph(AgentState)
    graph.add_node("model", model_node)
    graph.add_node("tools", tools_node)
    # A run that continues after an approval starts with the calls that are still open.
    graph.add_conditional_edges(
        START,
        lambda state: "tools" if pending_calls(state["messages"]) else "model",
        ["tools", "model"],
    )
    graph.add_conditional_edges("model", after_model, {"tools": "tools", "__end__": END})
    graph.add_edge("tools", "model")
    return graph.compile()
