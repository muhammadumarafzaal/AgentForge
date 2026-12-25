import asyncio
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from agentforge.core.db import session_scope
from agentforge.execution.runner import RunExecutor
from agentforge.gateway.types import ErrorKind, ProviderError, Usage
from agentforge.models import AgentRun, EmbeddingInvocation, ModelInvocation, UsageDay
from agentforge.services.usage import Period
from agentforge.workflows.nodes import tool as tool_node
from tests.conftest import API_ROOT, create_agent, create_provider, owner_connection
from tests.deployment_support import call, call_and_execute, caller, create_key, deploy
from tests.support import ScriptedProvider, calls, execute, says, start
from tests.test_knowledge import create_base
from tests.workflow_support import (
    Crash,
    FakeTool,
    abandon,
    advance,
    begin,
    chain,
    mock_model,
    node,
    save,
    tool,
)
from tests.workflow_support import start as flow_start

NO_LIMITS = {
    "max_concurrent_runs": None,
    "max_daily_runs": None,
    "max_monthly_runs": None,
    "max_monthly_tokens": None,
    "max_monthly_cost_usd": None,
}


async def set_limits(account, **limits) -> dict:
    response = await account.client.put("/usage/limits", json=NO_LIMITS | limits)
    assert response.status_code == 200, response.text
    return response.json()


async def usage(account) -> dict:
    body = (await account.client.get("/usage")).json()
    return body | {"limits": {limit["name"]: limit for limit in body["limits"]}}


async def try_run(account, agent, **headers):
    return await account.client.post(
        "/agent-runs", json={"agent_id": agent["id"], "input": "Hi"}, headers=headers
    )


async def priced_model(account, price: int | None) -> dict:
    provider = await create_provider(
        account, name=f"P{price}", kind="openai", api_key="sk-test-key-123"
    )
    body = {"provider_id": provider["id"], "model": "m", "input_price": price}
    await account.client.post("/models", json=body | {"output_price": price})
    return {"primary": {"provider_id": provider["id"], "model": "m"}}


def plans(*arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603
        [sys.executable, "scripts/plans.py", *arguments],
        cwd=API_ROOT,
        capture_output=True,
        text=True,
    )


async def test_usage_equals_the_sum_of_runs(app, owner):
    """Retries, failures, tool loops, unpriced models, cancelled runs and API calls, once each."""
    mock, _ = await create_agent(owner, tools=["calculator"])
    priced, _ = await create_agent(owner, name="Priced", model=await priced_model(owner, 1))
    unpriced, _ = await create_agent(owner, name="New", model=await priced_model(owner, None))
    looping = ScriptedProvider(calls("calculator", {"expression": "1"}), says("Done"))
    await execute(owner, mock, looping)
    flaky = ScriptedProvider(ProviderError(ErrorKind.RATE_LIMIT, "slow"), says("Hi"))
    await execute(owner, mock, flaky)
    await execute(owner, mock, ScriptedProvider(ProviderError(ErrorKind.AUTH, "no")))
    await execute(owner, priced, ScriptedProvider(says("Hi", Usage(500_000, 250_000))))
    await execute(owner, unpriced, ScriptedProvider(says("Hi", Usage(70, 30))))
    cancelled = await start(owner, mock)
    await owner.client.post(f"/agent-runs/{cancelled['id']}/cancel")
    await deploy(owner, mock)
    client = caller(app, (await create_key(owner))["key"])
    header = {"headers": {"Idempotency-Key": "once"}}
    await call_and_execute(client, owner, ScriptedProvider(says("Hi")), **header)
    await call(client, **header)

    async with session_scope(org_id=owner.org_id) as session:
        day = await session.scalar(select(UsageDay))
        runs = (
            await session.execute(
                select(
                    func.count(),
                    func.sum(AgentRun.input_tokens),
                    func.sum(AgentRun.output_tokens),
                    func.sum(AgentRun.cost_usd),
                )
            )
        ).one()
        invoked = (
            await session.execute(
                select(func.sum(ModelInvocation.input_tokens), func.sum(ModelInvocation.cost_usd))
            )
        ).one()
    assert (day.runs, day.input_tokens, day.output_tokens, day.cost_usd) == tuple(runs)
    assert (day.input_tokens, day.cost_usd) == tuple(invoked)
    assert (day.runs, day.cost_usd, day.unpriced_calls) == (7, Decimal("0.75"), 1)

    shown = await usage(owner)
    assert Decimal(shown["limits"]["max_monthly_runs"]["used"]) == 7
    assert Decimal(shown["limits"]["max_concurrent_runs"]["used"]) == 0
    assert shown["daily"][-1]["tokens"] == day.input_tokens + day.output_tokens
    assert shown["unpriced_calls"] == 1
    agents = {row["agent_name"]: row for row in shown["agents"]}
    assert sum(row["runs"] for row in agents.values()) == 7
    assert (agents["New"]["unpriced_runs"], agents["Priced"]["unpriced_runs"]) == (1, 0)


async def test_a_daily_limit_applies_to_people_and_keys_alike(app, owner):
    agent, _ = await create_agent(owner)
    await deploy(owner, agent)
    client = caller(app, (await create_key(owner))["key"])
    await set_limits(owner, max_daily_runs=2)
    assert (await try_run(owner, agent, **{"Idempotency-Key": "a"})).status_code == 202
    assert (await call(client)).status_code == 202
    midnight = Period.at(datetime.now(UTC)).day_ends
    for response in (await try_run(owner, agent), await call(client)):
        assert response.status_code == 429
        error = response.json()["error"]
        assert error["code"] == "quota_exceeded"
        assert f"{midnight:%Y-%m-%d at 00:00} UTC" in error["message"]
        assert error["details"]["limit"] == "max_daily_runs"
        assert 0 < int(response.headers["retry-after"]) <= 86_401
    # Repeating an accepted request is not a new run.
    assert (await try_run(owner, agent, **{"Idempotency-Key": "a"})).status_code == 202
    assert Decimal((await usage(owner))["limits"]["max_daily_runs"]["used"]) == 2


async def test_concurrent_requests_cannot_pass_a_limit_together(app, owner):
    agent, _ = await create_agent(owner)
    await deploy(owner, agent)
    client = caller(app, (await create_key(owner))["key"])
    await set_limits(owner, max_monthly_runs=5)
    responses = await asyncio.gather(
        *(try_run(owner, agent) for _ in range(8)), *(call(client) for _ in range(8))
    )
    assert sorted(r.status_code for r in responses) == [202] * 5 + [429] * 11
    assert (await owner.client.get("/agent-runs")).json()["total"] == 5


async def test_the_concurrency_limit_frees_up_when_a_run_ends(owner):
    agent, _ = await create_agent(owner)
    await set_limits(owner, max_concurrent_runs=1)
    first = await start(owner, agent)
    refused = await try_run(owner, agent)
    assert refused.status_code == 429
    assert "in progress" in refused.json()["error"]["message"]
    assert refused.json()["error"]["details"]["resets_at"] is None
    provider = ScriptedProvider(says("Hi"))
    await RunExecutor(owner.org_id, UUID(first["id"]), provider).execute()
    assert (await try_run(owner, agent)).status_code == 202
    # Concurrency is not worth a notice on every page.
    assert (await owner.client.get("/usage/alerts")).json() == []


async def test_a_workflow_run_counts_once_with_everything_it_used(owner):
    """The agent inside it is no second run, but what its models and searches used is counted."""
    agent, _ = await create_agent(owner)
    base = await create_base(owner)
    flow = await save(
        owner,
        chain(
            flow_start(),
            node("retriever", knowledge_base_id=base["id"], query="refund"),
            node("llm", model=await mock_model(owner), prompt="Hi"),
            node("agent", agent_version_id=agent["latest_version_id"], input="Go"),
        ),
    )
    await set_limits(owner, max_daily_runs=2, max_concurrent_runs=1)
    first = await begin(owner, flow, **{"Idempotency-Key": "a"})

    async def refused() -> str:
        body = {"workflow_id": flow["id"], "input": {}}
        response = await owner.client.post("/workflow-runs", json=body)
        assert response.status_code == 429, response.text
        return response.json()["error"]["details"]["limit"]

    assert await refused() == "max_concurrent_runs"
    assert (await try_run(owner, agent)).status_code == 429
    # Repeating an accepted request is not a new run.
    assert (await begin(owner, flow, **{"Idempotency-Key": "a"}))["id"] == first["id"]
    run = await advance(owner, first, ScriptedProvider(says("Hi"), says("Done")))
    assert run["status"] == "succeeded", run

    async with session_scope(org_id=owner.org_id) as session:
        day = await session.scalar(select(UsageDay))
        searched = await session.scalar(select(func.sum(EmbeddingInvocation.input_tokens)))
    assert searched > 0
    assert (day.runs, day.output_tokens) == (1, run["output_tokens"])
    assert day.input_tokens == run["input_tokens"] + searched

    await advance(owner, await begin(owner, flow), ScriptedProvider(says("Hi"), says("Done")))
    assert await refused() == "max_daily_runs"


async def test_resuming_respects_the_limits_without_counting_again(owner):
    model = await mock_model(owner)
    steps = (node("llm", name, model=model, prompt="Hi") for name in ("first", "second"))
    flow = await save(owner, chain(flow_start(), *steps))
    broken = ScriptedProvider(says("Hi", Usage(600, 300)), ProviderError(ErrorKind.AUTH, "no"))
    run = await advance(owner, await begin(owner, flow), broken)
    assert run["status"] == "failed", run

    async def resume(limit: str | None = None) -> None:
        response = await owner.client.post(f"/workflow-runs/{run['id']}/resume", json={})
        if limit is None:
            assert response.status_code == 202, response.text
            return
        assert response.status_code == 429, response.text
        assert response.json()["error"]["details"]["limit"] == limit
        # The run is as it was, so it can be resumed later.
        now = (await owner.client.get(f"/workflow-runs/{run['id']}")).json()
        assert (now["status"], now["error_code"]) == ("failed", run["error_code"])

    await set_limits(owner, max_monthly_tokens=900)
    await resume("max_monthly_tokens")
    await set_limits(owner, max_concurrent_runs=1)
    other = await begin(owner, flow)
    await resume("max_concurrent_runs")
    await owner.client.post(f"/workflow-runs/{other['id']}/cancel")

    # Two runs were started today. Continuing one of them is not a third.
    await set_limits(owner, max_daily_runs=2, max_monthly_runs=2, max_concurrent_runs=1)
    await resume()
    # The resumed run occupies the only place again.
    refused = await owner.client.post("/workflow-runs", json={"workflow_id": flow["id"]})
    assert refused.json()["error"]["details"]["limit"] == "max_concurrent_runs"
    assert (await advance(owner, run, ScriptedProvider(says("Hi"))))["status"] == "succeeded"
    assert (await usage(owner))["daily"][-1]["runs"] == 2


async def test_a_run_whose_worker_disappeared_keeps_its_place(owner, monkeypatch):
    fake = FakeTool(Crash(), "done", read_only=True)
    monkeypatch.setattr(tool_node, "find_tool", fake.bound)
    run = await begin(owner, await save(owner, chain(flow_start(), tool())))
    with pytest.raises(Crash):
        await advance(owner, run)
    await abandon(run)
    await set_limits(owner, max_concurrent_runs=1)
    resumed = await owner.client.post(f"/workflow-runs/{run['id']}/resume", json={})
    assert resumed.status_code == 202, resumed.text
    assert (await advance(owner, run))["status"] == "succeeded"


async def test_token_and_cost_limits_stop_the_next_run(owner):
    agent, _ = await create_agent(owner, model=await priced_model(owner, 1))
    await set_limits(owner, max_monthly_tokens=1000)
    await execute(owner, agent, ScriptedProvider(says("Hi", Usage(600, 300))))
    alerts = (await owner.client.get("/usage/alerts")).json()
    assert [(a["name"], a["percent"]) for a in alerts] == [("max_monthly_tokens", 90)]
    await execute(owner, agent, ScriptedProvider(says("Hi", Usage(600, 300))))
    assert (await try_run(owner, agent)).json()["error"]["details"]["limit"] == "max_monthly_tokens"
    assert (await owner.client.get("/usage/alerts")).json()[0]["percent"] == 100

    await set_limits(owner, max_monthly_cost_usd="1.50")
    await execute(owner, agent, ScriptedProvider(says("Hi", Usage(1_600_000, 0))))
    refused = await try_run(owner, agent)
    assert "$1.50" in refused.json()["error"]["message"]


async def test_an_unknown_cost_is_reported_and_not_counted_as_free(owner):
    agent, _ = await create_agent(owner, model=await priced_model(owner, None))
    await set_limits(owner, max_monthly_cost_usd="0.01")
    await execute(owner, agent, ScriptedProvider(says("Hi", Usage(5_000_000, 0))))
    # The limit cannot see this cost, so the run is allowed and the page has to say why.
    assert (await try_run(owner, agent)).status_code == 202
    shown = await usage(owner)
    assert shown["unpriced_calls"] == 1
    assert Decimal(shown["limits"]["max_monthly_cost_usd"]["used"]) == 0


async def test_yesterday_and_last_month_do_not_count(owner):
    agent, _ = await create_agent(owner)
    period = Period.at(datetime.now(UTC))
    async with session_scope(org_id=owner.org_id) as session:
        session.add(
            UsageDay(
                organization_id=owner.org_id,
                day=(period.month - timedelta(days=1)).date(),
                runs=1000,
                input_tokens=10**12,
            )
        )
        await session.commit()
    await set_limits(owner, max_daily_runs=1, max_monthly_runs=1, max_monthly_tokens=10)
    assert (await try_run(owner, agent)).status_code == 202


@pytest.mark.parametrize(
    ("moment", "day_ends", "month_ends"),
    [
        ("2026-12-31T23:59:59+00:00", date(2027, 1, 1), date(2027, 1, 1)),
        ("2028-02-29T12:00:00+00:00", date(2028, 3, 1), date(2028, 3, 1)),
        # Already the next month in UTC.
        ("2026-01-31T22:00:00-05:00", date(2026, 2, 2), date(2026, 3, 1)),
    ],
)
def test_periods_follow_utc(moment, day_ends, month_ends):
    period = Period.at(datetime.fromisoformat(moment))
    assert (period.day_ends.date(), period.month_ends.date()) == (day_ends, month_ends)


async def test_the_operator_assigns_plans_and_the_lower_limit_applies(owner):
    agent, _ = await create_agent(owner)
    assert (await usage(owner))["plan"]["key"] == "unlimited"
    key = f"test-{uuid4().hex[:8]}"
    created = plans("set", key, "--name", "Test", "--max-daily-runs", "2")
    assert created.returncode == 0, created.stderr
    assert plans("assign", str(owner.org_id), key).returncode == 0
    assert "max_daily_runs: 2" in plans("list").stdout
    assert plans("assign", str(owner.org_id), "missing").returncode != 0
    assert plans("assign", str(uuid4()), key).returncode != 0

    above = await owner.client.put("/usage/limits", json=NO_LIMITS | {"max_daily_runs": 3})
    assert above.json()["error"]["code"] == "above_plan"
    await set_limits(owner, max_daily_runs=1)
    limit = (await usage(owner))["limits"]["max_daily_runs"]
    assert [Decimal(limit[k]) for k in ("limit", "plan_limit", "own_limit")] == [1, 2, 1]
    assert (await try_run(owner, agent)).status_code == 202
    assert (await try_run(owner, agent)).status_code == 429
    await set_limits(owner)
    assert (await try_run(owner, agent)).status_code == 202
    assert (await try_run(owner, agent)).status_code == 429


async def test_the_application_cannot_change_plans(owner):
    for statement in (
        "UPDATE plans SET max_daily_runs = NULL",
        "INSERT INTO organization_plans (id, organization_id, plan_id) "
        "SELECT gen_random_uuid(), app_current_org(), id FROM plans LIMIT 1",
    ):
        async with session_scope(org_id=owner.org_id) as session:
            with pytest.raises(DBAPIError, match="permission denied"):
                await session.execute(text(statement))


async def test_limits_need_an_owner_and_usage_is_isolated(owner, join, signup):
    agent, _ = await create_agent(owner)
    await start(owner, agent)
    admin, viewer = await join(owner, "admin"), await join(owner, "viewer")
    assert (await admin.client.put("/usage/limits", json=NO_LIMITS)).status_code == 403
    assert (await usage(viewer))["daily"][-1]["runs"] == 1
    stranger = await signup("Mallory")
    await set_limits(stranger, max_daily_runs=1)
    assert (await usage(stranger))["daily"][-1]["runs"] == 0
    assert (await usage(owner))["limits"]["max_daily_runs"]["own_limit"] is None
    invalid = NO_LIMITS | {"max_daily_runs": 0}
    assert (await owner.client.put("/usage/limits", json=invalid)).status_code == 422


async def test_there_is_exactly_one_default_plan():
    connection = await owner_connection()
    try:
        assert await connection.fetchval("SELECT count(*) FROM plans WHERE is_default") == 1
    finally:
        await connection.close()
