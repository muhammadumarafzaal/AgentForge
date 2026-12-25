"""Search, statistics, errors, retention, export and metrics."""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import SecretStr

from agentforge.core.config import get_settings
from agentforge.core.db import session_scope
from agentforge.core.redis import get_redis
from agentforge.execution import spans, toolbox
from agentforge.execution.runner import RunExecutor
from agentforge.execution.tools import ToolError
from agentforge.gateway.types import ErrorKind, ProviderError, ProviderKind, Usage
from agentforge.models import AgentRun, CallStatus, ModelInvocation, RunStatus
from agentforge.services import trace_export
from agentforge.services.retention import purge_expired_runs
from agentforge.services.trace_export import export_finished_traces
from agentforge.workflows.nodes import tool as tool_node
from tests import evaluation_support as evaluation
from tests.conftest import create_agent, create_project, make_client, owner_connection
from tests.support import ScriptedProvider, calls, execute, says, start
from tests.test_knowledge import SECRET, add, create_base
from tests.test_usage import priced_model, usage
from tests.trace_support import find, read
from tests.workflow_support import (
    FakeTool,
    advance,
    approval,
    begin,
    chain,
    decide,
    node,
    pending,
    save,
    tool,
)
from tests.workflow_support import execute as execute_flow
from tests.workflow_support import start as flow_start

CALCULATE = {"expression": "6 * 7"}


async def sql(statement: str, *values) -> list:
    connection = await owner_connection()
    try:
        return await connection.fetch(statement, *values)
    finally:
        await connection.close()


async def add_run(account, agent, ended: datetime, milliseconds: int = 100, **fields) -> UUID:
    """Store a finished run and its call to a model, as if it had happened at that time."""
    values = {
        "status": RunStatus.SUCCEEDED,
        "cost_usd": Decimal("0.5"),
        "input_tokens": 30,
        "output_tokens": 10,
    } | fields
    started = ended - timedelta(milliseconds=milliseconds)
    run = AgentRun(
        id=uuid4(),
        organization_id=account.org_id,
        project_id=UUID(agent["project_id"]),
        agent_id=UUID(agent["id"]),
        agent_version_id=UUID(agent["latest_version_id"]),
        trace_id=uuid4().hex,
        input="Hello",
        created_by=account.user_id,
        created_at=started,
        started_at=started,
        finished_at=ended,
        **values,
    )
    async with session_scope(org_id=account.org_id) as session:
        session.add(run)
        await session.flush()
        session.add(
            ModelInvocation(
                organization_id=account.org_id,
                run_id=run.id,
                provider_id=uuid4(),
                provider_kind=ProviderKind.OPENAI,
                model="large",
                iteration=1,
                attempt=1,
                status=CallStatus.SUCCEEDED,
                input_tokens=run.input_tokens,
                output_tokens=run.output_tokens,
                cached_input_tokens=0,
                cost_usd=run.cost_usd,
                latency_ms=milliseconds,
                started_at=started,
                created_at=started,
            )
        )
        await session.commit()
    return run.id


async def analytics(account, **params) -> dict:
    response = await account.client.get("/observability/analytics", params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def errors(account, **params) -> list[dict]:
    response = await account.client.get("/observability/errors", params=params)
    assert response.status_code == 200, response.text
    return response.json()


class TestSearch:
    async def test_every_filter(self, owner, monkeypatch):
        first, _ = await create_agent(owner, tools=["calculator"])
        second, _ = await create_agent(owner, "Priced", model=await priced_model(owner, 1))
        unpriced, _ = await create_agent(owner, "New", model=await priced_model(owner, None))
        plain = (await execute(owner, first, ScriptedProvider(says("The sky is blue"))))["id"]
        failing = ScriptedProvider(
            ProviderError(ErrorKind.RATE_LIMIT, "slow down"),
            calls("calculator", {"expression": "1 / 0"}),
            says("Sorry"),
        )
        rough = (await execute(owner, first, failing, "What is 100% of it?"))["id"]
        broken = await execute(owner, first, ScriptedProvider(ProviderError(ErrorKind.AUTH, "no")))
        costly_provider = ScriptedProvider(says("Hi", Usage(1_000_000, 0)))
        costly = (await execute(owner, second, costly_provider))["id"]
        unknown = (await execute(owner, unpriced, ScriptedProvider(says("Hi"))))["id"]
        step = node("agent", agent_version_id=first["latest_version_id"], input="Go")
        monkeypatch.setattr(tool_node, "find_tool", FakeTool(ToolError("broken")).bound)
        flow = await save(owner, chain(flow_start("q"), step, tool()), "Calculate")
        provider = ScriptedProvider(calls("calculator", CALCULATE), says("42"))
        flow_run = await begin(owner, flow, {"q": 'Say "hé"'})
        in_flow = (await advance(owner, flow_run, provider))["id"]
        # What another workflow run did must not count for this one.
        idle = (await execute_flow(owner, chain(flow_start(), approval())))["id"]
        everything = [idle, in_flow, unknown, costly, broken["id"], rough, plain]

        assert await find(owner) == everything
        assert await find(owner, agent_id=first["id"]) == [in_flow, broken["id"], rough, plain]
        assert await find(owner, agent_version_id=second["latest_version_id"]) == [costly]
        assert await find(owner, workflow_id=flow["id"]) == [in_flow]
        version = flow_run["workflow_version_id"]
        assert await find(owner, workflow_version_id=version) == [in_flow]
        assert await find(owner, status="failed") == [in_flow, broken["id"]]
        assert await find(owner, error_code="provider_auth") == [broken["id"]]
        # Problems inside of a run count too, also when it went on after them.
        assert await find(owner, error_code="provider_rate_limit") == [rough]
        assert await find(owner, error_code="tool_failed") == [in_flow, rough]
        assert await find(owner, model="m") == [unknown, costly]
        assert await find(owner, tool="calculator") == [in_flow, rough]
        assert await find(owner, min_cost_usd="0.5") == [costly]
        assert await find(owner, mock="true") == [in_flow, broken["id"], rough, plain]
        assert await find(owner, mock="false") == [idle, unknown, costly]
        assert await find(owner, text="SKY") == [plain]
        # Characters with a meaning in LIKE or in JSON are ordinary ones here.
        assert await find(owner, text="100%") == [rough]
        assert await find(owner, text="1_0%") == []
        assert await find(owner, text='"hé"') == [in_flow]
        assert await find(owner, project_id=first["project_id"]) == everything
        other = await create_project(owner, "Other")
        assert await find(owner, project_id=other["id"]) == []
        assert await find(owner, agent_id=first["id"], status="failed", mock="true") == [
            in_flow,
            broken["id"],
        ]
        await sql(
            "UPDATE agent_runs SET finished_at = started_at + interval '1 hour' WHERE id = $1",
            UUID(costly),
        )
        assert await find(owner, min_duration_ms=3_600_000) == [costly]
        await sql(
            "UPDATE agent_runs SET created_at = now() - interval '3 days' WHERE id = $1",
            UUID(plain),
        )
        assert await find(owner) == everything[:-1]
        now = datetime.now(UTC)
        long_ago = (now - timedelta(days=5)).isoformat()
        until = (now - timedelta(days=2)).isoformat()
        assert await find(owner, since=long_ago, until=until) == [plain]
        names = (await owner.client.get("/observability/names")).json()
        assert names == {"models": ["m", "mock-1"], "tools": ["calculator"]}

    async def test_pages_neither_repeat_nor_skip_a_run(self, owner):
        agent, _ = await create_agent(owner)
        moment = datetime.now(UTC) - timedelta(hours=1)
        # Several have the same time, so the id decides.
        ids = {str(await add_run(owner, agent, moment)) for _ in range(5)}
        flow = await save(owner, chain(flow_start()))
        ids |= {(await begin(owner, flow))["id"] for _ in range(2)}
        seen, cursor = [], None
        while True:
            params = {"limit": 2} | ({"cursor": cursor} if cursor else {})
            page = (await owner.client.get("/observability/traces", params=params)).json()
            seen += [trace["run_id"] for trace in page["items"]]
            cursor = page["next_cursor"]
            if len(seen) == 2:
                # A new run does not move the others to another page.
                await add_run(owner, agent, datetime.now(UTC), milliseconds=0)
            if cursor is None:
                break
            assert len(page["items"]) == 2
        assert len(seen) == 7
        assert set(seen) == ids

    async def test_what_does_not_make_sense_is_refused(self, owner):
        for params in (
            {"cursor": "nonsense"},
            {"cursor": "%00"},
            {"text": "secret"},
            {"text": "x", "since": datetime.now(UTC).isoformat()},
            {"since": "2026-01-01T00:00:00"},
            {"limit": 1000},
            {"min_cost_usd": -1},
            {"unknown": "filter"},
        ):
            response = await owner.client.get("/observability/traces", params=params)
            assert response.status_code == 422, params

    async def test_text_never_confirms_what_a_hidden_run_contains(self, owner, join):
        developer = await join(owner, "developer")
        base = await create_base(owner)
        await add(owner, base, "salaries.md", SECRET, allowed_role="admin")
        agent, _ = await create_agent(owner, knowledge={"knowledge_base_ids": [base["id"]]})
        provider = ScriptedProvider(
            calls("search_knowledge", {"query": "salary"}), says("It is ninety thousand")
        )
        run = (await execute(owner, agent, provider, "Director?"))["id"]
        search = node("retriever", "find", knowledge_base_id=base["id"], query="salary")
        flow = chain(flow_start("q"), search, output="{{ nodes.find.text }}")
        flow_run = (await execute_flow(owner, flow, {"q": "Manager?"}))["id"]

        assert await find(owner, text="ninety") == [flow_run, run]
        assert await find(developer, text="ninety") == []
        assert await find(developer, text="salary of the director") == []
        # The questions were typed by a person and are shown to everybody who sees the run.
        assert await find(developer, text="Director?") == [run]
        assert await find(developer, text="Manager?") == [flow_run]

    async def test_text_in_personal_memory_stays_personal(self, owner, join):
        developer = await join(owner, "developer")
        agent, _ = await create_agent(owner, memory={"namespaces": ["user"]})
        note = {"namespace": "user", "key": "diet", "value": "Vegan"}
        await execute(owner, agent, ScriptedProvider(calls("save_memory", note), says("Noted")))
        run = (await execute(owner, agent, ScriptedProvider(says("You eat vegan food"))))["id"]
        assert run in await find(owner, text="vegan food")
        assert await find(developer, text="vegan food") == []


class TestAnalytics:
    async def test_percentiles_and_errors_against_known_data(self, owner):
        agent, _ = await create_agent(owner)
        now = datetime.now(UTC)
        for duration in range(1, 101):
            await add_run(owner, agent, now, duration * 10)
        for _ in range(25):
            # Their durations count. A run that somebody cancelled says nothing about latency.
            await add_run(owner, agent, now, 1000, status=RunStatus.FAILED)
        await add_run(owner, agent, now, 9_000_000, status=RunStatus.CANCELLED)
        totals = (await analytics(owner))["totals"]
        assert (totals["succeeded"], totals["failed"], totals["other"]) == (100, 25, 1)
        # 125 durations: 10, 20, … 1000, and 1000 another 25 times. The median is the 63rd.
        assert totals["latency"] == {"p50_ms": 630, "p95_ms": 1000, "p99_ms": 1000}
        [group] = (await analytics(owner))["agents"]
        assert (group["name"], group["count"], group["failed"]) == ("Helper", 126, 25)
        assert group["latency"]["p50_ms"] == 630
        [model] = (await analytics(owner))["models"]
        assert (model["name"], model["provider"], model["count"]) == ("large", "openai", 126)

    async def test_the_time_waiting_for_a_person_is_no_latency(self, owner, monkeypatch):
        fake = FakeTool("sent", requires_approval=True)
        monkeypatch.setattr(toolbox, "SOURCES", (fake.source,))
        agent, _ = await create_agent(owner, tools=["calculator"])
        await execute(owner, agent, ScriptedProvider(calls("calculator", CALCULATE)))
        [request] = await pending(owner)
        for table, key in (("approvals", "agent_run_id"), ("agent_runs", "id")):
            column = "created_at" if table == "approvals" else "started_at"
            await sql(
                f"UPDATE {table} SET {column} = {column} - interval '1 hour' "  # noqa: S608
                f"WHERE {key} = $1",
                UUID(request["agent_run_id"]),
            )
        await decide(owner, request["id"])
        executor = RunExecutor(
            owner.org_id,
            UUID(request["agent_run_id"]),
            ScriptedProvider(says("Done")),
            approval_id=UUID(request["id"]),
        )
        await executor.execute()
        assert 0 < (await analytics(owner))["totals"]["latency"]["p99_ms"] < 60_000
        assert await find(owner, min_duration_ms=60_000) == []

    async def test_the_viewers_time_zone_decides_where_a_day_begins(self, owner):
        agent, _ = await create_agent(owner)
        auckland = ZoneInfo("Pacific/Auckland")
        today = datetime.now(auckland).date()

        def local(days_ago: int, hour: int, minute: int) -> datetime:
            day = today - timedelta(days=days_ago)
            return datetime(day.year, day.month, day.day, hour, minute, tzinfo=auckland)

        await add_run(owner, agent, local(3, 23, 59))
        await add_run(owner, agent, local(2, 0, 1))
        await add_run(owner, agent, local(2, 23, 59))
        # Before the first of the three days.
        await add_run(owner, agent, local(3, 12, 0), cost_usd=Decimal(9))
        found = await analytics(owner, days=3, timezone="Pacific/Auckland")
        assert [(date.fromisoformat(d["day"]), d["succeeded"]) for d in found["daily"]] == [
            (today - timedelta(days=2), 2),
            (today - timedelta(days=1), 0),
            (today, 0),
        ]
        assert found["daily"][0]["spend"]["cost_usd"] == "1.00000000"
        assert found["totals"]["succeeded"] == 2
        response = await owner.client.get("/observability/analytics", params={"timezone": "Mars"})
        assert response.status_code == 422

    async def test_it_agrees_with_the_usage_page(self, owner, monkeypatch):
        """Same runs, tokens and costs, and what is not known is counted instead of taken as 0."""
        mock, _ = await create_agent(owner, tools=["calculator"])
        priced, _ = await create_agent(owner, "Priced", model=await priced_model(owner, 1))
        unpriced, _ = await create_agent(owner, "New", model=await priced_model(owner, None))
        await execute(owner, mock, ScriptedProvider(calls("calculator", CALCULATE), says("42")))
        flaky = ScriptedProvider(ProviderError(ErrorKind.RATE_LIMIT, "slow"), says("Hi"))
        await execute(owner, mock, flaky)
        await execute(owner, mock, ScriptedProvider(ProviderError(ErrorKind.AUTH, "no")))
        await execute(owner, priced, ScriptedProvider(says("Hi", Usage(500_000, 250_000))))
        await execute(owner, unpriced, ScriptedProvider(says("Hi", Usage(70, 30))))
        base = await create_base(owner)
        flow = chain(
            flow_start(),
            node("retriever", "find", knowledge_base_id=base["id"], query="refund"),
            node("agent", agent_version_id=mock["latest_version_id"], input="Go"),
            tool(),
        )
        run = await execute_flow(owner, flow, {}, ScriptedProvider(says("Hi")))
        assert run["status"] == "succeeded", run

        metered = await usage(owner)
        found = await analytics(owner, days=1)
        today, totals = metered["daily"][-1], found["totals"]
        assert totals["succeeded"] + totals["failed"] + totals["other"] == today["runs"] == 6
        spend = totals["spend"]
        assert spend["input_tokens"] + spend["output_tokens"] == today["tokens"]
        assert Decimal(spend["cost_usd"]) == Decimal(today["cost_usd"]) == Decimal("0.75")
        assert spend["unpriced"] == metered["unpriced_calls"] == 1
        assert found["daily"][-1]["spend"] == spend
        by_agent = {a["agent_name"]: a for a in metered["agents"]}
        for group in found["agents"]:
            other = by_agent[group["name"]]
            assert (group["count"], group["spend"]["unpriced"]) == (
                other["runs"],
                other["unpriced_runs"],
            )
        assert {t["name"]: t["count"] for t in found["tools"]} == {"calculator": 2}
        assert [w["count"] for w in found["workflows"]] == [1]
        assert {m["name"] for m in found["models"]} == {"mock-1", "m", "mock-embedding-1"}

        real = await analytics(owner, days=1, mock="false")
        assert real["totals"]["succeeded"] == 2
        assert {m["name"] for m in real["models"]} == {"m"}
        assert real["tools"] == []
        other = await create_project(owner, "Other")
        assert (await analytics(owner, project_id=other["id"]))["totals"]["succeeded"] == 0

    async def test_nothing_yet(self, owner):
        found = await analytics(owner, days=2)
        assert found["totals"]["latency"] == {"p50_ms": None, "p95_ms": None, "p99_ms": None}
        assert (len(found["daily"]), found["agents"], found["models"]) == (2, [], [])
        assert await errors(owner) == []


class TestErrors:
    async def test_the_same_problem_is_one_group(self, owner):
        agent, _ = await create_agent(owner, tools=["calculator"])
        for number in (17, 4711):
            text = f"Request {uuid4()} for 'Ada' used {number} tokens, see https://x.test/{number}"
            error = ProviderError(ErrorKind.INVALID_REQUEST, text)
            last = await execute(owner, agent, ScriptedProvider(error))
        provider = ScriptedProvider(calls("calculator", {"expression": "1 / 0"}), says("Oh"))
        await execute(owner, agent, provider)
        message = "Request <id> for <value> used <number> tokens, see <url>"
        found = {(e["source"], e["code"]): e for e in await errors(owner)}
        assert set(found) == {
            ("run", "provider_invalid_request"),
            ("model", "provider_invalid_request"),
            ("tool", "tool_failed"),
        }
        group = found["model", "provider_invalid_request"]
        assert (group["message"], group["count"]) == (message, 2)
        assert group["trace_id"] == last["trace_id"]
        assert found["run", "provider_invalid_request"]["count"] == 2
        assert found["tool", "tool_failed"]["count"] == 1
        assert found["tool", "tool_failed"]["message"]
        assert await errors(owner, mock="false") == []

    async def test_a_failed_workflow_step(self, owner, monkeypatch):
        monkeypatch.setattr(tool_node, "find_tool", FakeTool(ToolError("broken 12")).bound)
        run = await execute_flow(owner, chain(flow_start(), tool()))
        [group] = await errors(owner)
        assert (group["source"], group["code"]) == ("run", "tool_failed")
        assert (group["message"], group["trace_id"]) == ("tool: broken <number>", run["trace_id"])


class TestRetention:
    async def set(self, account, days: int | None) -> httpx.Response:
        return await account.client.put("/observability/retention", json={"days": days})

    async def test_only_the_owner_decides(self, owner, join):
        developer, admin = await join(owner, "developer"), await join(owner, "admin")
        assert (await self.set(developer, 1)).status_code == 403
        assert (await self.set(admin, 1)).status_code == 403
        assert (await self.set(owner, 30)).status_code == 200
        assert (await self.set(owner, 0)).status_code == 422
        response = await developer.client.get("/observability/retention")
        assert response.json() == {"days": 30}
        audit = (await owner.client.get("/organizations/current/audit-logs")).json()["items"]
        assert "retention.updated" in {event["action"] for event in audit}

    async def test_old_runs_go_with_everything_they_recorded(self, owner, signup, monkeypatch):
        agent, _ = await create_agent(
            owner, tools=["calculator"], memory={"namespaces": ["project"]}
        )
        note = {"namespace": "project", "key": "deadline", "value": "Friday"}
        old = await execute(owner, agent, ScriptedProvider(calls("save_memory", note), says("Ok")))
        step = node("agent", agent_version_id=agent["latest_version_id"], input="Go")
        old_flow = await execute_flow(
            owner, chain(flow_start(), step), {}, ScriptedProvider(says("Hi"))
        )
        flow = await save(owner, chain(flow_start(), approval()), "Waiting")
        waiting = await advance(owner, await begin(owner, flow))
        stranger = await signup("Stranger")
        theirs, _ = await create_agent(stranger)
        kept = await execute(stranger, theirs, ScriptedProvider(says("Hi")))
        await spans.flush()
        for table in ("agent_runs", "workflow_runs"):
            await sql(
                f"UPDATE {table} SET created_at = created_at - interval '40 days', "  # noqa: S608
                "finished_at = finished_at - interval '40 days' "
                "WHERE organization_id = ANY ($1)",
                [owner.org_id, stranger.org_id],
            )
        recent = await execute(owner, agent, ScriptedProvider(says("New")))
        await spans.flush()
        before = (await usage(owner))["daily"][-1]

        # Nothing is deleted until somebody has asked for it.
        assert await purge_expired_runs() == 0
        await self.set(owner, 30)
        monkeypatch.setattr("agentforge.services.retention._BATCH", 1)
        assert await purge_expired_runs() == 2
        assert await purge_expired_runs() == 0

        since = (datetime.now(UTC) - timedelta(days=60)).isoformat()
        assert set(await find(owner, since=since)) == {recent["id"], waiting["id"]}
        assert await find(stranger, since=since) == [kept["id"]]
        for run in (old, old_flow):
            url = f"/observability/traces/{run['trace_id']}"
            assert (await owner.client.get(url)).status_code == 404
        for table in ("model_invocations", "spans", "agent_runs", "tool_executions"):
            [count] = await sql(
                f"SELECT count(*) FROM {table} WHERE organization_id = $1",  # noqa: S608
                owner.org_id,
            )
            # What is left belongs to the recent run.
            assert count[0] == (0 if table == "tool_executions" else 1), table
        # What the agent learned stays, and so does what the month has used.
        [memory] = (await owner.client.get("/memories")).json()["items"]
        assert (memory["key"], memory["source_run_id"]) == ("deadline", None)
        assert (await usage(owner))["daily"][-1] == before

    async def test_runs_of_experiments_stay_with_their_experiment(self, owner):
        agent, _ = await create_agent(owner)
        ordinary = await execute(owner, agent, ScriptedProvider(says("Hi")))
        dataset = await evaluation.create_dataset(owner, ["Hi"])
        exact = await evaluation.create_evaluator(owner, "exact_match")
        experiment = await evaluation.begin(owner, dataset, [agent], [exact])
        await evaluation.advance(owner, experiment, ScriptedProvider(says("Hi")))
        await sql(
            "UPDATE agent_runs SET created_at = created_at - interval '40 days', "
            "finished_at = finished_at - interval '40 days' WHERE organization_id = $1",
            owner.org_id,
        )
        await self.set(owner, 30)
        assert await purge_expired_runs() == 1
        assert (await owner.client.get(f"/agent-runs/{ordinary['id']}")).status_code == 404
        [[result]] = [row["results"] for row in await evaluation.rows(owner, experiment)]
        assert result["output_preview"] == "Hi"
        assert (await read(owner, result["trace_id"]))["experiment_id"] == experiment["id"]

    async def test_every_link_to_a_run_lets_it_go(self):
        """A foreign key that blocks would stop the job for all organizations."""
        blocking = await sql(
            """
            SELECT conrelid::regclass::text AS source, conname FROM pg_constraint
            WHERE contype = 'f' AND confdeltype IN ('a', 'r')
              AND confrelid IN ('agent_runs'::regclass, 'workflow_runs'::regclass,
                                'node_executions'::regclass)
            """
        )
        # The function clears this one itself.
        assert {row["source"] for row in blocking} <= {"memory_entries"}


class TestExperiments:
    """Their runs count as usage, but say nothing about how the agents do in daily use."""

    @pytest.fixture
    async def experiment(self, owner) -> dict:
        """One run that works and one that fails, both with a tool, and a judge with an own model.
        Somebody has also run the agent once."""
        judge_model = await evaluation.real_model(owner, input_price=2, output_price=2)
        agent, _ = await create_agent(owner, tools=["calculator"])
        await execute(owner, agent, ScriptedProvider(says("Hi")))
        dataset = await evaluation.create_dataset(owner, ["Good", "Bad"])
        judge = await evaluation.create_evaluator(
            owner, "judge", criterion="answer_relevance", model=judge_model
        )
        experiment = await evaluation.begin(owner, dataset, [agent], [judge])
        call = calls("calculator", CALCULATE)
        broken = ProviderError(ErrorKind.INVALID_REQUEST, "Broken by the experiment")

        class Provider(evaluation.AnsweringProvider):
            async def stream(self, request):
                last = request.messages[-1]
                question = next(m.content for m in request.messages if m.role == "user")
                if request.output_schema:
                    turn = evaluation.rates(5)
                elif last.role != "tool":
                    turn = call
                elif question == "Bad":
                    raise broken
                else:
                    turn = says("42")
                for step in turn:
                    yield step

        return await evaluation.advance(owner, experiment, Provider({}))

    async def test_statistics_leave_them_out(self, owner, experiment):
        # The judge was called, and by the organization's own model.
        judged = await sql(
            "SELECT model FROM model_invocations WHERE experiment_result_id IS NOT NULL "
            "AND organization_id = $1",
            owner.org_id,
        )
        assert [row["model"] for row in judged] == ["real-1"]
        found = await analytics(owner)
        totals = found["totals"]
        assert (totals["succeeded"], totals["failed"], totals["other"]) == (1, 0, 0)
        assert (totals["spend"]["input_tokens"], totals["spend"]["output_tokens"]) == (10, 5)
        assert [(m["name"], m["count"]) for m in found["models"]] == [("mock-1", 1)]
        assert [(a["count"], a["failed"]) for a in found["agents"]] == [(1, 0)]
        assert found["tools"] == []
        assert (await owner.client.get("/observability/errors")).json() == []
        names = (await owner.client.get("/observability/names")).json()
        assert names == {"models": ["mock-1"], "tools": []}
        # Usage has everything: what the organization consumed.
        today = (await usage(owner))["daily"][-1]
        assert today["runs"] == 3
        assert today["tokens"] > 15

    async def test_their_traces_are_found_only_for_the_experiment(self, owner, signup, experiment):
        rows = await evaluation.rows(owner, experiment)
        results = [result for row in rows for result in row["results"]]
        runs = {result["run_id"] for result in results}
        [ordinary] = await find(owner)
        assert ordinary not in runs
        assert set(await find(owner, experiment_id=experiment["id"])) == runs
        assert await find(owner, experiment_id=experiment["id"], status="failed") == [
            next(r["run_id"] for r in results if r["status"] == "failed")
        ]
        assert await find(owner, experiment_id=str(uuid4())) == []
        assert await find(await signup("Stranger"), experiment_id=experiment["id"]) == []

        for result in results:
            trace = await read(owner, result["trace_id"])
            assert (trace["run_id"], trace["experiment_id"]) == (
                result["run_id"],
                experiment["id"],
            )
            # The judge rated the answer after the run, which is not part of what the agent did.
            models = {span["name"] for span in trace["spans"] if span["kind"] == "model"}
            assert models == {"mock-1"}


@asynccontextmanager
async def collector(*statuses: int):
    """A small HTTP server that takes traces and answers with these statuses in turn."""
    received: list[tuple[dict[str, str], dict]] = []
    answers = list(statuses) or [200]

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while head := await reader.readuntil(b"\r\n\r\n"):
            lines = head.decode().split("\r\n")[1:-2]
            headers = {k.lower(): v for k, v in (line.split(": ", 1) for line in lines)}
            body = await reader.readexactly(int(headers["content-length"]))
            received.append((headers, json.loads(body)))
            status = answers.pop(0) if len(answers) > 1 else answers[0]
            writer.write(f"HTTP/1.1 {status} X\r\ncontent-length: 2\r\n\r\n{{}}".encode())
            await writer.drain()

    async def quiet(reader, writer) -> None:
        try:
            await handle(reader, writer)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(quiet, "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/traces", received
    finally:
        server.close()


class TestExport:
    @pytest.fixture(autouse=True)
    async def from_now(self, monkeypatch):
        await get_redis().delete("otlp:cursor")
        monkeypatch.setattr(trace_export, "_SETTLE", timedelta(0))

    async def test_it_is_off_until_an_address_is_set(self, owner):
        agent, _ = await create_agent(owner)
        await execute(owner, agent, ScriptedProvider(says("Hi")))
        assert await export_finished_traces() == 0
        assert await get_redis().get("otlp:cursor") is None

    async def test_a_trace_without_content(self, owner, monkeypatch):
        settings = get_settings()
        agent, _ = await create_agent(owner, tools=["calculator"])
        async with collector() as (url, received):
            monkeypatch.setattr(settings, "otlp_traces_endpoint", url)
            monkeypatch.setattr(settings, "otlp_headers", SecretStr("x-api-key=abc=1,project=p"))
            # The first job only marks where to begin.
            assert await export_finished_traces() == 0
            provider = ScriptedProvider(
                ProviderError(ErrorKind.RATE_LIMIT, "PRIVATE reason"),
                calls("calculator", {"expression": "1111 + 1"}),
                says("PRIVATE answer"),
            )
            run = await execute(owner, agent, provider, "PRIVATE question")
            assert await export_finished_traces() == 1
            assert await export_finished_traces() == 0
        [(headers, body)] = received
        assert (headers["x-api-key"], headers["project"]) == ("abc=1", "p")
        assert headers["content-type"] == "application/json"
        text = json.dumps(body)
        assert "PRIVATE" not in text
        # Not only the digits, because an id or a time can contain them.
        assert "1111 + 1" not in text
        [scope] = body["resourceSpans"][0]["scopeSpans"]
        sent = scope["spans"]
        shown = await read(owner, run["trace_id"])
        assert [span["spanId"] for span in sent] == [span["id"] for span in shown["spans"]]
        assert {span["traceId"] for span in sent} == {run["trace_id"]}
        assert "parentSpanId" not in sent[0]
        assert {span["parentSpanId"] for span in sent[1:]} == {sent[0]["spanId"]}
        assert [span["name"] for span in sent] == [
            "invoke_agent Helper",
            "chat mock-1",
            "chat mock-1",
            "execute_tool calculator",
            "chat mock-1",
        ]
        assert [span["status"] for span in sent] == [{}, {"code": 2}, {}, {}, {}]
        attributes = {a["key"]: a["value"] for a in sent[2]["attributes"]}
        assert attributes["gen_ai.usage.input_tokens"] == {"intValue": "10"}
        for span in sent:
            assert len(span["spanId"]) == 16
            assert int(span["startTimeUnixNano"]) <= int(span["endTimeUnixNano"])

    async def test_a_collector_that_fails_gets_the_trace_later(self, owner, monkeypatch):
        agent, _ = await create_agent(owner)
        async with collector(503, 400, 200) as (url, received):
            monkeypatch.setattr(get_settings(), "otlp_traces_endpoint", url)
            await export_finished_traces()
            for text in ("One", "Two"):
                await execute(owner, agent, ScriptedProvider(says(text)))
            assert await export_finished_traces() == 0
            # The second attempt is refused for good, which must not hold up the rest.
            assert await export_finished_traces() == 2
            ids = [
                b["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["traceId"] for _, b in received
            ]
        assert ids[0] == ids[1] != ids[2]
        # Nobody listens there any more.
        run = await execute(owner, agent, ScriptedProvider(says("Three")))
        assert run["status"] == "succeeded"
        assert await export_finished_traces() == 0

    async def test_a_workflow_is_one_trace(self, owner, monkeypatch):
        agent, _ = await create_agent(owner)
        step = node("agent", agent_version_id=agent["latest_version_id"], input="Go")
        async with collector() as (url, received):
            monkeypatch.setattr(get_settings(), "otlp_traces_endpoint", url)
            await export_finished_traces()
            await execute_flow(owner, chain(flow_start(), step), {}, ScriptedProvider(says("Hi")))
            assert await export_finished_traces() == 1
        assert len(received) == 1


class TestMetrics:
    TOKEN = "metrics-token-1234567890abcdef"

    async def test_they_do_not_exist_without_a_token(self, app):
        async with make_client(app) as client:
            assert (await client.get("http://test/metrics")).status_code == 404

    async def test_they_need_the_token(self, app, monkeypatch):
        monkeypatch.setattr(get_settings(), "metrics_token", SecretStr(self.TOKEN))
        async with make_client(app) as client:
            for value in ("", "Bearer wrong", self.TOKEN):
                response = await client.get("http://test/metrics", headers={"Authorization": value})
                assert response.status_code == 401
            headers = {"Authorization": f"Bearer {self.TOKEN}"}
            response = await client.get("http://test/metrics", headers=headers)
        assert response.status_code == 200
        assert "agentforge_queue_waiting_jobs 0" in response.text
        assert "# TYPE agentforge_spans_lost_total counter" in response.text

    async def test_they_count_jobs_that_wait(self, app, owner, monkeypatch):
        monkeypatch.setattr(get_settings(), "metrics_token", SecretStr(self.TOKEN))
        agent, _ = await create_agent(owner)
        await start(owner, agent)
        async with make_client(app) as client:
            headers = {"Authorization": f"Bearer {self.TOKEN}"}
            response = await client.get("http://test/metrics", headers=headers)
        assert "agentforge_queue_waiting_jobs 1" in response.text
