"""Conversations with the built-in assistants: who may ask, who answers, limits and privacy."""

import asyncio
import hashlib
import json
from uuid import UUID

import pytest
from arq.worker import Worker
from sqlalchemy import func, select, update
from sqlalchemy.exc import DBAPIError

from agentforge.assistants import executor
from agentforge.assistants.definitions import ASSISTANTS, HAND_OVER, LIMITS, MAX_HANDOVERS
from agentforge.assistants.toolkit import TOOLS
from agentforge.core.db import session_scope
from agentforge.execution import events
from agentforge.execution.queue import get_queue
from agentforge.gateway.types import ErrorKind, ProviderError, TextDelta
from agentforge.models import AssistantProposal, AssistantRun, AssistantThread, Base
from agentforge.worker import WorkerSettings
from tests.assistant_support import answer, ask, enable, execute, use
from tests.conftest import create_project, create_provider
from tests.evaluation_support import sql
from tests.support import ScriptedProvider, says

# Raise the version of an assistant together with its fingerprint here.
RELEASED = {
    "supervisor": (1, "350c6906ef7f"),
    "agent_builder": (1, "dd161ac18ba0"),
    "workflow_planner": (1, "10db4cbf0a81"),
    "evaluation_analyst": (1, "0bcd8d96fa97"),
    "observability_analyst": (1, "2baf58b6c816"),
    "knowledge_assistant": (1, "7ff06e212b15"),
}


def test_a_changed_assistant_gets_a_new_version():
    def fingerprint(assistant) -> str:
        specs = [HAND_OVER, *(TOOLS[name].spec for name in assistant.tools)]
        parts = [assistant.prompt, *((s.name, s.description, s.parameters) for s in specs)]
        return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:12]

    assert {a.key: (a.version, fingerprint(a)) for a in ASSISTANTS.values()} == RELEASED


async def test_assistants_need_a_real_provider_and_a_chosen_model(owner, join):
    client = owner.client

    async def status() -> str:
        return (await client.get("/assistant")).json()["status"]

    assert await status() == "no_real_provider"
    mock = await create_provider(owner)
    assert await status() == "no_real_provider"
    refused = await client.post("/assistant/messages", json={"input": "Hi"})
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "no_real_provider")
    # The mock would answer with canned text, so it cannot be chosen.
    refused = await client.put(
        "/assistant/model", json={"provider_id": mock["id"], "model": "mock-1"}
    )
    assert (refused.status_code, refused.json()["error"]["code"]) == (422, "mock_model")

    ref = await enable(owner)
    status_now = (await client.get("/assistant")).json()
    assert status_now["status"] == "ready"
    assert status_now["model"]["model"] == "real-1"
    assert len(status_now["assistants"]) == 6
    unknown = await client.put("/assistant/model", json=ref | {"model": "nope"})
    assert unknown.json()["error"]["code"] == "unknown_model"
    developer = await join(owner, "developer")
    assert (await developer.client.put("/assistant/model", json=ref)).status_code == 403

    await client.patch(f"/providers/{ref['provider_id']}", json={"enabled": False})
    assert await status() == "provider_disabled"
    refused = await client.post("/assistant/messages", json={"input": "Hi"})
    assert refused.json()["error"]["code"] == "provider_disabled"
    await client.delete(f"/providers/{ref['provider_id']}")
    assert await status() == "no_real_provider"
    actions = [
        e["action"] for e in (await client.get("/organizations/current/audit-logs")).json()["items"]
    ]
    assert "assistant.model_chosen" in actions


async def test_another_organization_cannot_be_given_our_model(owner, signup):
    ref = await enable(owner)
    other = await signup("Other")
    response = await other.client.put("/assistant/model", json=ref)
    assert response.status_code == 422


async def test_roles(owner, join):
    await enable(owner)
    viewer, evaluator = await join(owner, "viewer"), await join(owner, "evaluator")
    assert (await viewer.client.get("/assistant")).status_code == 200
    refused = await viewer.client.post("/assistant/messages", json={"input": "Hi"})
    assert refused.status_code == 403

    def suggestions(status: dict) -> list[str]:
        return [text for a in status["assistants"] for text in a["suggestions"]]

    drafting = "Build an agent that answers support questions"
    assert drafting in suggestions((await owner.client.get("/assistant")).json())
    assert drafting not in suggestions((await evaluator.client.get("/assistant")).json())

    provider = ScriptedProvider(says("Hello"))
    turn = await answer(evaluator, provider, assistant="agent_builder")
    assert turn["status"] == "succeeded"
    offered = {tool.name for tool in provider.requests[0].tools}
    assert "get_agent" in offered
    assert not any(name.startswith("propose_") for name in offered)


async def test_the_supervisor_hands_over_and_the_conversation_goes_on(owner):
    await enable(owner)
    await create_project(owner, "Billing")
    provider = ScriptedProvider(
        use("hand_over", assistant="agent_builder"), use("list_projects"), says("Which goal?")
    )
    first = await answer(owner, provider, "Build me an agent")
    assert first["status"] == "succeeded", first
    assert first["path"] == [
        {"assistant": "supervisor", "version": ASSISTANTS["supervisor"].version},
        {"assistant": "agent_builder", "version": ASSISTANTS["agent_builder"].version},
    ]
    assert (first["question"], first["answer"]) == ("Build me an agent", "Which goal?")
    assert [(c["assistant"], c["tool_name"]) for c in first["tool_calls"]] == [
        ("supervisor", "hand_over"),
        ("agent_builder", "list_projects"),
    ]
    assert "Billing" in first["tool_calls"][1]["output"]
    supervisor, builder, _ = provider.requests
    assert [tool.name for tool in supervisor.tools] == ["hand_over"]
    assert supervisor.system.startswith("You are the Platform Supervisor")
    assert builder.system.startswith("You are the Agent Builder")
    # The specialist gets the question itself, not the routing before it.
    assert [m.content for m in builder.messages] == ["Build me an agent"]

    provider = ScriptedProvider(says("Fine"))
    second = await answer(owner, provider, "Support", thread_id=first["thread_id"])
    assert [step["assistant"] for step in second["path"]] == ["agent_builder"]
    assert [m.content for m in provider.requests[0].messages] == [
        "Build me an agent",
        "Which goal?",
        "Support",
    ]
    thread = (await owner.client.get(f"/assistant/threads/{first['thread_id']}")).json()
    assert thread["title"] == "Build me an agent"
    assert [turn["question"] for turn in thread["turns"]] == ["Build me an agent", "Support"]


async def test_handing_over_in_circles_ends(owner):
    await enable(owner)
    there = use("hand_over", assistant="agent_builder")
    back = use("hand_over", assistant="workflow_planner")
    provider = ScriptedProvider(there, back, there, says("Done"))
    turn = await answer(owner, provider)
    assert len(turn["path"]) == MAX_HANDOVERS + 1
    assert [c["status"] for c in turn["tool_calls"]] == ["succeeded", "succeeded", "failed"]
    assert turn["answer"] == "Done"


async def test_a_question_goes_through_the_real_queue_and_worker(owner):
    """The model server is not there, so the turn ends with the reason and no invented answer."""
    provider = await create_provider(owner, "ollama", base_url="http://localhost:11434")
    ref = {"provider_id": provider["id"], "model": "no-such-model"}
    assert (await owner.client.post("/models", json=ref)).status_code == 201
    assert (await owner.client.put("/assistant/model", json=ref)).status_code == 200
    run = await ask(owner)
    worker = Worker(
        functions=WorkerSettings.functions, redis_pool=get_queue(), burst=True, poll_delay=0.05
    )
    await worker.async_run()
    done = (await owner.client.get(f"/assistant/runs/{run['id']}")).json()
    assert done["status"] == "failed"
    assert done["error_code"].startswith("provider_")
    assert done["answer"] is None


async def test_the_stream_belongs_to_the_person_who_asked(owner, join, signup):
    await enable(owner)
    developer = await join(owner, "developer")
    provider = ScriptedProvider(use("hand_over", assistant="agent_builder"), says("Private words"))
    turn = await answer(developer, provider)
    stream = (await developer.client.get(f"/assistant/runs/{turn['id']}/events")).text
    names = [line[7:] for line in stream.splitlines() if line.startswith("event: ")]
    assert names[0] == "run.started"
    assert "assistant.selected" in names
    assert names[-1] == "run.succeeded"
    assert "Private words" in stream

    outsider = await signup("Mallory")
    for account in (owner, outsider):
        for path in (
            f"runs/{turn['id']}",
            f"runs/{turn['id']}/events",
            f"threads/{turn['thread_id']}",
        ):
            assert (await account.client.get(f"/assistant/{path}")).status_code == 404
        assert (await account.client.get("/assistant/threads")).json()["items"] == []
        cancel = await account.client.post(f"/assistant/runs/{turn['id']}/cancel")
        assert cancel.status_code == 404
        delete = await account.client.delete(f"/assistant/threads/{turn['thread_id']}")
        assert delete.status_code == 404
    # Going on with someone else's conversation would show the model what it contains.
    continued = await owner.client.post(
        "/assistant/messages", json={"input": "And?", "thread_id": turn["thread_id"]}
    )
    assert continued.status_code == 404


async def test_the_database_hides_and_encrypts_conversations(owner, join):
    await enable(owner)
    developer = await join(owner, "developer")
    turn = await answer(developer, ScriptedProvider(says("The code is 4711")), "What is the code?")
    run_id = UUID(turn["id"])
    async with session_scope(org_id=owner.org_id, user_id=owner.user_id) as session:
        for model in (AssistantRun, AssistantThread, AssistantProposal):
            assert await session.scalar(select(func.count()).select_from(model)) == 0
        changed = await session.execute(
            update(AssistantRun).where(AssistantRun.id == run_id).values(iterations=99)
        )
        assert changed.rowcount == 0
    async with session_scope(org_id=developer.org_id, user_id=developer.user_id) as session:
        assert await session.get(AssistantRun, run_id) is not None
        with pytest.raises(DBAPIError, match="permission denied"):
            await session.execute(update(AssistantProposal).values(payload=b"other"))
    [row] = await sql("SELECT question, answer FROM assistant_runs WHERE id = $1", run_id)
    assert b"code" not in row["question"]
    assert b"4711" not in row["answer"]
    # The key rotation finds columns by this mark.
    tables = Base.metadata.tables
    for name in ("title",), ("question", "answer"), ("content",), ("payload",):
        owners = [t for t in tables.values() if t.name.startswith("assistant_")]
        marked = [t.c[c].info.get("encrypted") for t in owners for c in name if c in t.c]
        assert marked and all(marked)


async def test_conversations_stay_out_of_run_history_but_count_as_usage(owner):
    await enable(owner)
    turn = await answer(owner, ScriptedProvider(says("Hi")))
    assert (turn["input_tokens"], turn["output_tokens"]) == (10, 5)
    assert turn["cost_usd"] is None  # The model has no price, which is not free.
    assert (await owner.client.get("/agent-runs")).json()["total"] == 0
    assert (await owner.client.get("/overview")).json()["runs"] == 0
    usage = (await owner.client.get("/usage")).json()
    assert usage["daily"][-1]["runs"] == 1
    assert usage["daily"][-1]["tokens"] == 15
    assert usage["unpriced_calls"] == 1
    assert usage["agents"] == []


async def _limit(owner, **limits) -> None:
    names = ("concurrent_runs", "daily_runs", "monthly_runs", "monthly_tokens", "monthly_cost_usd")
    body = {f"max_{name}": limits.get(name) for name in names}
    assert (await owner.client.put("/usage/limits", json=body)).status_code == 200


async def test_quotas_apply_to_questions(owner, join):
    await enable(owner)
    developer = await join(owner, "developer")
    await _limit(owner, concurrent_runs=1)
    waiting = await ask(developer)
    # Counted although the owner cannot see the conversation of the developer.
    refused = await owner.client.post("/assistant/messages", json={"input": "Hi"})
    assert (refused.status_code, refused.json()["error"]["code"]) == (429, "quota_exceeded")
    assert (await owner.client.get("/assistant/threads")).json()["total"] == 0
    await execute(developer, waiting, ScriptedProvider(says("Hi")))
    await ask(owner)
    await _limit(owner, daily_runs=2)
    refused = await owner.client.post("/assistant/messages", json={"input": "Hi"})
    assert refused.json()["error"]["details"]["limit"] == "max_daily_runs"


async def test_one_question_at_a_time_stop_and_delete(owner):
    await enable(owner)
    waiting = await ask(owner)
    thread = waiting["thread_id"]
    busy = await owner.client.post("/assistant/messages", json={"input": "2", "thread_id": thread})
    assert (busy.status_code, busy.json()["error"]["code"]) == (409, "thread_busy")
    assert (await owner.client.delete(f"/assistant/threads/{thread}")).status_code == 409
    stopped = await owner.client.post(f"/assistant/runs/{waiting['id']}/cancel")
    assert stopped.json()["status"] == "cancelled"
    provider = ScriptedProvider(says("Too late"))
    assert (await execute(owner, waiting, provider))["status"] == "cancelled"
    assert provider.requests == []
    again = await owner.client.post(f"/assistant/runs/{waiting['id']}/cancel")
    assert again.json()["error"]["code"] == "already_finished"

    turn = await answer(owner, ScriptedProvider(says("Hi")), thread_id=thread)
    assert (await owner.client.delete(f"/assistant/threads/{thread}")).status_code == 204
    assert (await owner.client.get(f"/assistant/runs/{turn['id']}")).status_code == 404
    left = await sql(
        "SELECT 1 FROM model_invocations WHERE assistant_run_id = $1", UUID(turn["id"])
    )
    assert left == []


async def test_stopping_an_answer_in_progress(owner):
    await enable(owner)
    run = await ask(owner)
    slow = ScriptedProvider([TextDelta("Let me"), 30.0, *says("think")])
    task = asyncio.create_task(execute(owner, run, slow))
    async for _ in events.follow(UUID(run["id"]), "0"):
        if slow.requests:
            break
    await owner.client.post(f"/assistant/runs/{run['id']}/cancel")
    done = await asyncio.wait_for(task, 10)
    assert (done["status"], done["answer"]) == ("cancelled", None)


async def test_limits_on_steps_and_time(owner, monkeypatch):
    await enable(owner)
    provider = ScriptedProvider(use("hand_over", assistant="agent_builder"), use("list_projects"))
    turn = await answer(owner, provider)
    assert (turn["status"], turn["error_code"]) == ("failed", "iteration_limit")
    # The steps of all assistants count together.
    assert len(provider.requests) == LIMITS.max_iterations
    monkeypatch.setattr(executor, "LIMITS", LIMITS.model_copy(update={"timeout_seconds": 0.3}))
    turn = await answer(owner, ScriptedProvider([30.0, *says("Late")]))
    assert turn["error_code"] == "timeout"
    tight = LIMITS.model_copy(update={"max_total_tokens": 15})
    monkeypatch.setattr(executor, "LIMITS", tight)
    turn = await answer(owner, ScriptedProvider(use("hand_over", assistant="agent_builder")))
    assert turn["error_code"] == "token_limit"


async def test_a_provider_failure_is_shown_and_left_out_of_the_conversation(owner):
    await enable(owner)
    down = ScriptedProvider(ProviderError(ErrorKind.AUTH, "Bad key sk-proj-abcdef123456"))
    failed = await answer(owner, down, "First")
    assert (failed["status"], failed["error_code"]) == ("failed", "provider_auth")
    assert failed["error_message"] == "Bad key [redacted]"
    provider = ScriptedProvider(says("Hi"))
    await answer(owner, provider, "Second", thread_id=failed["thread_id"])
    assert [m.content for m in provider.requests[0].messages] == ["Second"]
    empty = await answer(owner, ScriptedProvider(says("  ")))
    assert empty["error_code"] == "empty_answer"


async def test_rights_are_read_when_the_question_is_answered(owner, join):
    await enable(owner)
    developer = await join(owner, "developer")
    path = f"/organizations/current/members/{developer.user_id}"
    run = await ask(developer)
    assert (await owner.client.patch(path, json={"role": "viewer"})).status_code == 204
    provider = ScriptedProvider(says("Hi"))
    await executor.AssistantExecutor(
        developer.org_id, developer.user_id, UUID(run["id"]), provider
    ).execute()
    [row] = await sql(
        "SELECT status, error_code FROM assistant_runs WHERE id = $1", UUID(run["id"])
    )
    assert tuple(row) == ("failed", "access_lost")
    assert provider.requests == []


async def test_a_member_who_was_removed_gets_no_answer(owner, join):
    await enable(owner)
    developer = await join(owner, "developer")
    run = await ask(developer)
    path = f"/organizations/current/members/{developer.user_id}"
    assert (await owner.client.delete(path)).status_code == 204
    provider = ScriptedProvider(says("Hi"))
    await executor.AssistantExecutor(
        developer.org_id, developer.user_id, UUID(run["id"]), provider
    ).execute()
    [row] = await sql("SELECT error_code FROM assistant_runs WHERE id = $1", UUID(run["id"]))
    assert row["error_code"] == "access_lost"
    assert provider.requests == []


async def test_a_redelivered_job_is_not_repeated(owner):
    await enable(owner)
    run = await ask(owner)
    await sql("UPDATE assistant_runs SET status = 'running' WHERE id = $1", UUID(run["id"]))
    provider = ScriptedProvider(says("Hi"))
    done = await execute(owner, run, provider)
    assert (done["status"], done["error_code"]) == ("failed", "worker_lost")
    assert provider.requests == []
