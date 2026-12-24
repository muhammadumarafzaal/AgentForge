"""Scripted model providers and helpers that execute runs in the test process."""

import asyncio
from uuid import UUID

from agentforge.execution.runner import RunExecutor
from agentforge.gateway.types import (
    Completed,
    Message,
    StopReason,
    TextDelta,
    ToolCall,
    Usage,
)


def says(text: str, usage: Usage = Usage(10, 5)):
    return [TextDelta(text), Completed(Message("assistant", text), StopReason.END, usage)]


def calls(name: str, arguments: dict | None, stop: StopReason = StopReason.TOOL_USE):
    call = ToolCall("call-1", name, arguments)
    return [Completed(Message("assistant", "", (call,)), stop, Usage(10, 5))]


class ScriptedProvider:
    """Plays back one scripted turn per model call and records the requests it receives."""

    def __init__(self, *turns) -> None:
        self.turns = list(turns)
        self.requests = []

    def __call__(self, kind, **_):
        return self

    async def aclose(self) -> None:
        return None

    async def stream(self, request):
        self.requests.append(request)
        turn = self.turns.pop(0) if len(self.turns) > 1 else self.turns[0]
        for step in turn if isinstance(turn, list) else [turn]:
            if isinstance(step, Exception):
                raise step
            if isinstance(step, float):
                await asyncio.sleep(step)
            else:
                yield step


async def start(account, agent, text="Hello", **headers) -> dict:
    response = await account.client.post(
        "/agent-runs", json={"agent_id": agent["id"], "input": text}, headers=headers
    )
    assert response.status_code == 202, response.text
    return response.json()


async def execute(account, agent, provider, text="Hello") -> dict:
    run = await start(account, agent, text)
    await RunExecutor(account.org_id, UUID(run["id"]), provider).execute()
    return (await account.client.get(f"/agent-runs/{run['id']}")).json()
