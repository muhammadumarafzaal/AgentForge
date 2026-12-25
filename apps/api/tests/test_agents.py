import asyncio

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from agentforge.core.db import session_scope
from agentforge.gateway.types import CAPABILITIES
from agentforge.models import AgentVersion, ProviderCredential
from tests.conftest import create_agent, create_project, create_provider

SECRET = "sk-proj-super-secret-value-1234"


async def test_provider_key_is_encrypted_and_never_returned(owner):
    provider = await create_provider(owner, kind="openai", api_key=SECRET)
    assert provider["key_last_four"] == "1234"
    listing = await owner.client.get("/providers")
    logs = await owner.client.get("/organizations/current/audit-logs")
    assert SECRET not in listing.text + logs.text
    async with session_scope(org_id=owner.org_id) as session:
        stored = await session.scalar(select(ProviderCredential.encrypted_value))
    assert SECRET.encode() not in stored


@pytest.mark.parametrize("kind", [k for k, c in CAPABILITIES.items() if c.requires_key])
async def test_every_hosted_provider_can_be_connected(owner, kind):
    provider = await create_provider(owner, kind, api_key="test-key-1234")
    assert (provider["kind"], provider["key_last_four"]) == (kind, "1234")


async def test_provider_input_rules(owner, join):
    post = owner.client.post
    missing_key = await post("/providers", json={"name": "A", "kind": "anthropic"})
    assert missing_key.json()["error"]["code"] == "api_key_required"
    internal = await post(
        "/providers", json={"name": "B", "kind": "ollama", "base_url": "http://10.0.0.1:80"}
    )
    assert internal.json()["error"]["code"] == "base_url_not_allowed"
    developer = await join(owner, "developer")
    denied = await developer.client.post("/providers", json={"name": "C", "kind": "mock"})
    assert denied.status_code == 403


async def test_versions_are_numbered_and_immutable(owner):
    agent, config = await create_agent(owner)
    url = f"/agents/{agent['id']}/versions"
    bodies = [{"config": config | {"system_prompt": f"v{n}"}} for n in range(4)]
    saved = await asyncio.gather(*(owner.client.post(url, json=body) for body in bodies))
    assert sorted(r.json()["number"] for r in saved) == [2, 3, 4, 5]
    first = (await owner.client.get(f"/agent-versions/{agent['latest_version_id']}")).json()
    assert first["number"] == 1
    assert first["config"]["system_prompt"] == config["system_prompt"]
    async with session_scope(org_id=owner.org_id) as session:
        assert await session.scalar(select(func.count()).select_from(AgentVersion)) == 5
        with pytest.raises(DBAPIError, match="permission denied"):
            await session.execute(text("UPDATE agent_versions SET number = 99"))


async def test_config_is_validated_on_save(owner):
    agent, config = await create_agent(owner)
    url = f"/agents/{agent['id']}/versions"

    async def save(**changes):
        response = await owner.client.post(url, json={"config": config | changes})
        assert response.status_code == 422
        return response.json()["error"]

    assert "Unknown tools" in (await save(tools=["shell"]))["details"][0]["message"]
    assert (await save(limits={"max_iterations": 1000}))["code"] == "validation_error"
    unknown = config["model"] | {"primary": config["model"]["primary"] | {"model": "nope"}}
    assert (await save(model=unknown))["code"] == "unknown_model"


async def test_unsupported_model_setting_is_rejected(owner):
    provider = await create_provider(owner, kind="anthropic", api_key=SECRET)
    await owner.client.post(
        "/models", json={"provider_id": provider["id"], "model": "claude-opus-5-6"}
    )
    project = await create_project(owner)
    model = {"primary": {"provider_id": provider["id"], "model": "claude-opus-5-6"}}
    body = {"project_id": project["id"], "name": "A", "config": {"model": model}}
    body["config"]["model"] = model | {"temperature": 0.5}
    rejected = await owner.client.post("/agents", json=body)
    assert rejected.json()["error"]["code"] == "unsupported_setting"
    body["config"]["model"] = model | {"effort": "high"}
    assert (await owner.client.post("/agents", json=body)).status_code == 201


async def test_agents_are_isolated_and_role_restricted(owner, join, signup):
    agent, config = await create_agent(owner)
    outsider, viewer = await signup("Mallory"), await join(owner, "viewer")
    url = f"/agents/{agent['id']}"
    for path in (url, f"{url}/versions", f"/agent-versions/{agent['latest_version_id']}"):
        assert (await outsider.client.get(path)).status_code == 404
    run = {"agent_id": agent["id"], "input": "hi"}
    assert (await outsider.client.post("/agent-runs", json=run)).status_code == 404
    assert (await viewer.client.get(url)).status_code == 200
    for denied in (
        await viewer.client.patch(url, json={"name": "x"}),
        await viewer.client.post(f"{url}/versions", json={"config": config}),
        await viewer.client.post("/agent-runs", json=run),
    ):
        assert denied.status_code == 403


async def test_a_config_cannot_use_another_organizations_provider(owner, signup):
    _, config = await create_agent(owner)
    outsider = await signup("Mallory")
    project = await create_project(outsider)
    response = await outsider.client.post(
        "/agents", json={"project_id": project["id"], "name": "Theft", "config": config}
    )
    assert response.json()["error"]["code"] == "unknown_model"
