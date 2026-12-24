import asyncio
import json
from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from arq.worker import Worker

from agentforge.core.logging import REDACTED
from agentforge.core.redis import get_redis
from agentforge.execution import events
from agentforge.execution.queue import get_queue
from agentforge.execution.runner import RunExecutor
from agentforge.gateway.types import (
    Completed,
    ErrorKind,
    Message,
    ProviderError,
    StopReason,
    TextDelta,
    ToolCall,
    Usage,
)
from agentforge.worker import WorkerSettings
from tests.conftest import create_agent, create_provider


def says(text: str, usage: Usage = Usage(10, 5)):
    return [TextDelta(text), Completed(Message("assistant", text), StopReason.END, usage)]


def calls(name: str, arguments: dict | None, stop: StopReason = StopReason.TOOL_USE):
    call = ToolCall("call-1", name, arguments)
    return [Completed(Message("assistant", "", (call,)), stop, Usage(10, 5))]


class ScriptedProvider:
    """Plays back one scripted turn per model call and records the requests it receives."""

    def __init__(self, *turns) -> None:
        self.turns = list(turns)
        self.requests = []

    def __call__(self, kind, **_):
        return self

    async def aclose(self) -> None:
        return None

    async def stream(self, request):
        self.requests.append(request)
        turn = self.turns.pop(0) if len(self.turns) > 1 else self.turns[0]
        for step in turn if isinstance(turn, list) else [turn]:
            if isinstance(step, Exception):
                raise step
            if isinstance(step, float):
                await asyncio.sleep(step)
            else:
                yield step


async def start(account, agent, text="Hello", **headers) -> dict:
    response = await account.client.post(
        "/agent-runs", json={"agent_id": agent["id"], "input": text}, headers=headers
    )
    assert response.status_code == 202, response.text
    return response.json()


async def execute(account, agent, provider, text="Hello") -> dict:
    run = await start(account, agent, text)
    await RunExecutor(account.org_id, UUID(run["id"]), provider).execute()
    return (await account.client.get(f"/agent-runs/{run['id']}")).json()


async def test_run_through_the_real_queue_and_worker(owner):
    """The complete path: API, Redis queue, arq worker, LangGraph, database, event stream."""
    agent, _ = await create_agent(owner, tools=["calculator"])
    run = await start(owner, agent, '/tool calculator {"expression": "6 * 7"}')
    assert run["status"] == "queued"
    worker = Worker(
        functions=WorkerSettings.functions, redis_pool=get_queue(), burst=True, poll_delay=0.05
    )
    await worker.async_run()

    done = (await owner.client.get(f"/agent-runs/{run['id']}")).json()
    assert done["status"] == "succeeded", done
    assert done["is_mock"] is True
    assert done["output"].startswith("[Mock response")
    assert done["output"].endswith("42")
    assert [i["iteration"] for i in done["model_invocations"]] == [1, 2]
    assert done["tool_executions"][0]["output"] == "42"
    assert float(done["cost_usd"]) == 0

    stream = await owner.client.get(f"/agent-runs/{run['id']}/events")
    assert stream.headers["content-type"].startswith("text/event-stream")
    names = [line[7:] for line in stream.text.splitlines() if line.startswith("event: ")]
    assert names[0] == "run.started"
    assert names[-1] == "run.succeeded"
    assert "tool.completed" in names
    overview = (await owner.client.get("/overview")).json()
    assert (overview["runs"], overview["succeeded"], overview["agents"]) == (1, 1, 1)
    assert overview["daily"][-1]["succeeded"] == 1


async def test_overview_groups_runs_by_day_in_the_requested_time_zone(owner):
    agent, _ = await create_agent(owner)
    await execute(owner, agent, ScriptedProvider(says("Hi")))
    # These zones are 25 hours apart, so their current dates always differ.
    for zone in ("Pacific/Kiritimati", "Pacific/Pago_Pago"):
        response = await owner.client.get("/overview", params={"timezone": zone, "days": 2})
        daily = response.json()["daily"]
        assert daily[-1]["day"] == datetime.now(ZoneInfo(zone)).date().isoformat()
        assert [day["succeeded"] for day in daily] == [0, 1]
    for unknown in ("Mars/Olympus", "../etc/passwd"):
        response = await owner.client.get("/overview", params={"timezone": unknown})
        assert response.status_code == 422


async def test_stream_resumes_after_the_last_event_and_survives_expiry(owner):
    agent, _ = await create_agent(owner)
    run = await execute(owner, agent, ScriptedProvider(says("Hi")))
    url = f"/agent-runs/{run['id']}/events"
    full = (await owner.client.get(url)).text
    ids = [line[4:] for line in full.splitlines() if line.startswith("id: ")]
    resumed = (await owner.client.get(url, headers={"Last-Event-ID": ids[-2]})).text
    assert resumed.count("event: ") == 1
    assert "run.succeeded" in resumed
    await get_redis().delete(f"run:{run['id']}:events")
    expired = (await owner.client.get(url)).text
    data = next(line[6:] for line in expired.splitlines() if line.startswith("data: "))
    assert json.loads(data)["output"] == "Hi"


async def test_transient_errors_are_retried_and_every_attempt_is_recorded(owner):
    agent, _ = await create_agent(owner)
    provider = ScriptedProvider(ProviderError(ErrorKind.RATE_LIMIT, "slow down"), says("Hi"))
    run = await execute(owner, agent, provider)
    assert run["status"] == "succeeded"
    assert [(i["attempt"], i["status"]) for i in run["model_invocations"]] == [
        (1, "failed"),
        (2, "succeeded"),
    ]


async def test_permanent_errors_are_not_retried_and_secrets_are_redacted(owner):
    agent, _ = await create_agent(owner)
    provider = ScriptedProvider(ProviderError(ErrorKind.AUTH, "Bad key sk-proj-abcdef123456"))
    run = await execute(owner, agent, provider)
    assert (run["status"], run["error_code"]) == ("failed", "provider_auth")
    assert run["error_message"] == f"Bad key {REDACTED}"
    assert len(run["model_invocations"]) == 1


async def test_failure_after_text_was_streamed_is_not_retried(owner):
    agent, _ = await create_agent(owner)
    broken = [TextDelta("Hel"), ProviderError(ErrorKind.BAD_OUTPUT, "cut off")]
    provider = ScriptedProvider(broken, says("Hello"))
    run = await execute(owner, agent, provider)
    assert run["error_code"] == "provider_bad_output"
    assert len(provider.requests) == 1


async def test_fallback_and_cost_aware_routing(owner):
    second = await create_provider(owner, name="Cheap", kind="openai", api_key="sk-test-key-123")
    for model, price in (("large", 10), ("small", 1)):
        await owner.client.post(
            "/models",
            json={
                "provider_id": second["id"],
                "model": model,
                "input_price": price,
                "output_price": price,
            },
        )
    ref = {"provider_id": second["id"]}
    model = {"primary": ref | {"model": "large"}, "fallbacks": [ref | {"model": "small"}]}

    agent, _ = await create_agent(owner, model=model)
    down = ProviderError(ErrorKind.INVALID_REQUEST, "no such model")
    provider = ScriptedProvider(down, says("Hi", Usage(1_000_000, 0)))
    run = await execute(owner, agent, provider)
    assert [r.model for r in provider.requests] == ["large", "small"]
    assert float(run["cost_usd"]) == 1
    assert run["is_mock"] is False

    cheap_agent, _ = await create_agent(
        owner, name="Cheap", model=model | {"routing": "lowest_cost"}
    )
    provider = ScriptedProvider(says("Hi"))
    await execute(owner, cheap_agent, provider)
    assert [r.model for r in provider.requests] == ["small"]


async def test_unpriced_model_reports_unknown_cost(owner):
    provider = await create_provider(owner, name="X", kind="openai", api_key="sk-test-key-123")
    await owner.client.post("/models", json={"provider_id": provider["id"], "model": "new"})
    model = {"primary": {"provider_id": provider["id"], "model": "new"}}
    agent, _ = await create_agent(owner, model=model)
    run = await execute(owner, agent, ScriptedProvider(says("Hi")))
    assert run["status"] == "succeeded"
    assert run["cost_usd"] is None
    assert (await owner.client.get("/overview")).json()["unpriced_runs"] == 1


@pytest.mark.parametrize(
    ("name", "arguments", "expected"),
    [
        ("current_time", {}, "is not available to this agent"),
        ("calculator", None, "not a valid JSON object"),
        ("calculator", {"wrong": 1}, "Invalid arguments"),
    ],
)
async def test_bad_tool_calls_are_blocked_and_reported_to_the_model(
    owner, name, arguments, expected
):
    agent, _ = await create_agent(owner, tools=["calculator"])
    provider = ScriptedProvider(calls(name, arguments), says("Sorry"))
    run = await execute(owner, agent, provider)
    assert run["status"] == "succeeded"
    assert run["tool_executions"][0]["status"] == "failed"
    result = provider.requests[1].messages[-1]
    assert result.is_error
    assert expected in result.content


async def test_truncated_tool_call_is_never_executed(owner):
    agent, _ = await create_agent(owner, tools=["calculator"])
    cut_off = calls("calculator", {"expression": "1"}, StopReason.MAX_TOKENS)
    run = await execute(owner, agent, ScriptedProvider(cut_off))
    assert run["error_code"] == "output_limit"
    assert run["tool_executions"] == []


async def test_iteration_and_token_limits_stop_a_looping_agent(owner):
    looping = calls("calculator", {"expression": "1"})
    agent, _ = await create_agent(owner, tools=["calculator"], limits={"max_iterations": 3})
    run = await execute(owner, agent, ScriptedProvider(looping))
    assert (run["error_code"], run["iterations"]) == ("iteration_limit", 3)
    frugal, _ = await create_agent(
        owner, name="Frugal", tools=["calculator"], limits={"max_total_tokens": 100}
    )
    run = await execute(owner, frugal, ScriptedProvider(looping))
    assert (run["error_code"], run["input_tokens"] + run["output_tokens"]) == ("token_limit", 105)


async def test_timeout(owner, monkeypatch):
    agent, _ = await create_agent(owner, limits={"timeout_seconds": 5})
    real_timeout = asyncio.timeout
    monkeypatch.setattr(
        "agentforge.execution.runner.asyncio.timeout", lambda seconds: real_timeout(seconds / 50)
    )
    run = await execute(owner, agent, ScriptedProvider([30.0, *says("late")]))
    assert (run["status"], run["error_code"]) == ("failed", "timeout")


async def test_cancel_running_and_queued_runs(owner):
    agent, _ = await create_agent(owner)
    run = await start(owner, agent)
    provider = ScriptedProvider([TextDelta("Thinking"), 30.0, *says("late")])
    task = asyncio.create_task(RunExecutor(owner.org_id, UUID(run["id"]), provider).execute())
    async with asyncio.timeout(10):
        async for event in events.follow(UUID(run["id"])):
            if event is not None and event.type == "text.delta":
                break
        cancel = f"/agent-runs/{run['id']}/cancel"
        assert (await owner.client.post(cancel)).status_code == 202
        await task
    assert (await owner.client.get(f"/agent-runs/{run['id']}")).json()["status"] == "cancelled"
    assert (await owner.client.post(cancel)).json()["error"]["code"] == "already_finished"

    queued = await start(owner, agent)
    cancelled = await owner.client.post(f"/agent-runs/{queued['id']}/cancel")
    assert cancelled.json()["status"] == "cancelled"
    untouched = ScriptedProvider(says("Hi"))
    await RunExecutor(owner.org_id, UUID(queued["id"]), untouched).execute()
    assert untouched.requests == []


async def test_redelivered_job_fails_the_run_instead_of_repeating_it(owner):
    agent, _ = await create_agent(owner)
    run = await start(owner, agent)
    provider = ScriptedProvider(says("Hi"))
    first = RunExecutor(owner.org_id, UUID(run["id"]), provider)
    assert await first._claim() is not None
    await RunExecutor(owner.org_id, UUID(run["id"]), provider).execute()
    done = (await owner.client.get(f"/agent-runs/{run['id']}")).json()
    assert done["error_code"] == "worker_lost"
    assert provider.requests == []


async def test_idempotency_key_returns_the_same_run(owner):
    agent, _ = await create_agent(owner)
    key = {"Idempotency-Key": "abc"}
    first = await start(owner, agent, **key)
    assert (await start(owner, agent, **key))["id"] == first["id"]
    other = await owner.client.post(
        "/agent-runs", json={"agent_id": agent["id"], "input": "different"}, headers=key
    )
    assert other.json()["error"]["code"] == "idempotency_mismatch"


async def test_run_uses_the_selected_version_not_the_latest(owner):
    agent, config = await create_agent(owner)
    await owner.client.post(
        f"/agents/{agent['id']}/versions", json={"config": config | {"system_prompt": "NEW"}}
    )
    response = await owner.client.post(
        "/agent-runs",
        json={
            "agent_id": agent["id"],
            "agent_version_id": agent["latest_version_id"],
            "input": "x",
        },
    )
    provider = ScriptedProvider(says("Hi"))
    await RunExecutor(owner.org_id, UUID(response.json()["id"]), provider).execute()
    assert provider.requests[0].system == config["system_prompt"]


async def test_runs_and_streams_are_isolated_between_organizations(owner, signup):
    agent, _ = await create_agent(owner)
    run = await execute(owner, agent, ScriptedProvider(says("Private")))
    outsider = await signup("Mallory")
    url = f"/agent-runs/{run['id']}"
    for response in (
        await outsider.client.get(url),
        await outsider.client.get(f"{url}/events"),
        await outsider.client.post(f"{url}/cancel"),
    ):
        assert response.status_code == 404
        assert "Private" not in response.text
    assert (await outsider.client.get("/agent-runs")).json()["total"] == 0


async def test_a_disabled_provider_is_not_used(owner):
    agent, config = await create_agent(owner)
    provider_id = config["model"]["primary"]["provider_id"]
    await owner.client.patch(f"/providers/{provider_id}", json={"enabled": False})
    provider = ScriptedProvider(says("Hi"))
    run = await execute(owner, agent, provider)
    assert run["error_code"] == "provider_invalid_request"
    assert provider.requests == []
