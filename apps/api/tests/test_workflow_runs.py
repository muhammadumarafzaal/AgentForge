import asyncio
import json
import pickle
from uuid import UUID, uuid4

import pytest
from arq.worker import Worker
from langgraph.checkpoint.postgres import PostgresSaver
from sqlalchemy import func, select

from agentforge.core.db import session_scope
from agentforge.core.logging import REDACTED
from agentforge.core.security import seal
from agentforge.execution.queue import get_queue
from agentforge.execution.tools import ToolError
from agentforge.gateway.types import ErrorKind, ProviderError
from agentforge.models import Checkpoint, CheckpointBlob, CheckpointWrite
from agentforge.worker import WorkerSettings
from agentforge.workflows import runs
from agentforge.workflows.checkpoints import SealedSerializer, open_saver
from agentforge.workflows.executor import WorkflowExecutor
from agentforge.workflows.nodes import tool as tool_node
from tests.conftest import create_agent, create_project, owner_connection
from tests.support import ScriptedProvider, calls, says
from tests.workflow_support import (
    Crash,
    FakeTool,
    abandon,
    advance,
    begin,
    chain,
    edge,
    execute,
    graph,
    mock_model,
    node,
    rule,
    save,
    start,
    tool,
    transform,
    until,
    visited,
)


@pytest.fixture(autouse=True)
async def _empty_queue():
    yield
    await get_queue().delete("arq:queue")


@pytest.fixture
def fake_tool(monkeypatch):
    def install(*outcomes, **options) -> FakeTool:
        fake = FakeTool(*outcomes, **options)
        monkeypatch.setattr(tool_node, "find_tool", fake.bound)
        return fake

    return install


def branching() -> dict:
    long_text = {"key": "greeting", "when": {"rules": [rule("input.q", "starts_with", "hi")]}}
    return graph(
        [
            start("q"),
            node("condition", "check", rules=[rule("input.q", "contains", "sum")]),
            tool(expression="1 + 2"),
            node("router", routes=[long_text]),
            transform("greet", text="hello"),
            transform("other", text="unknown"),
            node("end", output="{{ nodes.tool.text }}{{ nodes.greet.text }}{{ nodes.other.text }}"),
        ],
        [
            edge("start", "check"),
            edge("check", "tool", "true"),
            edge("check", "router", "false"),
            edge("router", "greet", "greeting"),
            edge("router", "other", "default"),
            edge("tool", "end"),
            edge("greet", "end"),
            edge("other", "end"),
        ],
    )


async def test_branches_follow_the_data(owner):
    workflow = await save(owner, branching())
    for text, path, output in (
        ("a sum", ["start", "check", "tool", "end"], "3"),
        ("hi there", ["start", "check", "router", "greet", "end"], "hello"),
        ("what", ["start", "check", "router", "other", "end"], "unknown"),
    ):
        run = await advance(owner, await begin(owner, workflow, {"q": text}))
        assert (run["status"], run["output"], visited(run)) == ("succeeded", output, path)


def forked(*, left: dict, right: dict) -> dict:
    return graph(
        [
            start(),
            node("parallel"),
            left,
            right,
            transform("right_two", text="{{ nodes.right.text }}!"),
            node("join"),
            node("end", output="{{ nodes.left.text }} {{ nodes.right_two.text }}"),
        ],
        [
            edge("start", "parallel"),
            edge("parallel", "left"),
            edge("parallel", "right"),
            edge("right", "right_two"),
            edge("left", "join"),
            edge("right_two", "join"),
            edge("join", "end"),
        ],
    )


async def test_parallel_branches_overlap_in_time_and_join_once(owner, fake_tool):
    fake = fake_tool(0.5, read_only=True)
    run = await execute(owner, forked(left=tool("left"), right=tool("right")))
    assert (run["status"], run["output"]) == ("succeeded", "late late!")
    assert len(fake.calls) == 2
    # The branches have different lengths, so the join is reached in two different steps.
    assert visited(run).count("join") == 1
    assert visited(run)[-2:] == ["join", "end"]
    left, right = (e for e in run["node_executions"] if e["node_id"] in ("left", "right"))
    assert max(left["started_at"], right["started_at"]) < min(
        left["finished_at"], right["finished_at"]
    )


def counting_loop(limit: int) -> dict:
    return graph(
        [
            start(),
            transform("work", text="{{ nodes.check.branch }}x"),
            node("condition", "check", rules=[rule("nodes.work.text", "equals", "never")]),
            node("end", output="{{ nodes.check.loop_limit_reached }}"),
        ],
        [
            edge("start", "work"),
            edge("work", "check"),
            edge("check", "work", "false", max_iterations=limit),
            edge("check", "end", "true"),
        ],
    )


async def test_a_loop_stops_at_its_limit(owner):
    run = await execute(owner, counting_loop(3))
    assert (run["status"], run["output"]) == ("succeeded", True)
    work = [e for e in run["node_executions"] if e["node_id"] == "work"]
    assert [e["visit"] for e in work] == [1, 2, 3, 4]
    # Later rounds read the output of the round before.
    assert [e["output"]["text"] for e in work] == ["x", "falsex", "falsex", "falsex"]


async def test_retries_record_every_attempt(owner, fake_tool):
    fake = fake_tool(ToolError("first"), ToolError("second"), "fine")
    retry = {"max_attempts": 3, "backoff_seconds": 0}
    run = await execute(owner, chain(start(), tool(retry=retry), output="{{ nodes.tool.text }}"))
    assert (run["status"], run["output"], len(fake.calls)) == ("succeeded", "fine", 3)
    attempts = [
        (e["attempt"], e["status"], e["error_message"])
        for e in run["node_executions"]
        if e["node_id"] == "tool"
    ]
    assert attempts == [(1, "failed", "first"), (2, "failed", "second"), (3, "succeeded", None)]


async def test_a_run_fails_when_the_attempts_are_used_up(owner, fake_tool):
    fake = fake_tool(ToolError("broken"))
    retry = {"max_attempts": 2, "backoff_seconds": 0}
    run = await execute(owner, chain(start(), tool(retry=retry)))
    assert (run["status"], run["error_code"], len(fake.calls)) == ("failed", "tool_failed", 2)
    assert run["error_message"] == "tool: broken"


async def test_a_timeout_retries_only_what_is_safe_to_repeat(owner, fake_tool):
    retry = {"max_attempts": 2, "backoff_seconds": 0}
    definition = chain(start(), tool(retry=retry, timeout_seconds=1))
    safe = fake_tool(5.0, "second", read_only=True)
    run = await execute(owner, definition)
    assert (run["status"], len(safe.calls)) == ("succeeded", 2)

    risky = fake_tool(5.0, "second")
    run = await advance(owner, await begin(owner, await save(owner, definition, "Risky")))
    assert (run["status"], run["error_code"], len(risky.calls)) == ("failed", "node_timeout", 1)
    assert run["node_executions"][-1]["status"] == "interrupted"


async def test_the_whole_run_has_a_time_limit(owner, fake_tool, monkeypatch):
    fake_tool(30.0)
    run = await begin(owner, await save(owner, chain(start(), tool(), timeout_seconds=5)))
    claim = runs.claim

    async def claim_with_little_time_left(session, run_id):
        claimed = await claim(session, run_id)
        object.__setattr__(claimed, "active_ms", 4000)
        return claimed

    monkeypatch.setattr(runs, "claim", claim_with_little_time_left)
    run = await advance(owner, run)
    assert (run["status"], run["error_code"]) == ("failed", "timeout")
    assert run["node_executions"][-1]["status"] == "interrupted"


async def test_cancel_a_running_run(owner, fake_tool):
    fake_tool(30.0)
    run = await begin(owner, await save(owner, chain(start(), tool())))
    executing = asyncio.create_task(advance(owner, run))

    async def running() -> bool:
        current = (await owner.client.get(f"/workflow-runs/{run['id']}")).json()
        return current["status"] == "running"

    await until(running)
    assert (await owner.client.post(f"/workflow-runs/{run['id']}/cancel")).status_code == 202
    assert (await executing)["status"] == "cancelled"
    again = await owner.client.post(f"/workflow-runs/{run['id']}/cancel")
    assert again.json()["error"]["code"] == "already_finished"


async def test_cancel_a_queued_run(owner):
    run = await begin(owner, await save(owner, chain(start())))
    assert (await owner.client.post(f"/workflow-runs/{run['id']}/cancel")).json()[
        "status"
    ] == "cancelled"
    assert (await advance(owner, run))["node_executions"] == []


async def crash(owner, definition: dict) -> dict:
    """Start a run whose worker dies in the middle, and let its lease run out."""
    run = await begin(owner, await save(owner, definition))
    with pytest.raises(Crash):
        await advance(owner, run)
    current = (await owner.client.get(f"/workflow-runs/{run['id']}")).json()
    assert (current["status"], current["stalled"]) == ("running", False)
    # Nobody can take the run while the lease of its worker is valid.
    before = visited(current)
    assert visited(await advance(owner, run)) == before
    await abandon(run)
    assert (await owner.client.get(f"/workflow-runs/{run['id']}")).json()["stalled"] is True
    return run


def two_tools(**second) -> dict:
    return chain(
        start(), tool("first", "1"), tool("second", "2", **second), output="{{ nodes.first.text }}"
    )


async def test_after_a_crash_completed_nodes_are_not_repeated(owner, fake_tool):
    fake = fake_tool("one", Crash(), "two", read_only=True)
    run = await advance(owner, await crash(owner, two_tools()))
    assert (run["status"], run["output"]) == ("succeeded", "one")
    assert [call["expression"] for call in fake.calls] == ["1", "2", "2"]
    assert [(e["node_id"], e["status"]) for e in run["node_executions"]] == [
        ("start", "succeeded"),
        ("first", "succeeded"),
        ("second", "interrupted"),
        ("second", "succeeded"),
        ("end", "succeeded"),
    ]


async def test_a_side_effect_is_not_repeated_without_consent(owner, fake_tool):
    fake = fake_tool("one", Crash(), "two")
    run = await advance(owner, await crash(owner, two_tools(retry={"max_attempts": 3})))
    assert (run["status"], run["error_code"]) == ("failed", "node_interrupted")
    assert len(fake.calls) == 2

    path = f"/workflow-runs/{run['id']}/resume"
    refused = await owner.client.post(path, json={})
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "confirm_repeat")
    assert len(fake.calls) == 2
    accepted = await owner.client.post(path, json={"repeat_interrupted": True})
    assert (accepted.status_code, accepted.json()["status"]) == (202, "queued")
    run = await advance(owner, run)
    assert run["status"] == "succeeded"
    assert [call["expression"] for call in fake.calls] == ["1", "2", "2"]
    refused = await owner.client.post(path, json={})
    assert refused.json()["error"]["code"] == "not_resumable"


async def test_a_crash_in_one_branch_keeps_the_result_of_the_other(owner, fake_tool, monkeypatch):
    """The finished branch has a recorded result but no checkpoint yet."""
    fake = fake_tool("one", read_only=True)
    run_tool = fake._run

    async def run(arguments):
        if arguments["expression"] == "2" and len(fake.calls) < 2:
            await asyncio.sleep(0.5)
            fake.calls.append(arguments)
            raise Crash
        return await run_tool(arguments)

    monkeypatch.setattr(fake, "_run", run)
    definition = forked(left=tool("left", "1"), right=tool("right", "2"))
    run_out = await advance(owner, await crash(owner, definition))
    assert run_out["status"] == "succeeded", run_out
    assert [call["expression"] for call in fake.calls] == ["1", "2", "2"]


async def test_a_worker_that_lost_its_run_cannot_change_it(owner, fake_tool, monkeypatch):
    monkeypatch.setattr("agentforge.workflows.executor._RENEW_SECONDS", 0)
    fake_tool(1.5, "fast", read_only=True)
    run = await begin(owner, await save(owner, chain(start(), tool())))
    slow = asyncio.create_task(WorkflowExecutor(owner.org_id, UUID(run["id"])).execute())
    await asyncio.sleep(0.4)
    slow_lease = runs.renew

    async def lost(*args):
        return None

    monkeypatch.setattr(runs, "renew", lost)
    await slow
    monkeypatch.setattr(runs, "renew", slow_lease)
    current = (await owner.client.get(f"/workflow-runs/{run['id']}")).json()
    assert current["status"] == "running"
    await abandon(run)
    assert (await advance(owner, run))["status"] == "succeeded"


async def test_a_shutdown_hands_the_run_to_the_next_worker_at_once(owner, fake_tool):
    fake = fake_tool("one", 30.0, "two", read_only=True)
    run = await begin(owner, await save(owner, two_tools()))
    working = asyncio.create_task(WorkflowExecutor(owner.org_id, UUID(run["id"])).execute())

    async def reached_second() -> bool:
        return len(fake.calls) == 2

    await until(reached_second)
    working.cancel()
    with pytest.raises(asyncio.CancelledError):
        await working
    run = await advance(owner, run)
    assert run["status"] == "succeeded"
    assert [call["expression"] for call in fake.calls] == ["1", "2", "2"]


async def test_resume_a_failed_run_from_the_node_that_failed(owner, fake_tool):
    fake = fake_tool("one", ToolError("down"), "two")
    run = await execute(owner, two_tools())
    assert (run["status"], run["error_code"]) == ("failed", "tool_failed")
    resumed = await owner.client.post(f"/workflow-runs/{run['id']}/resume", json={})
    assert resumed.status_code == 202, resumed.text
    run = await advance(owner, run)
    assert (run["status"], run["error_code"]) == ("succeeded", None)
    assert [call["expression"] for call in fake.calls] == ["1", "2", "2"]
    assert [e["attempt"] for e in run["node_executions"] if e["node_id"] == "second"] == [1, 2]


async def test_llm_and_agent_nodes_record_calls_tokens_and_cost(owner):
    agent, _ = await create_agent(owner, tools=["calculator"])
    version = agent["latest_version_id"]
    definition = chain(
        start("q"),
        node("llm", model=await mock_model(owner), prompt="Shorten: {{ input.q }}"),
        node("agent", agent_version_id=version, input="{{ nodes.llm.text }}"),
        output="{{ nodes.agent.text }}",
    )
    provider = ScriptedProvider(
        says("short"), calls("calculator", {"expression": "6 * 7"}), says("It is 42")
    )
    run = await execute(owner, definition, {"q": "a long text"}, provider)
    assert (run["status"], run["output"]) == ("succeeded", "It is 42"), run
    assert (run["input_tokens"], run["output_tokens"], run["is_mock"]) == (30, 15, True)
    assert float(run["cost_usd"]) == 0
    assert provider.requests[0].messages[-1].content == "Shorten: a long text"
    assert provider.requests[1].messages[-1].content == "short"
    llm, agent_node = run["node_executions"][1:3]
    assert llm["model_invocations"][0]["input_tokens"] == 10
    agent_run = (await owner.client.get(f"/agent-runs/{agent_node['agent_run_id']}")).json()
    assert agent_run["workflow_run_id"] == run["id"]
    assert agent_run["tool_executions"][0]["output"] == "42"
    assert len(agent_run["model_invocations"]) == 2


async def test_a_failing_agent_fails_its_node(owner):
    agent, _ = await create_agent(owner, retry={"max_attempts": 1, "backoff_seconds": 0})
    definition = chain(
        start(), node("agent", agent_version_id=agent["latest_version_id"], input="Go")
    )
    denied = ScriptedProvider(ProviderError(ErrorKind.AUTH, "Bad key"))
    run = await execute(owner, definition, None, denied)
    assert (run["status"], run["error_code"]) == ("failed", "provider_auth"), run


async def test_payloads_are_redacted_and_limited_but_passed_on_whole(owner):
    secret = "sk-" + "a1B2" * 10
    text = f"{secret} " + "x" * 30_000
    length = node(
        "transform",
        "length",
        fields=[{"name": "chars", "value": "{{ nodes.copy.text }}", "operation": "length"}],
    )
    definition = chain(
        start("q"),
        transform("copy", text="{{ input.q }}"),
        length,
        output="{{ nodes.length.chars }}",
    )
    run = await execute(owner, definition, {"q": text})
    assert run["status"] == "succeeded", run
    assert run["output"] == len(text)
    assert secret not in json.dumps(run["node_executions"])
    copy = run["node_executions"][1]
    assert REDACTED in copy["output"]["truncated"]
    assert len(copy["output"]["truncated"]) == 20_000


async def test_through_the_real_queue_worker_and_event_stream(owner):
    run = await begin(owner, await save(owner, branching()), {"q": "sum"})
    worker = Worker(
        functions=WorkerSettings.functions, redis_pool=get_queue(), burst=True, poll_delay=0.05
    )
    await worker.async_run()
    done = (await owner.client.get(f"/workflow-runs/{run['id']}")).json()
    assert (done["status"], done["output"]) == ("succeeded", "3")
    stream = await owner.client.get(f"/workflow-runs/{run['id']}/events")
    names = [line[7:] for line in stream.text.splitlines() if line.startswith("event: ")]
    assert (names[0], names[-1]) == ("run.started", "run.succeeded")
    assert names.count("node.succeeded") == 4


async def test_input_is_checked_against_the_start_node(owner):
    fields = [
        {"name": "count", "type": "number"},
        {"name": "note", "type": "text", "required": False},
    ]
    workflow = await save(owner, chain(node("start", inputs=fields), output="{{ input.count }}"))
    for bad in ({}, {"count": "many"}, {"count": True}, {"count": 1, "extra": 1}):
        response = await owner.client.post(
            "/workflow-runs", json={"workflow_id": workflow["id"], "input": bad}
        )
        assert (response.status_code, response.json()["error"]["code"]) == (422, "invalid_input")
    run = await advance(owner, await begin(owner, workflow, {"count": 2.5}))
    assert run["output"] == 2.5


async def test_idempotency_key_returns_the_same_run(owner):
    workflow = await save(owner, chain(start("q")))
    key = {"Idempotency-Key": "once"}
    first = await begin(owner, workflow, {"q": "a"}, **key)
    assert (await begin(owner, workflow, {"q": "a"}, **key))["id"] == first["id"]
    other = await owner.client.post(
        "/workflow-runs", json={"workflow_id": workflow["id"], "input": {"q": "b"}}, headers=key
    )
    assert other.json()["error"]["code"] == "idempotency_mismatch"


async def test_versions_are_kept_and_runs_use_the_chosen_one(owner):
    workflow = await save(owner, chain(start(), output="one"))
    path = f"/workflows/{workflow['id']}"
    saved = await owner.client.post(
        f"{path}/versions", json={"definition": chain(start(), output="two"), "note": "Second"}
    )
    assert (saved.status_code, saved.json()["number"]) == (201, 2)
    versions = (await owner.client.get(f"{path}/versions")).json()["items"]
    assert [(v["number"], v["note"]) for v in versions] == [(2, "Second"), (1, "")]
    assert versions[1]["definition"]["nodes"][1]["config"]["output"] == "one"
    assert (await advance(owner, await begin(owner, workflow)))["output"] == "two"
    old = {"workflow_id": workflow["id"], "workflow_version_id": versions[1]["id"]}
    run = (await owner.client.post("/workflow-runs", json=old)).json()
    assert (await advance(owner, run))["output"] == "one"
    connection = await owner_connection()
    try:
        await connection.execute("SET ROLE agentforge_app")
        await connection.execute(f"SET app.org_id = '{owner.org_id}'")
        with pytest.raises(Exception, match="permission denied"):
            await connection.execute("UPDATE workflow_versions SET note = 'x'")
    finally:
        await connection.close()


async def test_invalid_workflows_cannot_be_saved(owner):
    project = await create_project(owner)
    agent, _ = await create_agent(owner)
    unknown = node("agent", "ghost", agent_version_id=str(uuid4()), input="x")
    archived = node("agent", "old", agent_version_id=agent["latest_version_id"], input="x")
    await owner.client.patch(f"/agents/{agent['id']}", json={"archived": True})
    model = {"primary": {"provider_id": str(uuid4()), "model": "m"}}
    definition = chain(start(), unknown, archived, node("llm", model=model, prompt="x"))
    body = {"project_id": project["id"], "definition": definition}
    response = await owner.client.post("/workflows", json=body | {"name": "Broken"})
    assert (response.status_code, response.json()["error"]["code"]) == (422, "invalid_workflow")
    found = {(p["node_id"], p["code"]) for p in response.json()["error"]["details"]}
    assert {("ghost", "unknown_agent"), ("old", "agent_archived")} < found
    assert "llm" in {node_id for node_id, _ in found}
    checked = (await owner.client.post("/workflows/validate", json=body)).json()
    assert checked["valid"] is False
    assert {(p["node_id"], p["code"]) for p in checked["problems"]} == found
    assert (await owner.client.get("/workflows")).json()["total"] == 0


async def test_an_agent_archived_after_saving_blocks_new_runs(owner):
    agent, _ = await create_agent(owner)
    workflow = await save(
        owner,
        chain(start(), node("agent", agent_version_id=agent["latest_version_id"], input="x")),
    )
    await owner.client.patch(f"/agents/{agent['id']}", json={"archived": True})
    response = await owner.client.post("/workflow-runs", json={"workflow_id": workflow["id"]})
    assert response.json()["error"]["details"][0]["code"] == "agent_archived"


async def test_archived_workflows_do_not_run(owner):
    workflow = await save(owner, chain(start()))
    path = f"/workflows/{workflow['id']}"
    archived = await owner.client.patch(path, json={"archived": True})
    assert archived.json()["archived_at"]
    response = await owner.client.post("/workflow-runs", json={"workflow_id": workflow["id"]})
    assert (response.status_code, response.json()["error"]["code"]) == (409, "archived")
    assert (await owner.client.get("/workflows")).json()["total"] == 0
    assert (await owner.client.get("/workflows?archived=true")).json()["total"] == 1


async def test_other_organizations_and_projects_see_nothing(owner, signup, join):
    stranger = await signup("Stranger")
    workflow = await save(owner, chain(start()))
    run = await begin(owner, workflow)
    version = workflow["latest_version_id"]
    agent, _ = await create_agent(owner)
    for client in (stranger.client, (await join(owner, "viewer")).client):
        visible = client is not stranger.client
        for path in (
            f"/workflows/{workflow['id']}",
            f"/workflows/{workflow['id']}/versions",
            f"/workflow-versions/{version}",
            f"/workflow-runs/{run['id']}",
        ):
            assert (await client.get(path)).status_code == (200 if visible else 404), path
        assert (await client.get("/workflows")).json()["total"] == int(visible)
        assert (await client.get("/workflow-runs")).json()["total"] == int(visible)
        denied = 403 if visible else 404
        for path, body in (
            (f"/workflow-runs/{run['id']}/cancel", None),
            (f"/workflow-runs/{run['id']}/resume", {}),
            ("/workflow-runs", {"workflow_id": workflow["id"]}),
            (f"/workflows/{workflow['id']}/versions", {"definition": chain(start())}),
        ):
            assert (await client.post(path, json=body)).status_code == denied, path
    assert (await stranger.client.get(f"/workflow-runs/{run['id']}/events")).status_code == 404
    foreign = node("agent", agent_version_id=agent["latest_version_id"], input="x")
    project = await create_project(stranger)
    checked = await stranger.client.post(
        "/workflows/validate",
        json={"project_id": project["id"], "definition": chain(start(), foreign)},
    )
    assert [p["code"] for p in checked.json()["problems"]] == ["unknown_agent"]


async def _failed_run(owner) -> UUID:
    """A failed run, which keeps its checkpoints."""
    run = await execute(owner, chain(start(), tool(expression="1 / 0")))
    assert run["status"] == "failed"
    return UUID(run["id"])


async def test_checkpoints_stay_inside_their_organization(owner, signup):
    stranger = await signup("Stranger")
    run_id = await _failed_run(owner)
    config = {"configurable": {"thread_id": str(run_id)}}
    async with open_saver(owner.org_id) as saver:
        assert await saver.aget_tuple(config) is not None
    async with open_saver(stranger.org_id) as saver:
        assert await saver.aget_tuple(config) is None
        checkpoint = {"v": 4, "id": "1", "ts": "", "channel_values": {}, "channel_versions": {}}
        with pytest.raises(Exception, match=r"foreign key|row-level security"):
            await saver.aput(
                config | {"configurable": {"thread_id": str(run_id), "checkpoint_ns": ""}},
                checkpoint,
                {},
                {},
            )
    for table in (Checkpoint, CheckpointBlob, CheckpointWrite):
        async with session_scope(org_id=owner.org_id) as session:
            assert await session.scalar(select(func.count()).select_from(table))
        async with session_scope(org_id=stranger.org_id) as session:
            assert await session.scalar(select(func.count()).select_from(table)) == 0


async def test_checkpoints_are_encrypted_and_deleted_after_success(owner):
    run_id = await _failed_run(owner)
    async with session_scope(org_id=owner.org_id) as session:
        writes = list(
            await session.scalars(select(CheckpointWrite).where(CheckpointWrite.run_id == run_id))
        )
        assert {write.type for write in writes} == {"sealed"}
        assert not any(b"node_" in write.blob for write in writes)
    workflow = await save(owner, chain(start()), "Works")
    done = await advance(owner, await begin(owner, workflow))
    assert done["status"] == "succeeded"
    async with session_scope(org_id=owner.org_id) as session:
        left = await session.scalars(select(Checkpoint.run_id).distinct())
        assert list(left) == [run_id]


class _Payload:
    def __reduce__(self):
        return (print, ("a pickle was loaded",))


def test_checkpoint_values_never_load_pickles_or_forged_data(capsys):
    serializer = SealedSerializer()
    kind, data = serializer.dumps_typed({"a": [1, None, "x"]})
    assert serializer.loads_typed((kind, data)) == {"a": [1, None, "x"]}
    payload = pickle.dumps(_Payload())
    for forged in (
        ("pickle", payload),
        ("sealed", payload),
        ("sealed", seal(b"pickle\0" + payload)),
        ("sealed", data[:-4] + b"AAA="),
    ):
        with pytest.raises(Exception):  # noqa: B017
            serializer.loads_typed(forged)
    assert "a pickle was loaded" not in capsys.readouterr().out


def test_the_checkpoint_tables_match_the_installed_saver():
    """A new release may add migrations. Repeat them in an Alembic migration, then update this."""
    assert len(PostgresSaver.MIGRATIONS) == 10
