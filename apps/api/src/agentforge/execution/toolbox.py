"""Resolves the tools an agent version may use. Every kind of tool plugs in as a source."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.execution.config import AgentConfig
from agentforge.execution.graph import RunFailed
from agentforge.execution.tools import BUILTIN_TOOLS, BuiltinTool, validate_arguments
from agentforge.gateway.types import ToolSpec


@dataclass(frozen=True)
class ToolContext:
    org_id: UUID
    project_id: UUID
    run_id: UUID
    # The person the run acts for. None once that account has been deleted.
    user_id: UUID | None


@dataclass(frozen=True)
class BoundTool:
    """A tool resolved for one run. `run` raises ToolError for failures the model may see."""

    spec: ToolSpec
    run: Callable[[dict[str, Any]], Awaitable[str]]
    requires_approval: bool = False
    # A read-only tool may run again after a crash. Anything else could take effect twice.
    read_only: bool = False

    async def __call__(self, arguments: dict[str, Any] | None) -> str:
        return await self.run(validate_arguments(self.spec, arguments))


ToolSource = Callable[[AsyncSession, ToolContext, AgentConfig], Awaitable[list[BoundTool]]]


def bind_builtin(tool: BuiltinTool) -> BoundTool:
    async def run(arguments: dict[str, Any]) -> str:
        return tool.run(arguments)

    return BoundTool(tool.spec, run, read_only=True)


async def builtin_tools(
    _session: AsyncSession, _context: ToolContext, config: AgentConfig
) -> list[BoundTool]:
    return [bind_builtin(BUILTIN_TOOLS[name]) for name in config.tools]


SOURCES: tuple[ToolSource, ...] = (builtin_tools,)


async def load_tools(
    session: AsyncSession, context: ToolContext, config: AgentConfig
) -> dict[str, BoundTool]:
    tools: dict[str, BoundTool] = {}
    for source in SOURCES:
        for tool in await source(session, context, config):
            if tool.spec.name in tools:
                raise RunFailed(
                    "tool_conflict", f"Two attached tools are both named {tool.spec.name!r}."
                )
            tools[tool.spec.name] = tool
    return tools
