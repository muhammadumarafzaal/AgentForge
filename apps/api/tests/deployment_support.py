import asyncio
from uuid import UUID

import httpx

from agentforge.execution.runner import RunExecutor
from tests.conftest import Account, make_client


async def deploy(account: Account, agent: dict, slug: str = "helper", **fields) -> dict:
    response = await account.client.post(
        "/deployments",
        json={"agent_id": agent["id"], "name": slug.title(), "slug": slug} | fields,
    )
    assert response.status_code == 201, response.text
    return response.json()


async def deploy_workflow(account: Account, workflow: dict, slug: str = "helper", **fields) -> dict:
    target = {"agent_id": None, "workflow_id": workflow["id"]}
    return await deploy(account, workflow, slug, **target, **fields)


async def create_key(account: Account, **fields) -> dict:
    response = await account.client.post("/api-keys", json={"name": "Backend"} | fields)
    assert response.status_code == 201, response.text
    return response.json()


def caller(app, key: str) -> httpx.AsyncClient:
    """A program that holds nothing but an API key."""
    client = make_client(app)
    del client.headers["X-AgentForge-Client"]
    client.headers["Authorization"] = f"Bearer {key}"
    return client


async def call(
    client: httpx.AsyncClient, text: str | dict = "Hello", slug: str = "helper", **fields
):
    headers = fields.pop("headers", {})
    return await client.post(
        f"/deployments/{slug}/invoke",
        json={"input": text, "mode": "async"} | fields,
        headers=headers,
    )


async def queued_run(account: Account, path: str = "/agent-runs") -> UUID:
    """Wait until a call that is still open has stored its run."""
    async with asyncio.timeout(20):
        while True:
            response = await account.client.get(f"{path}?status=queued")
            if runs := response.json()["items"]:
                return UUID(runs[0]["id"])
            await asyncio.sleep(0.02)


async def call_and_execute(
    client, account, provider, text="Hello", mode="sync", **fields
) -> httpx.Response:
    """Call and wait, while the run is executed in this process with a scripted provider."""
    waiting = asyncio.create_task(call(client, text, mode=mode, **fields))
    await RunExecutor(account.org_id, await queued_run(account), provider).execute()
    return await waiting
