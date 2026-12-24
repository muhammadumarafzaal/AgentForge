"""Runs the demo MCP server as a separate process, so tests use the real protocol."""

import asyncio
import socket
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from arq.worker import Worker

from agentforge.core.config import get_settings
from agentforge.execution.queue import get_queue
from agentforge.worker import WorkerSettings
from tests.conftest import API_ROOT, Account

DEMO_SERVER = API_ROOT.parent.parent / "examples" / "mcp-demo-server" / "server.py"


@dataclass
class DemoServer:
    port: int
    process: subprocess.Popen

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def url(self) -> str:
        return f"{self.origin}/mcp"

    async def change_definition(self, version: int = 2) -> None:
        async with httpx.AsyncClient() as client:
            response = await client.post(f"{self.origin}/definition", json={"version": version})
            assert response.status_code == 200


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@asynccontextmanager
async def demo_server(*options: str) -> AsyncIterator[DemoServer]:
    port = free_port()
    command = [sys.executable, str(DEMO_SERVER), "--port", str(port), *options]
    process = subprocess.Popen(command)  # noqa: ASYNC220, S603
    server = DemoServer(port, process)
    try:
        async with httpx.AsyncClient() as client, asyncio.timeout(60):
            while True:
                try:
                    await client.get(f"{server.origin}/healthz")
                    break
                except httpx.TransportError:
                    assert process.poll() is None, "The demo server did not start"
                    await asyncio.sleep(0.1)
        yield server
    finally:
        process.kill()
        process.wait()


def allow(monkeypatch, *servers: DemoServer) -> None:
    hosts = ",".join(f"127.0.0.1:{server.port}" for server in servers)
    monkeypatch.setattr(get_settings(), "mcp_allowed_hosts", hosts)


async def run_jobs() -> None:
    """Process everything that the API put on the queue, as the worker does."""
    worker = Worker(
        functions=WorkerSettings.functions, redis_pool=get_queue(), burst=True, poll_delay=0.02
    )
    await worker.async_run()


async def register(account: Account, url: str, name: str = "Demo", **fields) -> dict:
    response = await account.client.post("/mcp-servers", json={"name": name, "url": url} | fields)
    assert response.status_code == 201, response.text
    return response.json()


async def discover(account: Account, server: dict) -> dict:
    response = await account.client.post(f"/mcp-servers/{server['id']}/discover")
    assert response.status_code == 202, response.text
    assert response.json()["checking"] is True
    await run_jobs()
    return (await account.client.get(f"/mcp-servers/{server['id']}")).json()


async def list_tools(account: Account, server: dict) -> dict[str, dict]:
    response = await account.client.get(
        "/mcp-tools", params={"server_id": server["id"], "limit": 100}
    )
    return {tool["name"]: tool for tool in response.json()["items"]}


async def enable(account: Account, tool: dict, policy: str = "allow", **fields) -> dict:
    body = {"enabled": True, "schema_hash": tool["schema_hash"], "policy": policy} | fields
    response = await account.client.patch(f"/mcp-tools/{tool['id']}", json=body)
    assert response.status_code == 200, response.text
    return response.json()
