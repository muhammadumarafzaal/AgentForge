import asyncio
import json
import re
from collections.abc import AsyncIterator

from agentforge.gateway.types import (
    Completed,
    Message,
    ModelInfo,
    ModelRequest,
    ProviderKind,
    StopReason,
    StreamEvent,
    TextDelta,
    ToolCall,
    Usage,
)

MOCK_MODEL = "mock-1"
_TOOL_COMMAND = re.compile(r"^/tool\s+(\S+)\s*(\{.*\})?\s*$", re.DOTALL)


class MockProvider:
    """Canned output for trying the platform without a provider key.

    Every reply says that no model was called. `/tool <name> <json>` makes it request a tool, which
    exercises the full tool loop offline. With an output schema the reply is the input itself, so
    sending matching or broken JSON exercises validation.
    """

    kind = ProviderKind.MOCK

    async def aclose(self) -> None:
        return None

    async def list_models(self) -> list[ModelInfo]:
        return [ModelInfo(MOCK_MODEL, "Mock (no model is called)")]

    async def stream(self, request: ModelRequest) -> AsyncIterator[StreamEvent]:
        last = request.messages[-1]
        command = _TOOL_COMMAND.match(last.content) if last.role == "user" else None
        if command:
            try:
                arguments = json.loads(command[2] or "{}")
            except ValueError:
                arguments = None
            call = ToolCall(f"mock_{len(request.messages)}", command[1], arguments)
            yield Completed(
                Message("assistant", "", (call,)), StopReason.TOOL_USE, self._usage(request, "")
            )
            return
        subject = f"Tool {last.tool_name} returned" if last.role == "tool" else "You said"
        reply = f"[Mock response: no model was called] {subject}: {last.content}"
        if request.output_schema:
            reply = last.content
        for word in re.findall(r"\S+\s*", reply):
            yield TextDelta(word)
            await asyncio.sleep(0.01)
        yield Completed(Message("assistant", reply), StopReason.END, self._usage(request, reply))

    @staticmethod
    def _usage(request: ModelRequest, reply: str) -> Usage:
        """Rough word counts, so usage screens have something to show in mock mode."""
        sent = " ".join([request.system, *(m.content for m in request.messages)])
        return Usage(len(sent.split()), len(reply.split()))
