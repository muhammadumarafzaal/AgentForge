import asyncio
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from agentforge.api.routes.invoke import MAX_BODY_BYTES
from agentforge.core.db import session_scope
from agentforge.core.redis import get_redis
from agentforge.core.security import hash_token
from agentforge.execution.runner import RunExecutor
from agentforge.gateway.types import ErrorKind, ProviderError
from agentforge.models import AgentRun, ApiKey
from tests.conftest import create_agent, default_workspace
from tests.deployment_support import call, call_and_execute, caller, create_key, deploy
from tests.support import ScriptedProvider, calls, says
from tests.workflow_support import decide, guard, pending, resume_agent


async def save_version(account, agent: dict, config: dict, prompt: str) -> dict:
    response = await account.client.post(
        f"/agents/{agent['id']}/versions", json={"config": config | {"system_prompt": prompt}}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def prompt_used(client, account) -> str:
    """Which version answers, seen from the prompt that reaches the model."""
    provider = ScriptedProvider(says("Hi"))
    response = await call_and_execute(client, account, provider)
    assert response.status_code == 200, response.text
    return provider.requests[0].system


async def test_a_deployment_keeps_its_version_until_someone_deploys_or_rolls_back(app, owner):
    agent, config = await create_agent(owner, system_prompt="ONE")
    deployment = await deploy(owner, agent)
    assert (deployment["live"]["number"], deployment["live"]["version"]) == (1, 1)
    client = caller(app, (await create_key(owner))["key"])
    second = await save_version(owner, agent, config, "TWO")
    assert await prompt_used(client, owner) == "ONE"

    url = f"/deployments/{deployment['id']}"
    body = {"version_id": second["id"], "note": "Better prompt"}
    deployed = await owner.client.post(f"{url}/revisions", json=body)
    assert (deployed.json()["live"]["number"], deployed.json()["live"]["version"]) == (2, 2)
    assert await prompt_used(client, owner) == "TWO"
    again = await owner.client.post(f"{url}/revisions", json=body)
    assert again.json()["error"]["code"] == "already_live"

    back = await owner.client.post(f"{url}/rollback", json={"revision": 1})
    live = back.json()["live"]
    assert (live["number"], live["version"], live["rollback_of"]) == (3, 1, 1)
    assert await prompt_used(client, owner) == "ONE"
    assert (await owner.client.post(f"{url}/rollback", json={"revision": 9})).status_code == 404

    history = (await owner.client.get(f"{url}/revisions")).json()
    assert [(r["number"], r["version"]) for r in history["items"]] == [(3, 1), (2, 2), (1, 1)]
    assert history["items"][1]["note"] == "Better prompt"
    assert history["items"][0]["created_by_name"] == "Owner"
    logs = (await owner.client.get(f"/agent-runs?deployment_id={deployment['id']}")).json()
    assert [run["version"] for run in logs["items"]] == [1, 2, 1]
    actions = (await owner.client.get("/organizations/current/audit-logs")).json()["items"]
    assert {"deployment.created", "deployment.version_deployed", "deployment.rolled_back"} <= {
        entry["action"] for entry in actions
    }


async def test_revisions_cannot_be_rewritten(owner):
    agent, _ = await create_agent(owner)
    await deploy(owner, agent)
    async with session_scope(org_id=owner.org_id) as session:
        with pytest.raises(DBAPIError, match="permission denied"):
            await session.execute(text("UPDATE deployment_revisions SET number = 5"))


async def test_concurrent_deploys_take_consecutive_numbers(owner):
    agent, config = await create_agent(owner)
    deployment = await deploy(owner, agent)
    versions = [await save_version(owner, agent, config, f"v{i}") for i in range(3)]
    url = f"/deployments/{deployment['id']}"
    responses = await asyncio.gather(
        *(owner.client.post(f"{url}/revisions", json={"version_id": v["id"]}) for v in versions)
    )
    assert [r.status_code for r in responses] == [201] * 3
    history = (await owner.client.get(f"{url}/revisions")).json()["items"]
    assert [revision["number"] for revision in history] == [4, 3, 2, 1]


async def test_only_a_version_of_the_same_agent_can_go_live(owner, signup):
    agent, _ = await create_agent(owner)
    other, _ = await create_agent(owner, name="Other")
    deployment = await deploy(owner, agent)
    stranger = await signup("Mallory")
    foreign, _ = await create_agent(stranger)
    for version_id in (other["latest_version_id"], foreign["latest_version_id"]):
        response = await owner.client.post(
            f"/deployments/{deployment['id']}/revisions", json={"version_id": version_id}
        )
        assert response.status_code == 404
    taken = await owner.client.post(
        "/deployments", json={"agent_id": other["id"], "name": "X", "slug": "helper"}
    )
    assert taken.json()["error"]["code"] == "slug_taken"
    # Addresses belong to an organization, so another one can use the same.
    await deploy(stranger, foreign)
    for slug in ("Upper", "has space", "-start", "a/b", "ab"):
        body = {"agent_id": agent["id"], "name": "X", "slug": slug}
        assert (await owner.client.post("/deployments", json=body)).status_code == 422


async def test_pausing_stops_calls_and_protects_the_agent_from_archiving(app, owner):
    agent, _ = await create_agent(owner)
    deployment = await deploy(owner, agent)
    client = caller(app, (await create_key(owner))["key"])
    started = (await call(client)).json()
    archive = {"archived": True}
    refused = await owner.client.patch(f"/agents/{agent['id']}", json=archive)
    assert refused.json()["error"]["code"] == "agent_deployed"

    url = f"/deployments/{deployment['id']}"
    paused = await owner.client.patch(url, json={"status": "paused"})
    assert paused.json()["status"] == "paused"
    response = await call(client)
    assert (response.status_code, response.json()["error"]["code"]) == (409, "deployment_paused")
    # What was accepted earlier can still be read.
    assert (await client.get(f"/deployments/helper/runs/{started['id']}")).status_code == 200

    assert (await owner.client.patch(f"/agents/{agent['id']}", json=archive)).status_code == 200
    resumed = await owner.client.patch(url, json={"status": "active"})
    assert resumed.json()["error"]["code"] == "archived"
    await owner.client.patch(f"/agents/{agent['id']}", json={"archived": False})
    assert (await owner.client.patch(url, json={"status": "active"})).status_code == 200
    assert (await call(client)).status_code == 202


async def test_deployments_are_isolated_and_follow_roles(owner, join, signup):
    agent, _ = await create_agent(owner)
    deployment = await deploy(owner, agent)
    key = await create_key(owner)
    url = f"/deployments/{deployment['id']}"
    stranger = await signup("Mallory")
    version = {"version_id": agent["latest_version_id"]}
    for response in (
        await stranger.client.get(url),
        await stranger.client.get(f"{url}/revisions"),
        await stranger.client.patch(url, json={"status": "paused"}),
        await stranger.client.post(f"{url}/revisions", json=version),
        await stranger.client.post(f"{url}/rollback", json={"revision": 1}),
        await stranger.client.delete(f"/api-keys/{key['id']}"),
        await stranger.client.post(
            "/api-keys", json={"name": "x", "deployment_id": deployment["id"]}
        ),
        await stranger.client.post(
            "/deployments", json={"agent_id": agent["id"], "name": "x", "slug": "stolen"}
        ),
    ):
        assert response.status_code == 404, response.text
    assert (await stranger.client.get("/deployments")).json()["total"] == 0
    assert (await stranger.client.get("/api-keys")).json()["total"] == 0

    evaluator, developer = await join(owner, "evaluator"), await join(owner, "developer")
    assert (await evaluator.client.get(url)).status_code == 200
    paused = {"status": "paused"}
    assert (await evaluator.client.patch(url, json=paused)).status_code == 403
    assert (await developer.client.patch(url, json=paused)).status_code == 200
    assert (await developer.client.get("/api-keys")).status_code == 403
    assert (await developer.client.post("/api-keys", json={"name": "x"})).status_code == 403

    workspace = await default_workspace(owner)
    await owner.client.patch(f"/workspaces/{workspace}", json={"restricted": True})
    assert (await developer.client.get(url)).status_code == 404
    assert (await developer.client.get("/deployments")).json()["total"] == 0


async def test_a_key_is_shown_once_and_only_its_hash_is_stored(owner):
    created = await create_key(owner)
    secret = created["key"]
    assert secret.startswith(created["prefix"])
    listed = await owner.client.get("/api-keys")
    assert listed.json()["total"] == 1
    assert secret not in listed.text
    async with session_scope(org_id=owner.org_id) as session:
        row = await session.scalar(select(ApiKey))
        stored = await session.scalar(text("SELECT row_to_json(k)::text FROM api_keys k"))
    assert row.key_hash == hash_token(secret)
    assert secret not in stored
    assert secret not in (await owner.client.get("/organizations/current/audit-logs")).text


async def test_bad_keys_are_refused(app, owner):
    agent, _ = await create_agent(owner)
    await deploy(owner, agent)
    revoked, expired = await create_key(owner), await create_key(owner)
    working = caller(app, revoked["key"])
    assert (await call(working)).status_code == 202
    assert (await owner.client.delete(f"/api-keys/{revoked['id']}")).status_code == 204
    assert (await call(working)).status_code == 401
    async with session_scope(org_id=owner.org_id) as session:
        row = await session.get_one(ApiKey, UUID(expired["id"]))
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()
    response = await call(caller(app, expired["key"]))
    assert response.json()["error"]["message"] == "This API key has expired."
    changed = revoked["key"][:-1] + ("A" if revoked["key"][-1] != "A" else "B")
    for token in (changed, "af_live_", "af_live_" + "x" * 5000, "nonsense", "af_live_\u00e9"):
        client = caller(app, "")
        client.headers = httpx.Headers([(b"authorization", f"Bearer {token}".encode())])
        response = await call(client)
        assert (response.status_code, response.json()["error"]["code"]) == (401, "invalid_api_key")
        assert response.headers["www-authenticate"] == "Bearer"
    past = {"name": "x", "expires_at": "2020-01-01T00:00:00Z"}
    assert (await owner.client.post("/api-keys", json=past)).status_code == 422


async def test_a_session_cannot_call_the_deployment_api(owner):
    agent, _ = await create_agent(owner)
    await deploy(owner, agent)
    assert (await call(owner.client)).status_code == 401


async def test_a_key_never_opens_the_management_api(app, owner):
    agent, _ = await create_agent(owner)
    deployment = await deploy(owner, agent)
    client = caller(app, (await create_key(owner))["key"])
    client.headers["X-Organization-Id"] = str(owner.org_id)
    # Even next to a valid session cookie, the header decides.
    client.cookies = owner.client.cookies
    for method, path in (
        ("GET", "/auth/me"),
        ("GET", "/agents"),
        ("GET", "/agent-runs"),
        ("GET", "/api-keys"),
        ("GET", f"/deployments/{deployment['id']}"),
        ("PATCH", f"/deployments/{deployment['id']}"),
        ("GET", "/usage"),
        ("GET", "/webhooks"),
        ("GET", "/organizations/current/audit-logs"),
    ):
        response = await client.request(method, path, json={} if method == "PATCH" else None)
        assert response.status_code == 401, path


async def test_scopes_and_the_deployment_restriction_of_a_key(app, owner):
    agent, _ = await create_agent(owner)
    deployment = await deploy(owner, agent)
    await deploy(owner, agent, "second")
    restricted = caller(app, (await create_key(owner, deployment_id=deployment["id"]))["key"])
    assert (await call(restricted)).status_code == 202
    assert (await call(restricted, slug="second")).status_code == 404

    invoker = caller(app, (await create_key(owner, scopes=["invoke"]))["key"])
    run = (await call(invoker)).json()
    response = await invoker.get(f"/deployments/helper/runs/{run['id']}")
    assert (response.status_code, response.json()["error"]["code"]) == (403, "insufficient_scope")
    reader = caller(app, (await create_key(owner, scopes=["runs:read"]))["key"])
    assert (await call(reader)).json()["error"]["code"] == "insufficient_scope"
    # A key sees the runs it started itself, and not those of other callers.
    assert (await reader.get(f"/deployments/helper/runs/{run['id']}")).status_code == 404
    assert (await reader.get(f"/deployments/helper/runs/{run['id']}/events")).status_code == 404


async def test_a_key_of_another_organization_reaches_nothing(app, owner, signup):
    agent, _ = await create_agent(owner)
    await deploy(owner, agent, "private")
    mine = caller(app, (await create_key(owner))["key"])
    run = (await call(mine, slug="private")).json()
    stranger = await signup("Mallory")
    foreign_agent, _ = await create_agent(stranger)
    await deploy(stranger, foreign_agent, "helper")
    client = caller(app, (await create_key(stranger))["key"])
    assert (await call(client, slug="private")).status_code == 404
    for slug in ("private", "helper"):
        response = await client.get(f"/deployments/{slug}/runs/{run['id']}")
        assert response.status_code == 404
    async with session_scope(org_id=stranger.org_id) as session:
        assert len(list(await session.scalars(select(ApiKey)))) == 1


async def test_the_key_never_reaches_the_log(app, owner, capsys):
    agent, _ = await create_agent(owner)
    await deploy(owner, agent)
    secret = (await create_key(owner))["key"]
    client = caller(app, secret)
    await call(client)
    await call(client, headers={"X-Request-Id": secret})
    await client.post("/deployments/helper/invoke", json={"input": 5, "key": secret})
    await client.get(f"/deployments/{secret}/runs/x")
    output = capsys.readouterr()
    assert "/api/v1/deployments/helper/invoke" in output.out
    assert secret not in output.out + output.err


async def test_a_synchronous_call_returns_the_answer_without_internals(app, owner):
    agent, _ = await create_agent(owner, tools=["calculator"])
    await deploy(owner, agent)
    client = caller(app, (await create_key(owner))["key"])
    provider = ScriptedProvider(calls("calculator", {"expression": "6*7"}), says("42"))
    response = await call_and_execute(client, owner, provider)
    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["output"], body["error"]) == ("succeeded", "42", None)
    assert body["cost_usd"] == "0.00000000"
    assert (body["deployment"], body["revision"], body["input_tokens"]) == ("helper", 1, 20)
    assert "calculator" not in response.text
    async with session_scope(org_id=owner.org_id) as session:
        run = await session.get_one(AgentRun, UUID(body["id"]))
    # An API key acts for no person, so nothing personal may be used for it.
    assert run.created_by is None
    assert run.api_key_id is not None

    failing = ScriptedProvider(ProviderError(ErrorKind.AUTH, "Bad key sk-proj-abcdef123456"))
    body = (await call_and_execute(client, owner, failing)).json()
    assert (body["status"], body["error"]["code"]) == ("failed", "provider_auth")
    assert "abcdef" not in body["error"]["message"]


async def test_a_call_that_takes_too_long_says_how_to_follow_it(app, owner):
    agent, _ = await create_agent(owner)
    await deploy(owner, agent)
    client = caller(app, (await create_key(owner))["key"])
    response = await call(client, mode="sync", wait_seconds=1)
    run = response.json()
    assert (response.status_code, run["status"]) == (202, "queued")
    location = response.headers["location"].removeprefix("/api/v1")
    assert (await client.get(location)).json()["id"] == run["id"]
    await RunExecutor(owner.org_id, UUID(run["id"]), ScriptedProvider(says("Hi"))).execute()
    assert (await client.get(location)).json()["output"] == "Hi"


async def test_a_run_that_needs_an_approval_does_not_block_the_caller(app, owner, monkeypatch):
    guard(monkeypatch)
    agent, _ = await create_agent(owner, tools=["calculator"])
    await deploy(owner, agent)
    client = caller(app, (await create_key(owner))["key"])
    provider = ScriptedProvider(calls("calculator", {"expression": "1"}), says("Done"))
    async with asyncio.timeout(10):
        response = await call_and_execute(client, owner, provider)
        run = response.json()
        assert (response.status_code, run["status"]) == (202, "waiting_approval")
        stream = await client.get(f"/deployments/helper/runs/{run['id']}/events")
    assert parse_events(stream.text)[-1] == ("approval.requested", {})
    assert "calculator" not in stream.text

    [request] = await pending(owner)
    await decide(owner, request["id"])
    assert (await resume_agent(owner, run["id"], request["id"], provider))["output"] == "Done"
    # The old request does not end a stream that is opened after the decision.
    stream = await client.get(f"/deployments/helper/runs/{run['id']}/events")
    assert parse_events(stream.text)[-1] == ("run.succeeded", {"output": "Done"})


def parse_events(body: str) -> list[tuple[str, dict]]:
    blocks = [b for b in body.replace("\r\n", "\n").split("\n\n") if "event: " in b]
    fields = [dict(line.split(": ", 1) for line in b.splitlines()) for b in blocks]
    return [(f["event"], json.loads(f["data"])) for f in fields]


async def test_streaming_sends_text_and_the_result_but_no_tool_calls(app, owner):
    agent, _ = await create_agent(owner, tools=["calculator"])
    await deploy(owner, agent)
    client = caller(app, (await create_key(owner))["key"])
    provider = ScriptedProvider(calls("calculator", {"expression": "6*7"}), says("42"))
    response = await call_and_execute(client, owner, provider, mode="stream")
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["ratelimit-limit"] == "60"
    received = parse_events(response.text)
    assert [name for name, _ in received] == [
        "run.created",
        "run.started",
        "text.delta",
        "run.succeeded",
    ]
    assert received[-1][1] == {"output": "42"}
    run_id = received[0][1]["id"]
    url = f"/deployments/helper/runs/{run_id}/events"
    ids = [line[4:] for line in response.text.splitlines() if line.startswith("id: ")]
    resumed = await client.get(url, headers={"Last-Event-ID": ids[-2]})
    assert parse_events(resumed.text) == [("run.succeeded", {"output": "42"})]
    await get_redis().delete(f"run:{run_id}:events")
    assert parse_events((await client.get(url)).text) == [("run.succeeded", {"output": "42"})]


async def test_idempotency_belongs_to_the_key(app, owner):
    agent, config = await create_agent(owner)
    deployment = await deploy(owner, agent)
    client = caller(app, (await create_key(owner))["key"])
    header = {"headers": {"Idempotency-Key": "order-1"}}
    responses = await asyncio.gather(*(call(client, **header) for _ in range(5)))
    assert len({r.json()["id"] for r in responses}) == 1
    # A repeated request finds its run even after another version went live.
    second = await save_version(owner, agent, config, "TWO")
    await owner.client.post(
        f"/deployments/{deployment['id']}/revisions", json={"version_id": second["id"]}
    )
    assert (await call(client, **header)).json()["id"] == responses[0].json()["id"]
    different = await call(client, "Something else", **header)
    assert different.status_code == 409
    assert different.json()["error"]["code"] == "idempotency_mismatch"
    other = caller(app, (await create_key(owner))["key"])
    assert (await call(other, **header)).json()["id"] != responses[0].json()["id"]
    assert (await owner.client.get("/agent-runs")).json()["total"] == 2


async def test_rate_limits_of_the_key_and_the_deployment(app, owner):
    agent, _ = await create_agent(owner)
    await deploy(owner, agent, requests_per_minute=3)
    first = caller(app, (await create_key(owner, requests_per_minute=2))["key"])
    response = await call(first)
    assert response.headers["ratelimit-limit"] == "2"
    assert response.headers["ratelimit-remaining"] == "1"
    assert 0 < int(response.headers["ratelimit-reset"]) <= 60
    await call(first)
    refused = await call(first)
    assert (refused.status_code, refused.json()["error"]["code"]) == (429, "rate_limited")
    assert 0 < int(refused.headers["retry-after"]) <= 60
    assert refused.headers["ratelimit-remaining"] == "0"
    second = caller(app, (await create_key(owner))["key"])
    assert (await call(second)).status_code == 202
    assert (await call(second)).headers["ratelimit-limit"] == "3"
    assert (await owner.client.get("/agent-runs")).json()["total"] == 3


async def test_input_limits(app, owner):
    agent, _ = await create_agent(owner)
    await deploy(owner, agent)
    client = caller(app, (await create_key(owner))["key"])
    for body in ({"input": ""}, {"input": "x" * 100_001}, {"input": "x", "wait_seconds": 26}, {}):
        response = await client.post("/deployments/helper/invoke", json=body)
        assert response.status_code == 422, body

    sent = 0

    async def endless():
        nonlocal sent
        while True:
            sent += 1
            yield b"x" * 65_536

    response = await client.post("/deployments/helper/invoke", content=endless())
    assert (response.status_code, response.json()["error"]["code"]) == (413, "payload_too_large")
    assert sent * 65_536 < MAX_BODY_BYTES + 2 * 65_536
