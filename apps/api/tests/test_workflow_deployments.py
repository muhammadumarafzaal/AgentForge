"""Workflows behind the public API: what callers can do, and what they never see."""

import asyncio
import json
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentforge.core.redis import get_redis
from agentforge.execution import queue
from tests.conftest import create_agent, owner_connection
from tests.deployment_support import (
    call,
    caller,
    create_key,
    deploy,
    deploy_workflow,
    queued_run,
)
from tests.support import ScriptedProvider, calls, says
from tests.test_deployments import parse_events
from tests.test_knowledge import SECRET, add, create_base
from tests.test_usage import set_limits
from tests.workflow_support import (
    advance,
    approval,
    begin,
    chain,
    decide,
    guard,
    mock_model,
    node,
    pending,
    resume_agent,
    save,
    start,
    tool,
    transform,
)

ECHO = chain(
    start("q", count="number"),
    transform("secret_step", text="V1 {{ input.q }}"),
    output="{{ nodes.secret_step }}",
)


async def new_version(account, workflow: dict, definition: dict) -> dict:
    response = await account.client.post(
        f"/workflows/{workflow['id']}/versions", json={"definition": definition}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def call_and_advance(client, account, run_input: dict, *provider, mode="sync", **fields):
    """Call and wait, while the run is executed in this process as a worker would."""
    waiting = asyncio.create_task(call(client, run_input, mode=mode, **fields))
    run_id = await queued_run(account, "/workflow-runs")
    await advance(account, {"id": str(run_id)}, *provider)
    return await waiting


@pytest.fixture
async def client(app, owner):
    return caller(app, (await create_key(owner))["key"])


async def test_a_call_returns_the_result_without_naming_steps(owner, client):
    workflow = await save(owner, ECHO)
    deployment = await deploy_workflow(owner, workflow)
    assert (deployment["workflow_id"], deployment["agent_id"]) == (workflow["id"], None)
    assert (deployment["target_name"], deployment["live"]["version"]) == ("Flow", 1)

    response = await call_and_advance(client, owner, {"q": "hello", "count": 2})
    run = response.json()
    assert (response.status_code, run["status"]) == (200, "succeeded"), run
    assert (run["output"], run["revision"], run["error"]) == ({"text": "V1 hello"}, 1, None)
    assert "node" not in response.text
    assert "secret_step" not in response.text
    assert (await client.get(f"/deployments/helper/runs/{run['id']}")).json() == run

    # Inside the platform the run is linked to its deployment, and belongs to no person.
    listed = (await owner.client.get(f"/workflow-runs?deployment_id={deployment['id']}")).json()
    assert [(r["id"], r["deployment_id"]) for r in listed["items"]] == [
        (run["id"], deployment["id"])
    ]
    others = await owner.client.get(f"/workflow-runs?deployment_id={uuid4()}")
    assert others.json()["total"] == 0


async def test_the_deployed_version_runs_until_someone_deploys_or_rolls_back(owner, client):
    workflow = await save(owner, ECHO)
    deployment = await deploy_workflow(owner, workflow)
    url = f"/deployments/{deployment['id']}"

    async def answer() -> str:
        response = await call_and_advance(client, owner, {"q": "x", "count": 1})
        return response.json()["output"]["text"]

    second = await new_version(owner, workflow, json.loads(json.dumps(ECHO).replace("V1", "V2")))
    assert await answer() == "V1 x"
    live = await owner.client.post(f"{url}/revisions", json={"version_id": second["id"]})
    assert live.json()["live"]["version_id"] == second["id"]
    assert await answer() == "V2 x"
    again = await owner.client.post(f"{url}/revisions", json={"version_id": second["id"]})
    assert again.json()["error"]["code"] == "already_live"
    back = await owner.client.post(f"{url}/rollback", json={"revision": 1})
    assert (back.json()["live"]["version"], back.json()["live"]["rollback_of"]) == (1, 1)
    assert await answer() == "V1 x"
    revisions = (await owner.client.get(f"{url}/revisions")).json()["items"]
    assert [(r["number"], r["version"]) for r in revisions] == [(3, 1), (2, 2), (1, 1)]


async def test_a_deployment_never_changes_what_it_runs(owner, signup):
    workflow, other = await save(owner, ECHO), await save(owner, ECHO, "Other")
    agent, _ = await create_agent(owner)
    flow = await deploy_workflow(owner, workflow)
    helper = await deploy(owner, agent, "agent")
    foreign = await save(await signup("Stranger"), ECHO)
    for deployment, version in (
        (flow, agent["latest_version_id"]),
        (flow, other["latest_version_id"]),
        (flow, foreign["latest_version_id"]),
        (helper, workflow["latest_version_id"]),
    ):
        url = f"/deployments/{deployment['id']}/revisions"
        response = await owner.client.post(url, json={"version_id": version})
        assert response.status_code == 404, response.text

    base = {"name": "New", "slug": "new"}
    both = base | {"agent_id": agent["id"], "workflow_id": workflow["id"]}
    for body in (base, both):
        assert (await owner.client.post("/deployments", json=body)).status_code == 422
    body = base | {"workflow_id": foreign["id"]}
    assert (await owner.client.post("/deployments", json=body)).status_code == 404

    found = await owner.client.get(f"/deployments?workflow_id={workflow['id']}")
    assert [d["id"] for d in found.json()["items"]] == [flow["id"]]


async def test_the_database_refuses_a_deployment_of_two_things_or_of_another_tenant(owner, signup):
    workflow, agent = await save(owner, ECHO), (await create_agent(owner))[0]
    flow = await deploy_workflow(owner, workflow)
    foreign = await save(await signup("Stranger"), ECHO)
    connection = await owner_connection()
    try:
        for change, value, error in (
            ("deployments SET agent_id", agent["id"], asyncpg.CheckViolationError),
            ("deployments SET workflow_id", None, asyncpg.CheckViolationError),
            ("deployments SET workflow_id", foreign["id"], asyncpg.ForeignKeyViolationError),
        ):
            with pytest.raises(error):
                await connection.execute(
                    f"UPDATE {change} = $1 WHERE id = $2",
                    UUID(value) if value else None,
                    UUID(flow["id"]),
                )
        for change, value, error in (
            ("agent_version_id", agent["latest_version_id"], asyncpg.CheckViolationError),
            ("workflow_version_id", foreign["latest_version_id"], asyncpg.ForeignKeyViolationError),
        ):
            with pytest.raises(error):
                await connection.execute(
                    f"UPDATE deployment_revisions SET {change} = $1 WHERE deployment_id = $2",  # noqa: S608
                    UUID(value),
                    UUID(flow["id"]),
                )
    finally:
        await connection.close()


async def test_workflow_deployments_follow_roles(owner, join):
    workflow = await save(owner, ECHO)
    deployment = await deploy_workflow(owner, workflow)
    body = {"workflow_id": workflow["id"], "name": "X", "slug": "other"}
    for role, status in (("developer", 201), ("evaluator", 403), ("viewer", 403)):
        member = await join(owner, role)
        response = await member.client.post("/deployments", json=body)
        assert response.status_code == status, (role, response.text)
        assert (await member.client.get(f"/deployments/{deployment['id']}")).status_code == 200


async def test_the_input_has_to_fit_what_is_deployed(owner, client):
    await deploy_workflow(owner, await save(owner, ECHO))
    agent, _ = await create_agent(owner)
    await deploy(owner, agent, "agent")

    async def refused(sent, slug="helper") -> str:
        response = await call(client, sent, slug)
        assert response.status_code == 422, response.text
        error = response.json()["error"]
        assert error["code"] == "invalid_input"
        return error["message"]

    assert "has to be a JSON object" in await refused("hello")
    assert "has to be text" in await refused({"q": "hello"}, "agent")
    assert "no input called extra" in await refused({"q": "x", "count": 1, "extra": 1})
    assert "q is required" in await refused({"count": 1})
    assert "count is not a valid number" in await refused({"q": "x", "count": "many"})
    # JSON as Python reads it allows these, but the database does not.
    for number in ("NaN", "1e999"):
        content = f'{{"mode": "async", "input": {{"q": "x", "count": {number}}}}}'
        response = await client.post(
            "/deployments/helper/invoke",
            content=content,
            headers={"Content-Type": "application/json"},
        )
        assert (response.status_code, response.json()["error"]["code"]) == (422, "invalid_input")
    for other in ([1], None, 5):
        assert (await call(client, other)).status_code == 422
    assert (await owner.client.get("/workflow-runs")).json()["total"] == 0


async def test_a_failure_does_not_describe_the_workflow(owner, client):
    flow = chain(start(), tool("secret_step", "1 / 0"))
    await deploy_workflow(owner, await save(owner, flow))
    response = await call_and_advance(client, owner, {}, mode="stream")
    name, data = parse_events(response.text)[-1]
    assert name == "run.failed"
    assert data == {"error_code": "tool_failed", "error_message": "The workflow failed."}
    run_id = parse_events(response.text)[0][1]["id"]
    for text in (
        response.text,
        (await client.get(f"/deployments/helper/runs/{run_id}")).text,
        (await client.get(f"/deployments/helper/runs/{run_id}/events")).text,
    ):
        assert "The workflow failed." in text
        assert "secret_step" not in text
    internal = (await owner.client.get(f"/workflow-runs/{run_id}")).json()
    assert "secret_step" in internal["error_message"]


async def test_streaming_shows_only_the_start_and_the_result(owner, client):
    flow = chain(
        start("q"),
        transform("secret_step", text="{{ input.q }}"),
        node("llm", model=await mock_model(owner), prompt="Private prompt"),
        output="{{ nodes.llm.text }}",
    )
    await deploy_workflow(owner, await save(owner, flow))
    response = await call_and_advance(
        client, owner, {"q": "x"}, ScriptedProvider(says("42")), mode="stream"
    )
    received = parse_events(response.text)
    assert [name for name, _ in received] == ["run.created", "run.started", "run.succeeded"]
    assert received[-1][1] == {"output": "42"}
    assert "secret_step" not in response.text
    url = f"/deployments/helper/runs/{received[0][1]['id']}/events"
    ids = [line[4:] for line in response.text.splitlines() if line.startswith("id: ")]
    resumed = await client.get(url, headers={"Last-Event-ID": ids[0]})
    assert parse_events(resumed.text) == [("run.succeeded", {"output": "42"})]
    await get_redis().delete(f"run:{received[0][1]['id']}:events")
    assert parse_events((await client.get(url)).text) == [("run.succeeded", {"output": "42"})]


@pytest.mark.parametrize("mode", ["sync", "stream"])
async def test_a_workflow_that_waits_for_a_person_does_not_block_the_caller(owner, client, mode):
    flow = chain(start("q"), approval(title="Pay {{ input.q }}?"), output="done")
    await deploy_workflow(owner, await save(owner, flow))
    async with asyncio.timeout(15):
        response = await call_and_advance(client, owner, {"q": "Private"}, mode=mode)
    if mode == "sync":
        assert (response.status_code, response.json()["status"]) == (202, "waiting_approval")
        run_id = response.json()["id"]
        assert response.headers["location"].endswith(run_id)
    else:
        received = parse_events(response.text)
        assert [name for name, _ in received] == [
            "run.created",
            "run.started",
            "approval.requested",
        ]
        assert received[-1][1] == {}
        run_id = received[0][1]["id"]
    assert "Private" not in response.text

    [request] = await pending(owner)
    assert request["requested_by"] is None
    # An API key can never decide.
    decision = f"/approvals/{request['id']}/decision"
    assert (await client.post(decision, json={"approved": True})).status_code == 401
    assert (await decide(owner, request["id"])).status_code == 200
    await advance(owner, {"id": run_id})
    async with asyncio.timeout(15):
        events = await client.get(f"/deployments/helper/runs/{run_id}/events")
    # The old request does not end a stream that is opened after the decision.
    assert [name for name, _ in parse_events(events.text)] == [
        "run.started",
        "approval.requested",
        "run.succeeded",
    ]
    assert (await client.get(f"/deployments/helper/runs/{run_id}")).json()["output"] == "done"


async def test_an_agent_step_that_needs_an_approval_works_the_same(owner, client, monkeypatch):
    guarded = guard(monkeypatch)
    agent, _ = await create_agent(owner, tools=["calculator"])
    step = node("agent", agent_version_id=agent["latest_version_id"], input="Go")
    flow = chain(start(), step, output="{{ nodes.agent.text }}")
    await deploy_workflow(owner, await save(owner, flow))
    provider = ScriptedProvider(calls("calculator", {"expression": "1"}), says("All done"))
    async with asyncio.timeout(15):
        response = await call_and_advance(client, owner, {}, provider)
    run = response.json()
    assert (response.status_code, run["status"], guarded.calls) == (202, "waiting_approval", [])
    [request] = await pending(owner)
    await decide(owner, request["id"])
    await resume_agent(owner, request["agent_run_id"], request["id"], provider)
    await advance(owner, run, provider)
    done = (await client.get(f"/deployments/helper/runs/{run['id']}")).json()
    assert (done["status"], done["output"], len(guarded.calls)) == ("succeeded", "All done", 1)


async def test_idempotency_belongs_to_the_key_and_survives_a_new_version(app, owner, client):
    workflow = await save(owner, ECHO)
    deployment = await deploy_workflow(owner, workflow)
    header = {"headers": {"Idempotency-Key": "order-1"}}
    order = {"q": "x", "count": 1}
    responses = await asyncio.gather(*(call(client, order, **header) for _ in range(5)))
    assert len({r.json()["id"] for r in responses}) == 1
    first = responses[0].json()["id"]

    # The new version needs another field, but the request was accepted by the old one.
    changed = chain(start("other"), output="{{ input.other }}")
    second = await new_version(owner, workflow, changed)
    url = f"/deployments/{deployment['id']}"
    await owner.client.post(f"{url}/revisions", json={"version_id": second["id"]})
    assert (await call(client, order, **header)).json()["id"] == first
    for different in (order | {"count": 2}, {"other": "x"}):
        response = await call(client, different, **header)
        assert response.json()["error"]["code"] == "idempotency_mismatch"

    await owner.client.post(f"{url}/rollback", json={"revision": 1})
    other = caller(app, (await create_key(owner))["key"])
    assert (await call(other, order, **header)).json()["id"] != first
    by_person = await begin(owner, workflow, {"other": "x"}, **header["headers"])
    assert by_person["id"] != first
    assert (await owner.client.get("/workflow-runs")).json()["total"] == 3


async def test_runs_are_found_only_by_the_key_that_started_them(app, owner, client, signup):
    await deploy_workflow(owner, await save(owner, ECHO))
    run_id = (await call(client, {"q": "x", "count": 1})).json()["id"]
    path = f"/deployments/helper/runs/{run_id}"
    assert (await client.get(path)).status_code == 200
    colleague = caller(app, (await create_key(owner))["key"])
    stranger = await signup("Stranger")
    await deploy_workflow(stranger, await save(stranger, ECHO))
    for other in (colleague, caller(app, (await create_key(stranger))["key"])):
        for url in (path, f"{path}/events"):
            assert (await other.get(url)).status_code == 404
    assert (await stranger.client.get(f"/workflow-runs/{run_id}")).status_code == 404
    # The key cannot read the same run through the internal API either.
    assert (await client.get(f"/workflow-runs/{run_id}")).status_code == 401


async def test_a_key_never_reads_restricted_documents(owner, client):
    """The document allows every role, but a program that holds a key has none."""
    base = await create_base(owner)
    await add(owner, base, "salaries.md", SECRET, allowed_role="owner")
    agent, _ = await create_agent(owner, knowledge={"knowledge_base_ids": [base["id"]]})
    question = "salary of the director"
    flow = chain(
        start("q"),
        node("retriever", "find", knowledge_base_id=base["id"], query="{{ input.q }}"),
        node("agent", agent_version_id=agent["latest_version_id"], input="{{ input.q }}"),
        output="{{ nodes.find.text }} / {{ nodes.agent.text }}",
    )
    workflow = await save(owner, flow)
    await deploy_workflow(owner, workflow)

    def provider() -> ScriptedProvider:
        return ScriptedProvider(calls("search_knowledge", {"query": question}), says("Answer"))

    mine, by_key = provider(), provider()
    run = await advance(owner, await begin(owner, workflow, {"q": question}), mine)
    assert "ninety thousand" in run["output"]
    assert "ninety thousand" in str(mine.requests[-1].messages)

    response = await call_and_advance(client, owner, {"q": question}, by_key)
    assert response.json()["output"] == "No matching passages were found. / Answer"
    assert len(by_key.requests) == 2
    assert "ninety" not in str(by_key.requests[-1].messages)


async def test_a_deployment_whose_parts_are_gone_says_so_without_details(owner, client):
    agent, _ = await create_agent(owner)
    step = node("agent", "secret_step", agent_version_id=agent["latest_version_id"], input="Go")
    workflow = await save(owner, chain(start(), step))
    deployment = await deploy_workflow(owner, workflow)
    await new_version(owner, workflow, chain(start(), output="fine"))
    await owner.client.patch(f"/agents/{agent['id']}", json={"archived": True})

    response = await call(client, {})
    assert (response.status_code, response.json()["error"]["code"]) == (
        409,
        "deployment_unavailable",
    )
    assert "secret_step" not in response.text
    assert agent["name"] not in response.text
    # Such a version cannot go live again either, and its owner learns why.
    url = f"/deployments/{deployment['id']}"
    versions = (await owner.client.get(f"/workflows/{workflow['id']}/versions")).json()["items"]
    await owner.client.post(f"{url}/revisions", json={"version_id": versions[0]["id"]})
    assert (await call(client, {})).status_code == 202
    refused = await owner.client.post(f"{url}/rollback", json={"revision": 1})
    assert refused.json()["error"]["code"] == "invalid_workflow"
    assert refused.json()["error"]["details"][0]["node_id"] == "secret_step"


async def test_a_deployed_workflow_cannot_be_archived(owner, client):
    workflow = await save(owner, ECHO)
    deployment = await deploy_workflow(owner, workflow)
    path, url = f"/workflows/{workflow['id']}", f"/deployments/{deployment['id']}"
    refused = await owner.client.patch(path, json={"archived": True})
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "workflow_deployed")
    assert (await owner.client.patch(path, json={"name": "Renamed"})).status_code == 200
    await owner.client.patch(url, json={"status": "paused"})
    paused = await call(client, {"q": "x", "count": 1})
    assert paused.json()["error"]["code"] == "deployment_paused"
    assert (await owner.client.patch(path, json={"archived": True})).status_code == 200
    again = await owner.client.patch(url, json={"status": "active"})
    assert again.json()["error"]["code"] == "archived"


async def test_quotas_apply_to_deployed_workflows(owner, client):
    await deploy_workflow(owner, await save(owner, ECHO))
    await set_limits(owner, max_daily_runs=1)
    order = {"q": "x", "count": 1}
    header = {"headers": {"Idempotency-Key": "a"}}
    first = await call(client, order, **header)
    assert first.status_code == 202, first.text
    refused = await call(client, order)
    assert (refused.status_code, refused.json()["error"]["code"]) == (429, "quota_exceeded")
    assert (await call(client, order, **header)).json()["id"] == first.json()["id"]


async def test_a_run_that_cannot_be_queued_is_not_lost(owner, client, monkeypatch):
    await deploy_workflow(owner, await save(owner, ECHO))

    async def down(*_args, **_kwargs):
        raise ConnectionError

    monkeypatch.setattr(queue.get_queue(), "enqueue_job", down)
    response = await call(client, {"q": "x", "count": 1})
    assert (response.status_code, response.json()["error"]["code"]) == (503, "queue_unavailable")
    [run] = (await owner.client.get("/workflow-runs")).json()["items"]
    assert (run["status"], run["error_code"]) == ("failed", "queue_unavailable")
