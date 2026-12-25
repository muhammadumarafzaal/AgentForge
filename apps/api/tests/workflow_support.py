"""Builders for workflow definitions and helpers that execute workflow runs in the test process."""

import asyncio
from collections.abc import Awaitable, Callable
from uuid import UUID

from agentforge.execution import toolbox
from agentforge.execution.runner import RunExecutor
from agentforge.execution.toolbox import BoundTool
from agentforge.execution.tools import BUILTIN_TOOLS
from agentforge.workflows.executor import WorkflowExecutor
from agentforge.workflows.nodes import tool as tool_node
from tests.conftest import create_project, create_provider, owner_connection


def node(kind: str, node_id: str | None = None, *, extra: dict | None = None, **config) -> dict:
    return {"id": node_id or kind, "type": kind, "name": node_id or kind, "config": config} | (
        extra or {}
    )


def edge(source: str, target: str, branch: str | None = None, **fields) -> dict:
    name = f"{source}-{branch or ''}-{target}"
    return {"id": name, "source": source, "target": target, "branch": branch} | fields


def start(*names: str, **types: str) -> dict:
    fields = [{"name": name} for name in names]
    fields += [{"name": name, "type": kind} for name, kind in types.items()]
    return node("start", inputs=fields)


def rule(left: str, operator: str, right: str = "") -> dict:
    return {"left": left, "operator": operator, "right": right}


def transform(node_id: str, **fields: str) -> dict:
    return node(
        "transform",
        node_id,
        fields=[{"name": name, "value": value} for name, value in fields.items()],
    )


def tool(node_id: str = "tool", expression: str = "6 * 7", **extra) -> dict:
    arguments = {"expression": expression}
    return node("tool", node_id, extra=extra, tool="calculator", arguments=arguments)


def approval(node_id: str = "approve", **config) -> dict:
    return node("human_approval", node_id, **({"title": "Go on?"} | config))


def graph(nodes: list[dict], edges: list[dict], **limits) -> dict:
    return {"nodes": nodes, "edges": edges} | ({"limits": limits} if limits else {})


def chain(*nodes: dict, output: str = "", **limits) -> dict:
    """A workflow whose nodes run one after the other, ending in an End node."""
    nodes = (*nodes, node("end", output=output))
    ids = [n["id"] for n in nodes]
    edges = [
        edge(a["id"], b, "approved" if a["type"] == "human_approval" else None)
        for a, b in zip(nodes[:-1], ids[1:], strict=True)
    ]
    return graph(list(nodes), edges, **limits)


async def save(account, definition: dict, name: str = "Flow") -> dict:
    projects = (await account.client.get("/projects")).json()["items"]
    project = projects[0] if projects else await create_project(account)
    response = await account.client.post(
        "/workflows", json={"project_id": project["id"], "name": name, "definition": definition}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def begin(account, workflow: dict, run_input: dict | None = None, **headers) -> dict:
    response = await account.client.post(
        "/workflow-runs",
        json={"workflow_id": workflow["id"], "input": run_input or {}},
        headers=headers,
    )
    assert response.status_code == 202, response.text
    return response.json()


async def advance(account, run: dict, *provider) -> dict:
    """Execute a run in this process until it ends or waits, as a worker would."""
    await WorkflowExecutor(account.org_id, UUID(run["id"]), *provider).execute()
    return (await account.client.get(f"/workflow-runs/{run['id']}")).json()


async def execute(account, definition: dict, run_input: dict | None = None, *provider) -> dict:
    run = await begin(account, await save(account, definition), run_input)
    return await advance(account, run, *provider)


async def resume_agent(account, run_id: str, approval_id: str, *provider) -> dict:
    executor = RunExecutor(account.org_id, UUID(run_id), *provider, approval_id=UUID(approval_id))
    await executor.execute()
    return (await account.client.get(f"/agent-runs/{run_id}")).json()


async def pending(account, **filters) -> list[dict]:
    response = await account.client.get("/approvals", params={"status": "pending"} | filters)
    assert response.status_code == 200, response.text
    return response.json()["items"]


async def decide(account, approval_id: str, approved: bool = True, comment: str = ""):
    return await account.client.post(
        f"/approvals/{approval_id}/decision", json={"approved": approved, "comment": comment}
    )


def visited(run: dict) -> list[str]:
    return [e["node_id"] for e in run["node_executions"]]


async def mock_model(account) -> dict:
    existing = (await account.client.get("/providers")).json()
    provider = existing[0] if existing else await create_provider(account)
    return {"primary": {"provider_id": provider["id"], "model": "mock-1"}}


class Crash(BaseException):
    """Ends a worker at once: nothing in the engine may handle it or clean up after it."""


class FakeTool:
    """Stands in for the calculator, records its calls and plays back one outcome per call."""

    def __init__(self, *outcomes, read_only: bool = False, requires_approval: bool = False):
        self.outcomes = list(outcomes) or ["done"]
        self.calls: list[dict] = []
        self.options = {"read_only": read_only, "requires_approval": requires_approval}
        self.spec = BUILTIN_TOOLS["calculator"].spec

    async def _run(self, arguments: dict) -> str:
        self.calls.append(arguments)
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, float):
            await asyncio.sleep(outcome)
            return "late"
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def bound(self, _name: str = "") -> BoundTool:
        return BoundTool(self.spec, self._run, **self.options)

    async def source(self, _session, _context, _config) -> list[BoundTool]:
        return [self.bound()]


def guard(monkeypatch) -> FakeTool:
    """Give workflows and agents a calculator that needs an approval."""
    fake = FakeTool("sent", requires_approval=True)
    monkeypatch.setattr(tool_node, "find_tool", fake.bound)
    monkeypatch.setattr(toolbox, "SOURCES", (fake.source,))
    return fake


async def until(happened: Callable[[], Awaitable[bool]]) -> None:
    async with asyncio.timeout(20):
        while not await happened():  # noqa: ASYNC110
            await asyncio.sleep(0.05)


async def abandon(run: dict) -> None:
    """Let the lease of a crashed worker run out."""
    connection = await owner_connection()
    await connection.execute(
        "UPDATE workflow_runs SET lease_expires_at = now() - interval '1 second' WHERE id = $1",
        UUID(run["id"]),
    )
    await connection.close()
