import asyncio
import json
from uuid import UUID

import pytest
from arq.worker import Worker

from agentforge.execution import toolbox
from agentforge.execution.queue import get_queue
from agentforge.execution.runner import RunExecutor
from agentforge.gateway.types import Completed, Message, StopReason, ToolCall, ToolSpec, Usage
from agentforge.services import approvals
from agentforge.services.approvals import expire
from agentforge.worker import WorkerSettings
from agentforge.workflows import runs
from agentforge.workflows.nodes import tool as tool_node
from tests.conftest import create_agent, owner_connection
from tests.support import ScriptedProvider, calls, says
from tests.support import execute as run_agent
from tests.workflow_support import (
    Crash,
    FakeTool,
    abandon,
    advance,
    approval,
    begin,
    chain,
    decide,
    edge,
    execute,
    graph,
    node,
    pending,
    resume_agent,
    save,
    start,
    tool,
    transform,
    visited,
)


@pytest.fixture
def fake(monkeypatch) -> FakeTool:
    """A tool with side effects, in workflows and for agents."""
    fake = FakeTool("sent")
    monkeypatch.setattr(tool_node, "find_tool", fake.bound)
    monkeypatch.setattr(toolbox, "SOURCES", (fake.source,))
    return fake


@pytest.fixture
def guarded(fake) -> FakeTool:
    fake.options["requires_approval"] = True
    return fake


GUARDED = chain(
    start("q"),
    transform("sum", text="{{ input.q }} + 1"),
    approval(title="Run {{ input.q }}?", message="Please check."),
    tool(expression="{{ nodes.sum.text }}"),
    output="{{ nodes.tool.text }}",
)


@pytest.fixture
def drain(monkeypatch):
    """Run the queued jobs. A burst worker would also wait for the expiry of new approvals."""

    async def no_expiry(*_args) -> None:
        return None

    async def _drain() -> None:
        worker = Worker(
            functions=WorkerSettings.functions, redis_pool=get_queue(), burst=True, poll_delay=0.05
        )
        await worker.async_run()

    monkeypatch.setattr(approvals, "enqueue_expiry", no_expiry)
    return _drain


async def _overdue(approval_id: str) -> None:
    connection = await owner_connection()
    await connection.execute(
        "UPDATE approvals SET expires_at = now() - interval '1 second' WHERE id = $1",
        UUID(approval_id),
    )
    await connection.close()


async def _get(account, path: str) -> dict:
    return (await account.client.get(path)).json()


async def test_an_approval_blocks_the_action_until_it_is_given(owner, fake):
    run = await execute(owner, GUARDED, {"q": "41"})
    assert (run["status"], fake.calls) == ("waiting_approval", [])
    assert visited(run) == ["start", "sum", "approve"]
    assert run["node_executions"][-1]["status"] == "waiting"
    # No worker is needed while it waits, and an early one changes nothing.
    assert (await advance(owner, run))["status"] == "waiting_approval"
    assert fake.calls == []

    [request] = await pending(owner)
    assert (request["title"], request["kind"]) == ("Run 41?", "workflow_node")
    assert request["workflow_run_id"] == run["id"]
    assert request["action"] == {
        "message": "Please check.",
        "next": {"tool": "calculator", "arguments": {"expression": "41 + 1"}},
    }
    decided = await decide(owner, request["id"], comment="Fine")
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == "approved"
    assert (decided.json()["decided_by"], decided.json()["comment"]) == ("Owner", "Fine")

    run = await advance(owner, run)
    assert (run["status"], run["output"]) == ("succeeded", "sent")
    assert fake.calls == [{"expression": "41 + 1"}]
    assert visited(run) == ["start", "sum", "approve", "tool", "end"]
    audit = (await _get(owner, "/organizations/current/audit-logs"))["items"]
    assert "approval.approved" in {event["action"] for event in audit}


async def test_the_decision_continues_the_run_through_the_queue(owner, fake, drain):
    run = await begin(owner, await save(owner, GUARDED), {"q": "1"})
    await drain()
    assert (await _get(owner, f"/workflow-runs/{run['id']}"))["status"] == "waiting_approval"
    [request] = await pending(owner)
    await decide(owner, request["id"])
    await drain()
    assert (await _get(owner, f"/workflow-runs/{run['id']}"))["status"] == "succeeded"
    stream = await owner.client.get(f"/workflow-runs/{run['id']}/events")
    names = [line[7:] for line in stream.text.splitlines() if line.startswith("event: ")]
    waiting = names.index("run.waiting_approval")
    assert names.index("approval.requested") < waiting < names.index("run.resumed")
    assert names[-1] == "run.succeeded"


async def test_a_rejection_prevents_the_action(owner, fake):
    run = await execute(owner, GUARDED, {"q": "1"})
    [request] = await pending(owner)
    await decide(owner, request["id"], approved=False, comment="Too risky")
    run = await advance(owner, run)
    assert (run["status"], run["error_code"]) == ("failed", "approval_rejected")
    assert fake.calls == []


async def test_a_rejection_can_take_its_own_path(owner, fake):
    definition = graph(
        [
            start(),
            approval(),
            tool(),
            transform("no", text="Declined: {{ nodes.approve.comment }}"),
            node("end", output="{{ nodes.no.text }}"),
        ],
        [
            edge("start", "approve"),
            edge("approve", "tool", "approved"),
            edge("approve", "no", "rejected"),
            edge("tool", "end"),
            edge("no", "end"),
        ],
    )
    run = await execute(owner, definition)
    [request] = await pending(owner)
    await decide(owner, request["id"], approved=False, comment="Not today")
    run = await advance(owner, run)
    assert (run["status"], run["output"], fake.calls) == ("succeeded", "Declined: Not today", [])


async def test_only_owners_and_admins_decide(owner, join, signup, fake):
    await execute(owner, GUARDED, {"q": "1"})
    [request] = await pending(owner)
    developer, admin = await join(owner, "developer"), await join(owner, "admin")
    assert (await developer.client.get(f"/approvals/{request['id']}")).status_code == 200
    denied = await decide(developer, request["id"])
    assert (denied.status_code, denied.json()["error"]["code"]) == (403, "forbidden")
    stranger = await signup("Stranger")
    assert (await stranger.client.get(f"/approvals/{request['id']}")).status_code == 404
    assert (await decide(stranger, request["id"])).status_code == 404
    assert await pending(stranger) == []
    assert (await decide(admin, request["id"])).status_code == 200


async def test_a_decision_is_final(owner, fake):
    await execute(owner, GUARDED, {"q": "1"})
    [request] = await pending(owner)
    await decide(owner, request["id"], approved=False)
    again = await decide(owner, request["id"], approved=True)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "already_decided")
    assert (await _get(owner, f"/approvals/{request['id']}"))["status"] == "rejected"


async def test_only_one_of_two_simultaneous_decisions_counts(owner, join, fake):
    await execute(owner, GUARDED, {"q": "1"})
    [request] = await pending(owner)
    admin = await join(owner, "admin")
    responses = await asyncio.gather(
        decide(owner, request["id"], approved=True), decide(admin, request["id"], approved=False)
    )
    assert sorted(response.status_code for response in responses) == [200, 409]
    [winner] = [response.json() for response in responses if response.status_code == 200]
    assert (await _get(owner, f"/approvals/{request['id']}"))["status"] == winner["status"]


async def test_an_expired_request_cannot_be_approved(owner, fake):
    run = await execute(owner, GUARDED, {"q": "1"})
    [request] = await pending(owner)
    assert await get_queue().zscore("arq:queue", f"approval:{request['id']}")
    assert await expire(owner.org_id, UUID(request["id"])) is False
    await _overdue(request["id"])
    assert await pending(owner) == []
    late = await decide(owner, request["id"])
    assert (late.status_code, late.json()["error"]["code"]) == (409, "approval_expired")
    run = await advance(owner, run)
    assert (run["status"], run["error_code"], fake.calls) == ("failed", "approval_rejected", [])


async def test_an_action_that_changed_after_the_approval_does_not_run(owner, fake):
    run = await execute(owner, GUARDED, {"q": "1"})
    [request] = await pending(owner)
    await decide(owner, request["id"])
    fake.spec = ToolSpec(fake.spec.name, "Now does something else.", fake.spec.parameters)
    run = await advance(owner, run)
    assert (run["status"], fake.calls) == ("failed", [])
    assert run["error_code"] == "approval_mismatch"


async def test_a_tool_that_requires_approval_pauses_its_own_node(owner, guarded):
    run = await execute(owner, chain(start(), tool(), output="{{ nodes.tool.text }}"))
    assert (run["status"], guarded.calls) == ("waiting_approval", [])
    [request] = await pending(owner, kind="tool_call")
    assert request["action"] == {"tool": "calculator", "arguments": {"expression": "6 * 7"}}
    await decide(owner, request["id"])
    run = await advance(owner, run)
    assert (run["status"], run["output"], len(guarded.calls)) == ("succeeded", "sent", 1)
    assert [e["attempt"] for e in run["node_executions"]] == [1, 1, 1]


async def test_approvals_in_parallel_branches_are_independent(owner, fake):
    definition = graph(
        [
            start(),
            node("parallel"),
            approval("ask_a", title="A"),
            approval("ask_b", title="B"),
            transform("a", x="1"),
            transform("b", x="2"),
            node("join"),
            node("end", output="{{ nodes.a.x }}{{ nodes.b.x }}"),
        ],
        [
            edge("start", "parallel"),
            edge("parallel", "ask_a"),
            edge("parallel", "ask_b"),
            edge("ask_a", "a", "approved"),
            edge("ask_b", "b", "approved"),
            edge("a", "join"),
            edge("b", "join"),
            edge("join", "end"),
        ],
    )
    run = await execute(owner, definition)
    requests = {request["title"]: request["id"] for request in await pending(owner)}
    assert set(requests) == {"A", "B"}
    await decide(owner, requests["A"])
    run = await advance(owner, run)
    assert run["status"] == "waiting_approval"
    assert [request["title"] for request in await pending(owner)] == ["B"]
    await decide(owner, requests["B"])
    run = await advance(owner, run)
    assert (run["status"], run["output"]) == ("succeeded", "12")


async def test_cancelling_a_waiting_run_withdraws_its_request(owner, fake):
    run = await execute(owner, GUARDED, {"q": "1"})
    [request] = await pending(owner)
    cancelled = await owner.client.post(f"/workflow-runs/{run['id']}/cancel")
    assert cancelled.json()["status"] == "cancelled"
    assert (await _get(owner, f"/approvals/{request['id']}"))["status"] == "cancelled"
    assert (await decide(owner, request["id"])).json()["error"]["code"] == "already_decided"
    assert (await advance(owner, run))["status"] == "cancelled"
    assert fake.calls == []


async def test_a_crash_after_the_approval_does_not_repeat_the_action(owner, fake):
    fake.outcomes = [Crash(), "sent"]
    run = await execute(owner, GUARDED, {"q": "1"})
    [request] = await pending(owner)
    await decide(owner, request["id"])
    with pytest.raises(Crash):
        await advance(owner, run)
    await abandon(run)
    run = await advance(owner, run)
    assert (run["status"], run["error_code"], len(fake.calls)) == ("failed", "node_interrupted", 1)


# Agent runs


async def _paused(owner, *turns, **config) -> tuple[dict, dict, ScriptedProvider]:
    agent, _ = await create_agent(owner, tools=["calculator"], **config)
    provider = ScriptedProvider(calls("calculator", {"expression": "6 * 7"}), *turns)
    run = await run_agent(owner, agent, provider)
    assert run["status"] == "waiting_approval", run
    [request] = await pending(owner, agent_run_id=run["id"])
    assert run["pending_approval_id"] == request["id"]
    return run, request, provider


async def test_an_agent_waits_for_approval_and_runs_the_tool_once(owner, guarded):
    run, request, provider = await _paused(owner, says("Done"))
    assert guarded.calls == []
    assert request["action"] == {"tool": "calculator", "arguments": {"expression": "6 * 7"}}
    assert (run["input_tokens"], run["output_tokens"]) == (10, 5)
    # Nothing continues it before the decision.
    assert (await resume_agent(owner, run["id"], request["id"], provider))[
        "status"
    ] == "waiting_approval"
    await decide(owner, request["id"])
    done = await resume_agent(owner, run["id"], request["id"], provider)
    assert (done["status"], done["output"]) == ("succeeded", "Done")
    assert guarded.calls == [{"expression": "6 * 7"}]
    assert (done["input_tokens"], done["output_tokens"], done["iterations"]) == (20, 10, 2)
    assert [i["iteration"] for i in done["model_invocations"]] == [1, 2]
    assert [m.role for m in provider.requests[1].messages][-3:] == ["user", "assistant", "tool"]
    # A second delivery of the job changes nothing.
    await resume_agent(owner, run["id"], request["id"], provider)
    assert len(guarded.calls) == 1


async def test_a_rejected_tool_call_is_reported_to_the_model(owner, guarded):
    run, request, provider = await _paused(owner, says("Understood"))
    await decide(owner, request["id"], approved=False, comment="Wrong customer")
    done = await resume_agent(owner, run["id"], request["id"], provider)
    assert (done["status"], done["output"], guarded.calls) == ("succeeded", "Understood", [])
    result = provider.requests[1].messages[-1]
    assert result.is_error
    assert result.content == "A person rejected this action. Reason: Wrong customer"
    assert done["tool_executions"][0]["status"] == "failed"


async def test_an_expired_request_lets_the_agent_continue_without_the_tool(owner, guarded):
    run, request, provider = await _paused(owner, says("Too late"))
    await _overdue(request["id"])
    assert await expire(owner.org_id, UUID(request["id"])) is True
    done = await resume_agent(owner, run["id"], request["id"], provider)
    assert (done["status"], guarded.calls) == ("succeeded", [])
    assert provider.requests[1].messages[-1].content == "Nobody approved this action in time."


async def test_a_changed_tool_is_not_run_for_an_agent(owner, guarded):
    run, request, provider = await _paused(owner, says("Ok"))
    await decide(owner, request["id"])
    guarded.spec = ToolSpec(guarded.spec.name, "Changed.", guarded.spec.parameters)
    await resume_agent(owner, run["id"], request["id"], provider)
    assert guarded.calls == []
    assert "changed after its use was approved" in provider.requests[1].messages[-1].content


async def test_every_call_of_a_turn_needs_its_own_approval(owner, guarded):
    turn = [
        Completed(
            Message(
                "assistant",
                "",
                tuple(ToolCall(f"c{i}", "calculator", {"expression": str(i)}) for i in (1, 2)),
            ),
            StopReason.TOOL_USE,
            Usage(10, 5),
        )
    ]
    agent, _ = await create_agent(owner, tools=["calculator"])
    provider = ScriptedProvider(turn, says("Done"))
    run = await run_agent(owner, agent, provider)
    for expression in ("1", "2"):
        [request] = await pending(owner)
        assert request["action"]["arguments"] == {"expression": expression}
        await decide(owner, request["id"])
        run = await resume_agent(owner, run["id"], request["id"], provider)
    assert run["status"] == "succeeded"
    assert guarded.calls == [{"expression": "1"}, {"expression": "2"}]
    results = provider.requests[1].messages[-2:]
    assert [result.tool_call_id for result in results] == ["c1", "c2"]


async def test_limits_hold_across_a_pause(owner, guarded):
    limits = {"max_iterations": 1}
    run, request, provider = await _paused(owner, says("Done"), limits=limits)
    await decide(owner, request["id"])
    done = await resume_agent(owner, run["id"], request["id"], provider)
    assert (done["status"], done["error_code"]) == ("failed", "iteration_limit")
    assert len(provider.requests) == 1


async def test_waiting_does_not_use_up_the_time_limit(owner, guarded):
    run, request, provider = await _paused(owner, says("Done"), limits={"timeout_seconds": 5})
    connection = await owner_connection()
    await connection.execute(
        "UPDATE agent_runs SET started_at = now() - interval '2 days' WHERE id = $1",
        UUID(run["id"]),
    )
    await connection.close()
    await decide(owner, request["id"])
    done = await resume_agent(owner, run["id"], request["id"], provider)
    assert done["status"] == "succeeded"


async def test_time_used_before_the_pause_counts(owner, guarded):
    agent, _ = await create_agent(owner, tools=["calculator"], limits={"timeout_seconds": 5})
    slow = [3.0, *calls("calculator", {"expression": "1"})]
    provider = ScriptedProvider(slow, [3.0, *says("Done")])
    run = await run_agent(owner, agent, provider)
    [request] = await pending(owner)
    await decide(owner, request["id"])
    done = await resume_agent(owner, run["id"], request["id"], provider)
    assert (done["status"], done["error_code"]) == ("failed", "timeout")


async def test_cancelling_a_waiting_agent_run(owner, guarded):
    run, request, provider = await _paused(owner, says("Done"))
    cancelled = await owner.client.post(f"/agent-runs/{run['id']}/cancel")
    assert cancelled.json()["status"] == "cancelled"
    assert (await _get(owner, f"/approvals/{request['id']}"))["status"] == "cancelled"
    done = await resume_agent(owner, run["id"], request["id"], provider)
    assert (done["status"], guarded.calls) == ("cancelled", [])


async def test_the_saved_conversation_is_encrypted(owner, guarded):
    run, _, _ = await _paused(owner, says("Done"))
    connection = await owner_connection()
    state = await connection.fetchval(
        "SELECT paused_state FROM agent_runs WHERE id = $1", UUID(run["id"])
    )
    await connection.close()
    assert state
    assert b"messages" not in state


async def test_an_agent_inside_a_workflow_pauses_and_continues_both(owner, guarded):
    agent, _ = await create_agent(owner, tools=["calculator"])
    definition = chain(
        start(),
        node("agent", agent_version_id=agent["latest_version_id"], input="Go"),
        output="{{ nodes.agent.text }}",
    )
    provider = ScriptedProvider(calls("calculator", {"expression": "1"}), says("All done"))
    run = await execute(owner, definition, None, provider)
    assert run["status"] == "waiting_approval"
    agent_run = run["node_executions"][-1]["agent_run_id"]
    [request] = await pending(owner, workflow_run_id=run["id"])
    assert request["agent_run_id"] == agent_run
    await decide(owner, request["id"])
    # The workflow goes on only after its agent run has ended.
    assert (await advance(owner, run, provider))["status"] == "waiting_approval"
    assert (await resume_agent(owner, agent_run, request["id"], provider))["status"] == "succeeded"
    run = await advance(owner, run, provider)
    assert (run["status"], run["output"]) == ("succeeded", "All done")
    assert (run["input_tokens"], len(guarded.calls)) == (20, 1)


async def test_renewing_the_lease_does_not_disturb_a_pause(owner, monkeypatch):
    real_pause = runs.pause

    async def slow_pause(*args):
        await asyncio.sleep(0.2)
        return await real_pause(*args)

    monkeypatch.setattr(runs, "pause", slow_pause)
    monkeypatch.setattr("agentforge.workflows.executor._RENEW_SECONDS", 0)
    monkeypatch.setattr("agentforge.workflows.executor._POLL_SECONDS", 0.01)
    run = await execute(owner, chain(start(), approval()))
    assert run["status"] == "waiting_approval"


async def test_an_agent_pause_continues_through_the_queue(owner, guarded, drain):
    """Uses the mock provider, so the worker takes every step by itself."""
    agent, _ = await create_agent(owner, tools=["calculator"])
    text = '/tool calculator {"expression": "1"}'
    definition = chain(
        start(), node("agent", agent_version_id=agent["latest_version_id"], input=text)
    )
    run = await begin(owner, await save(owner, definition))
    await drain()
    [request] = await pending(owner)
    await decide(owner, request["id"])
    await drain()
    assert (await _get(owner, f"/workflow-runs/{run['id']}"))["status"] == "succeeded"
    assert len(guarded.calls) == 1


async def test_secrets_in_arguments_are_hidden_from_the_reviewer(owner, guarded):
    secret = "sk-" + "a1B2" * 10
    run = await execute(owner, chain(start("q"), tool(expression="{{ input.q }}")), {"q": secret})
    assert run["status"] == "waiting_approval"
    [request] = await pending(owner)
    assert secret not in json.dumps(request)
    await decide(owner, request["id"])
    assert (await advance(owner, run))["status"] == "succeeded"
    assert guarded.calls == [{"expression": secret}]


async def test_execution_code_has_no_way_to_approve(owner, guarded):
    """Without a decision, neither a worker nor a repeated job gets past the request."""
    run, request, provider = await _paused(owner, says("Done"))
    await RunExecutor(owner.org_id, UUID(run["id"]), provider).execute()
    await expire(owner.org_id, UUID(request["id"]))
    await resume_agent(owner, run["id"], request["id"], provider)
    assert (await _get(owner, f"/agent-runs/{run['id']}"))["status"] == "waiting_approval"
    assert guarded.calls == []
