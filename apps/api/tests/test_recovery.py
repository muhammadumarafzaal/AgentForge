"""Work that the queue has lost. Emptying the queue stands for a Redis without its data."""

from datetime import timedelta
from uuid import UUID

import pytest
from arq.worker import Worker

from agentforge.execution.queue import get_queue
from agentforge.services import approvals
from agentforge.services.recovery import requeue_stranded
from agentforge.worker import WorkerSettings
from tests import evaluation_support, workflow_support
from tests.assistant_support import ask, enable
from tests.conftest import create_agent, owner_connection
from tests.support import start
from tests.test_knowledge import create_base, post_file
from tests.workflow_support import approval, chain, decide, pending, save

NOW = timedelta(0)


@pytest.fixture(autouse=True)
async def _nothing_left_over(_connections):
    """Other tests leave runs that nobody finished, which would be found here."""
    connection = await owner_connection()
    for table in ("agent_runs", "workflow_runs", "experiments", "assistant_runs"):
        await connection.execute(
            f"UPDATE {table} SET status = 'cancelled' "  # noqa: S608
            "WHERE status IN ('queued', 'running', 'waiting_approval')"
        )
    await connection.execute(
        "UPDATE documents SET status = 'failed' WHERE status IN ('pending', 'processing')"
    )
    await connection.close()


@pytest.fixture(autouse=True)
async def lose_queue(monkeypatch, _nothing_left_over):
    async def no_expiry(*_args) -> None:
        return None

    # A burst worker would wait until the approvals expire.
    monkeypatch.setattr(approvals, "enqueue_expiry", no_expiry)
    await get_queue().flushdb()
    return get_queue().flushdb


async def work() -> int:
    """Run what is queued. Returns the number of jobs."""
    worker = Worker(
        functions=WorkerSettings.functions, redis_pool=get_queue(), burst=True, poll_delay=0.05
    )
    await worker.async_run()
    assert worker.jobs_failed == 0
    return worker.jobs_complete


async def change(statement: str, item: dict) -> None:
    connection = await owner_connection()
    await connection.execute(statement, UUID(item["id"]))
    await connection.close()


async def test_a_lost_question_to_an_assistant_does_not_block_its_conversation(owner, lose_queue):
    await enable(owner)
    asked = await ask(owner, "Hello")
    statement = "UPDATE assistant_runs SET status = 'running', started_at = now() WHERE id = $1"
    await change(statement, asked)
    await lose_queue()

    await requeue_stranded()
    assert await work() == 0

    await requeue_stranded(NOW)
    assert await work() == 1
    turn = (await owner.client.get(f"/assistant/runs/{asked['id']}")).json()
    assert (turn["status"], turn["error_code"]) == ("failed", "worker_lost")


async def test_everything_that_was_queued_is_queued_again(owner, lose_queue):
    agent, _ = await create_agent(owner)
    run = await start(owner, agent)
    flow = await workflow_support.begin(owner, await save(owner, chain(workflow_support.start())))
    response = await post_file(owner, await create_base(owner), "note.md", b"# Note\n\nHello")
    document = response.json()
    dataset = await evaluation_support.create_dataset(owner, ["Hi"])
    experiment = await evaluation_support.begin(owner, dataset, [agent])
    paths = [
        f"/agent-runs/{run['id']}",
        f"/workflow-runs/{flow['id']}",
        f"/documents/{document['id']}",
        f"/experiments/{experiment['id']}",
    ]
    await lose_queue()

    await requeue_stranded()
    assert await work() == 0, "Nothing is old enough to be given up."

    await requeue_stranded(NOW)
    assert await work() == 4
    found = [(await owner.client.get(path)).json()["status"] for path in paths]
    assert found == ["succeeded", "succeeded", "ready", "completed"]
    await requeue_stranded(NOW)
    assert await work() == 0


async def test_what_is_still_queued_is_not_queued_twice(owner):
    agent, _ = await create_agent(owner)
    await start(owner, agent)
    await requeue_stranded(NOW)
    assert await work() == 1


async def test_a_run_without_its_worker_fails_instead_of_running_twice(owner, lose_queue):
    agent, _ = await create_agent(owner)
    run = await start(owner, agent)
    await lose_queue()
    await change(
        "UPDATE agent_runs SET status = 'running', started_at = now() - interval '1 hour' "
        "WHERE id = $1",
        run,
    )
    await requeue_stranded()
    assert await work() == 1
    found = (await owner.client.get(f"/agent-runs/{run['id']}")).json()
    assert (found["status"], found["error_code"]) == ("failed", "worker_lost")


async def test_an_abandoned_workflow_goes_on_without_waiting_for_the_queue(owner, lose_queue):
    run = await workflow_support.begin(owner, await save(owner, chain(workflow_support.start())))
    await lose_queue()
    await change(
        "UPDATE workflow_runs SET status = 'running', started_at = now(), "
        "lease_expires_at = now() - interval '2 minutes' WHERE id = $1",
        run,
    )
    await requeue_stranded()
    await work()
    assert (await owner.client.get(f"/workflow-runs/{run['id']}")).json()["status"] == "succeeded"


async def test_a_decision_that_was_not_queued_takes_effect(owner, lose_queue):
    definition = chain(workflow_support.start(), approval())
    run = await workflow_support.execute(owner, definition)
    assert run["status"] == "waiting_approval"
    [request] = await pending(owner)
    assert (await decide(owner, request["id"])).status_code == 200
    await lose_queue()

    await requeue_stranded(NOW)
    await work()
    assert (await owner.client.get(f"/workflow-runs/{run['id']}")).json()["status"] == "succeeded"


async def test_an_approval_expires_without_its_job(owner):
    run = await workflow_support.execute(owner, chain(workflow_support.start(), approval()))
    [request] = await pending(owner)
    await requeue_stranded(NOW)
    assert len(await pending(owner)) == 1

    await change(
        "UPDATE approvals SET expires_at = now() - interval '1 hour' WHERE id = $1", request
    )
    await requeue_stranded()
    await work()
    assert await pending(owner) == []
    found = (await owner.client.get(f"/workflow-runs/{run['id']}")).json()
    assert (found["status"], found["error_code"]) == ("failed", "approval_rejected")
