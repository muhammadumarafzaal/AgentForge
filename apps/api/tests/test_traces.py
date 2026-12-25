"""Traces: which spans there are, how they are nested, and who sees what in them."""

import asyncio
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import OperationalError

from agentforge.execution import spans, toolbox
from agentforge.execution.runner import RunExecutor
from agentforge.execution.tools import ToolError
from agentforge.gateway.types import ErrorKind, ProviderError
from agentforge.workflows.nodes import tool as tool_node
from tests.conftest import create_agent, owner_connection
from tests.mcp_support import allow, demo_server, discover, enable, list_tools, register
from tests.support import ScriptedProvider, calls, execute, says, start
from tests.test_knowledge import SECRET, add, create_base
from tests.test_memory import new_thread, turn
from tests.trace_support import read, read_span, shape
from tests.workflow_support import (
    FakeTool,
    advance,
    approval,
    begin,
    chain,
    decide,
    edge,
    graph,
    node,
    pending,
    resume_agent,
    save,
    tool,
)
from tests.workflow_support import execute as execute_flow
from tests.workflow_support import start as flow_start

CALCULATE = {"expression": "6 * 7"}


async def test_an_agent_run_with_a_retry_and_tools(owner):
    agent, _ = await create_agent(owner, tools=["calculator"])
    provider = ScriptedProvider(
        ProviderError(ErrorKind.RATE_LIMIT, "Too many requests"),
        calls("calculator", CALCULATE),
        calls("calculator", {"expression": "1 / 0"}),
        says("The answer is 42"),
    )
    run = await execute(owner, agent, provider)
    trace = await read(owner, run["trace_id"])
    assert shape(trace) == [
        "agent Helper",
        "  model mock-1 (error)",
        "  model mock-1",
        "  tool calculator",
        "  model mock-1",
        "  tool calculator (error)",
        "  model mock-1",
    ]
    root, failed, answered, called = trace["spans"][:4]
    assert (trace["kind"], trace["run_id"], trace["truncated"]) == ("agent", run["id"], False)
    assert (trace["version"], trace["version_id"]) == (1, agent["latest_version_id"])
    assert (failed["error_code"], failed["error_message"]) == (
        "provider_rate_limit",
        "Too many requests",
    )
    assert (failed["attributes"]["agentforge.attempt"], answered["input_tokens"]) == (1, 10)
    assert answered["attributes"]["agentforge.attempt"] == 2
    assert answered["attributes"]["gen_ai.operation.name"] == "chat"
    assert root["started_at"] <= failed["started_at"] <= answered["started_at"]
    assert called["ended_at"] <= root["ended_at"]
    # Input and output are read one span at a time.
    assert "6 * 7" not in json.dumps(trace["spans"])
    detail = await read_span(owner, trace, "tool")
    assert (detail["input"], detail["output"]) == (CALCULATE, "42")
    whole = await read_span(owner, trace, "agent")
    assert (whole["input"], whole["output"]) == ("Hello", "The answer is 42")
    assert (await read_span(owner, trace, "model"))["input"] is None


async def test_nothing_is_stored_a_second_time(owner):
    """An ordinary run needs no row in `spans`: its own records are the trace."""
    agent, _ = await create_agent(owner, tools=["calculator"])
    provider = ScriptedProvider(calls("calculator", CALCULATE), says("42"))
    run = await execute(owner, agent, provider)
    await spans.flush()
    connection = await owner_connection()
    try:
        stored = await connection.fetchval(
            "SELECT count(*) FROM spans WHERE run_id = $1", UUID(run["id"])
        )
    finally:
        await connection.close()
    assert stored == 0


@pytest.fixture
async def helper_step(owner) -> dict:
    helper, _ = await create_agent(owner, tools=["calculator"])
    return node("agent", agent_version_id=helper["latest_version_id"], input="Calculate")


async def test_a_workflow_with_parallel_branches(owner, helper_step):
    flow = graph(
        [
            flow_start(),
            node("parallel"),
            helper_step,
            tool("sum", "1 + 1"),
            node("join"),
            node("end", output="{{ nodes.agent.text }} {{ nodes.sum.text }}"),
        ],
        [
            edge("start", "parallel"),
            edge("parallel", "agent"),
            edge("parallel", "sum"),
            edge("agent", "join"),
            edge("sum", "join"),
            edge("join", "end"),
        ],
    )
    provider = ScriptedProvider(calls("calculator", CALCULATE), says("42"))
    run = await execute_flow(owner, flow, {}, provider)
    assert run["status"] == "succeeded", run
    trace = await read(owner, run["trace_id"])
    lines = shape(trace)
    inside = lines.index("  step agent")
    assert lines[inside : inside + 5] == [
        "  step agent",
        "    agent Helper",
        "      model mock-1",
        "      tool calculator",
        "      model mock-1",
    ]
    others = lines[:inside] + lines[inside + 5 :]
    assert [others[0], *sorted(others[1:])] == [
        "workflow Flow",
        "  step end",
        "  step join",
        "  step parallel",
        "  step start",
        "  step sum",
    ]
    # The agent run has a trace id of its own, which leads to the same trace.
    [nested] = [e["agent_run_id"] for e in run["node_executions"] if e["agent_run_id"]]
    agent_run = (await owner.client.get(f"/agent-runs/{nested}")).json()
    assert agent_run["trace_id"] != run["trace_id"]
    assert (await read(owner, agent_run["trace_id"]))["trace_id"] == run["trace_id"]
    assert [s["agent_run_id"] for s in trace["spans"] if s["kind"] == "agent"] == [nested]


@pytest.fixture
def guarded(monkeypatch) -> FakeTool:
    """A tool that nobody may use without an approval, in workflows and for agents."""
    fake = FakeTool("sent", requires_approval=True)
    monkeypatch.setattr(tool_node, "find_tool", fake.bound)
    monkeypatch.setattr(toolbox, "SOURCES", (fake.source,))
    return fake


async def test_an_agent_run_paused_for_approval(owner, guarded):
    agent, _ = await create_agent(owner, tools=["calculator"])
    run = await execute(owner, agent, ScriptedProvider(calls("calculator", CALCULATE)))
    assert run["status"] == "waiting_approval"
    waiting = await read(owner, run["trace_id"])
    assert shape(waiting) == [
        "agent Helper (waiting)",
        "  model mock-1",
        "  approval Wait for approval (waiting)",
    ]
    assert (waiting["duration_ms"], waiting["spans"][2]["ended_at"]) == (None, None)

    [request] = await pending(owner)
    connection = await owner_connection()
    try:
        # Somebody took an hour to decide.
        for table in ("approvals", "model_invocations", "agent_runs"):
            columns = ["created_at"] if table == "approvals" else ["started_at"]
            changes = ", ".join(f"{c} = {c} - interval '1 hour'" for c in columns)
            key = "id" if table == "agent_runs" else {"approvals": "agent_run_id"}.get(table)
            await connection.execute(
                f"UPDATE {table} SET {changes} WHERE {key or 'run_id'} = $1",  # noqa: S608
                UUID(run["id"]),
            )
    finally:
        await connection.close()
    await decide(owner, request["id"], comment="Go ahead")
    # The rest is done by another worker, which knows nothing about the first part.
    await resume_agent(owner, run["id"], request["id"], ScriptedProvider(says("Sent")))
    trace = await read(owner, run["trace_id"])
    assert shape(trace) == [
        "agent Helper",
        "  model mock-1",
        "  approval Wait for approval",
        "  tool calculator",
        "  model mock-1",
    ]
    assert trace["duration_ms"] < 60_000
    asked = await read_span(owner, trace, "approval")
    assert asked["input"] == {"tool": "calculator", "arguments": CALCULATE}
    assert (asked["output"], asked["approval_id"]) == ({"comment": "Go ahead"}, request["id"])


async def test_a_workflow_paused_for_approval_inside_and_outside_of_an_agent(
    owner, guarded, helper_step
):
    flow = chain(flow_start(), approval("ask"), helper_step, output="{{ nodes.agent.text }}")
    run = await execute_flow(owner, flow)
    [request] = await pending(owner)
    await decide(owner, request["id"])
    provider = ScriptedProvider(calls("calculator", CALCULATE), says("Sent"))
    run = await advance(owner, run, provider)
    assert run["status"] == "waiting_approval"
    [request] = await pending(owner)
    await decide(owner, request["id"])
    [nested] = [e["agent_run_id"] for e in run["node_executions"] if e["agent_run_id"]]
    await resume_agent(owner, nested, request["id"], provider)
    run = await advance(owner, run)
    assert run["status"] == "succeeded", run
    assert shape(await read(owner, run["trace_id"])) == [
        "workflow Flow",
        "  step start",
        "  step ask",
        "    approval Wait for approval",
        "  step agent",
        "    agent Helper",
        "      model mock-1",
        "      approval Wait for approval",
        "      tool calculator",
        "      model mock-1",
        "  step end",
    ]


async def test_retries_of_a_step_and_a_rejection(owner, monkeypatch):
    fake = FakeTool(ToolError("first"), "fine")
    monkeypatch.setattr(tool_node, "find_tool", fake.bound)
    retry = {"max_attempts": 2, "backoff_seconds": 0}
    run = await execute_flow(owner, chain(flow_start(), tool(retry=retry), approval("ask")))
    [request] = await pending(owner)
    await decide(owner, request["id"], approved=False)
    run = await advance(owner, run)
    assert run["status"] == "failed"
    trace = await read(owner, run["trace_id"])
    assert shape(trace) == [
        "workflow Flow (error)",
        "  step start",
        "  step tool (error)",
        "  step tool",
        "  step ask",
        "    approval Wait for approval (rejected)",
    ]
    assert [s["attributes"]["agentforge.attempt"] for s in trace["spans"][2:4]] == [1, 2]


async def test_mcp_calls_are_inside_the_tool_that_made_them(owner, monkeypatch):
    async with demo_server() as demo:
        allow(monkeypatch, demo)
        tools = await list_tools(owner, await discover(owner, await register(owner, demo.url)))
        await enable(owner, tools["add"])
        await enable(owner, tools["fail"])
        ids = [tools["add"]["id"], tools["fail"]["id"]]
        agent, _ = await create_agent(owner, mcp_tools=ids)
        provider = ScriptedProvider(
            calls("demo__add", {"a": 1, "b": 2}), calls("demo__fail", {}), says("Done")
        )
        run = await execute(owner, agent, provider)
        step = node("mcp_tool", tool_id=ids[0], arguments={"a": 1, "b": 2})
        flow = await execute_flow(owner, chain(flow_start(), step))
    trace = await read(owner, run["trace_id"])
    assert shape(trace) == [
        "agent Helper",
        "  model mock-1",
        "  tool demo__add",
        "    mcp tools/call add",
        "  model mock-1",
        "  tool demo__fail (error)",
        "    mcp tools/call fail (error)",
        "  model mock-1",
    ]
    assert trace["spans"][3]["attributes"]["agentforge.mcp.server"] == "Demo"
    assert "    mcp tools/call add" in shape(await read(owner, flow["trace_id"]))


async def test_searches_and_memory(owner):
    base = await create_base(owner)
    await add(owner, base, "salaries.md", SECRET)
    agent, _ = await create_agent(
        owner, knowledge={"knowledge_base_ids": [base["id"]]}, memory={"namespaces": ["user"]}
    )
    thread = await new_thread(owner, agent)
    note = {"namespace": "user", "key": "diet", "value": "Vegan"}
    await turn(owner, agent, thread, "Hi", ScriptedProvider(calls("save_memory", note), says("Ok")))
    provider = ScriptedProvider(calls("search_knowledge", {"query": "salary"}), says("90000"))
    run = await turn(owner, agent, thread, "How much?", provider)
    trace = await read(owner, run["trace_id"])
    assert shape(trace) == [
        "agent Helper",
        "  memory Load conversation",
        "  memory Recall memory",
        "  model mock-1",
        "  tool search_knowledge",
        "    retrieval Search documents",
        "      embedding mock-embedding-1",
        "  model mock-1",
    ]
    assert trace["spans"][1]["attributes"]["agentforge.memory.turns"] == 1
    assert trace["spans"][2]["attributes"]["agentforge.memory.entries"] == 1
    found = await read_span(owner, trace, "retrieval")
    assert (found["input"], found["output"][0]["document"]) == ("salary", "salaries.md")


async def test_operations_that_were_cut_off_are_shown(owner, monkeypatch):
    """Their own records are only written at the end, which they never reach."""
    fake = FakeTool(30.0)
    monkeypatch.setattr(toolbox, "SOURCES", (fake.source,))
    agent, _ = await create_agent(owner, tools=["calculator"], limits={"timeout_seconds": 5})

    async def cancelled(provider) -> dict:
        run = await start(owner, agent)
        execution = asyncio.create_task(
            RunExecutor(owner.org_id, UUID(run["id"]), provider).execute()
        )
        async with asyncio.timeout(20):
            while not (fake.calls or (provider.requests and provider.slow)):  # noqa: ASYNC110
                await asyncio.sleep(0.02)
        await owner.client.post(f"/agent-runs/{run['id']}/cancel")
        await execution
        return await read(owner, run["trace_id"])

    slow_model = ScriptedProvider([30.0, *says("Never")])
    slow_model.slow = True
    trace = await cancelled(slow_model)
    assert shape(trace) == ["agent Helper (cancelled)", "  model mock-1 (interrupted)"]
    assert trace["spans"][1]["error_code"] == "interrupted"

    slow_tool = ScriptedProvider(calls("calculator", CALCULATE))
    slow_tool.slow = False
    trace = await cancelled(slow_tool)
    assert shape(trace) == [
        "agent Helper (cancelled)",
        "  model mock-1",
        "  tool calculator (interrupted)",
    ]
    assert (await read_span(owner, trace, "tool"))["input"] is None


async def test_secrets_never_reach_a_trace(owner):
    secret = "sk-proj-abcdef1234567890"
    agent, _ = await create_agent(owner, tools=["calculator"])
    provider = ScriptedProvider(
        ProviderError(ErrorKind.RATE_LIMIT, f"Refused {secret}"),
        calls("calculator", {"expression": secret}),
        says(f"Your key is {secret}"),
    )
    run = await execute(owner, agent, provider, f"My key is {secret}")
    trace = await read(owner, run["trace_id"])
    listed = await owner.client.get("/observability/traces")
    seen = [json.dumps(trace), listed.text]
    for span in trace["spans"]:
        url = f"/observability/traces/{trace['trace_id']}/spans/{span['id']}"
        seen.append((await owner.client.get(url)).text)
    errors = await owner.client.get("/observability/errors")
    assert errors.status_code == 200, errors.text
    seen.append(errors.text)
    assert "[redacted]" in "".join(seen)
    assert "abcdef1234567890" not in "".join(seen)


class TestWhoSeesWhat:
    @pytest.fixture
    async def private_run(self, owner) -> dict:
        """A run of the owner that quoted a document which only administrators may read."""
        base = await create_base(owner)
        await add(owner, base, "salaries.md", SECRET, allowed_role="admin")
        agent, _ = await create_agent(owner, knowledge={"knowledge_base_ids": [base["id"]]})
        run = await execute(
            owner, agent, ScriptedProvider(
                calls("search_knowledge", {"query": "salary"}),
                calls("ninety thousand", {}),
                ProviderError(ErrorKind.BAD_OUTPUT, "Expected JSON, got: ninety thousand"),
            ), "How much?",
        )  # fmt: skip
        assert run["status"] == "failed", run
        return run

    async def test_a_hidden_run_shows_its_shape_and_nothing_it_read(self, owner, join, private_run):
        developer = await join(owner, "developer")
        trace = await read(developer, private_run["trace_id"])
        assert (trace["output_hidden"], trace["error_code"]) == (True, "provider_bad_output")
        assert "  tool search_knowledge" in shape(trace)
        texts = [json.dumps({k: v for k, v in trace.items() if k != "spans"})]
        for span in trace["spans"]:
            assert span["error_message"] is None
            url = f"/observability/traces/{trace['trace_id']}/spans/{span['id']}"
            detail = (await developer.client.get(url)).json()
            assert detail["content_hidden"] is True
            assert detail["output"] is None
            # The question was typed by a person, as on the page of the run.
            assert detail["input"] == ("How much?" if span["kind"] == "agent" else None)
            texts.append(detail["error_message"] or "")
        errors = await developer.client.get("/observability/errors")
        assert {error["code"] for error in errors.json()} == {"provider_bad_output", "tool_failed"}
        texts.append(errors.text)
        texts.append((await developer.client.get("/observability/traces")).text)
        assert "ninety thousand" not in "".join(texts)
        assert "salaries.md" not in "".join(texts)

        mine = await read(owner, private_run["trace_id"])
        assert (mine["output_hidden"], mine["error_message"]) != (True, None)
        assert "ninety thousand" in (await read_span(owner, mine, "tool"))["output"]

    async def test_a_document_restricted_later_hides_its_name(self, owner, join):
        member = await join(owner, "developer")
        base = await create_base(owner)
        document = await add(owner, base, "salaries.md", SECRET)
        agent, _ = await create_agent(owner, knowledge={"knowledge_base_ids": [base["id"]]})
        provider = ScriptedProvider(calls("search_knowledge", {"query": "salary"}), says("Done"))
        run = await execute(member, agent, provider)
        trace = await read(member, run["trace_id"])
        access = {"visibility": "restricted", "allowed_roles": ["admin"]}
        await owner.client.patch(f"/documents/{document['id']}", json={"access": access})
        found = await read_span(member, trace, "retrieval")
        assert "salaries.md" not in json.dumps(found)
        assert found["output"][0]["document"] == "A document you cannot read"

    async def test_other_organizations_and_workspaces_get_a_404(self, owner, signup, join):
        agent, _ = await create_agent(owner)
        run = await execute(owner, agent, ScriptedProvider(says("Hi")))
        trace = await read(owner, run["trace_id"])
        url = f"/observability/traces/{run['trace_id']}"
        stranger = await signup("Stranger")
        for path in (url, f"{url}/spans/{trace['spans'][0]['id']}"):
            assert (await stranger.client.get(path)).status_code == 404
        assert (await stranger.client.get("/observability/traces")).json()["items"] == []

        member = await join(owner, "developer")
        assert (await member.client.get(url)).status_code == 200
        workspace = (await owner.client.get("/workspaces")).json()[0]["id"]
        response = await owner.client.patch(f"/workspaces/{workspace}", json={"restricted": True})
        assert response.status_code == 200, response.text
        assert (await member.client.get(url)).status_code == 404
        assert (await member.client.get("/observability/traces")).json()["items"] == []
        analytics = (await member.client.get("/observability/analytics")).json()
        assert (analytics["totals"]["succeeded"], analytics["agents"]) == (0, [])
        assert (await member.client.get("/observability/names")).json()["models"] == []

    async def test_unknown_ids(self, owner):
        agent, _ = await create_agent(owner)
        run = await execute(owner, agent, ScriptedProvider(says("Hi")))
        url = "/observability/traces"
        assert (await owner.client.get(f"{url}/{uuid4().hex}")).status_code == 404
        assert (await owner.client.get(f"{url}/not-an-id")).status_code == 422
        assert (
            await owner.client.get(f"{url}/{run['trace_id']}/spans/{'0' * 16}")
        ).status_code == 404


class TestWhenTelemetryFails:
    """Losing spans must never cost a run."""

    @pytest.fixture
    async def remembering(self, owner) -> dict:
        """Every run of this agent records one span: it reads its memory."""
        agent, _ = await create_agent(owner, memory={"namespaces": ["agent"]})
        return agent

    async def test_a_database_that_does_not_accept_spans(self, owner, remembering, monkeypatch):
        attempts = 0

        async def refuse(self, *_):
            nonlocal attempts
            attempts += 1
            raise OperationalError("INSERT", {}, Exception("The disk is full"))

        monkeypatch.setattr(spans._Buffer, "_store", refuse)
        run = await execute(owner, remembering, ScriptedProvider(says("Fine")))
        assert (run["status"], run["output"]) == ("succeeded", "Fine")
        assert await spans.flush() is False
        assert attempts >= 1
        monkeypatch.undo()
        # Nothing was lost: it is written once the database is back.
        assert "  memory Recall memory" in shape(await read(owner, run["trace_id"]))

    async def test_flushing_waits_for_a_write_that_has_already_started(
        self, owner, remembering, monkeypatch
    ):
        """Otherwise a worker that stops would close the database in the middle of it."""
        store, started = spans._Buffer._store, asyncio.Event()

        async def slowly(self, *arguments):
            started.set()
            await asyncio.sleep(0.2)
            await store(self, *arguments)

        monkeypatch.setattr(spans._Buffer, "_store", slowly)
        run = await execute(owner, remembering, ScriptedProvider(says("Fine")))
        first = asyncio.create_task(spans.flush())
        await started.wait()
        assert await spans.flush()
        trace = await owner.client.get(f"/observability/traces/{run['trace_id']}")
        assert "memory" in {span["kind"] for span in trace.json()["spans"]}
        await first

    async def test_spans_beyond_the_limit_are_counted_in_the_trace(
        self, owner, remembering, monkeypatch
    ):
        await spans.flush()
        monkeypatch.setattr(spans, "_MAX_WAITING", 0)
        run = await execute(owner, remembering, ScriptedProvider(says("Fine")))
        assert run["status"] == "succeeded"
        trace = await read(owner, run["trace_id"])
        [lost] = [span for span in trace["spans"] if span["kind"] == "lost"]
        assert lost["attributes"] == {"count": 1}
        assert "  memory Recall memory" not in shape(trace)
        totals = (await owner.client.get("/observability/analytics")).json()["totals"]
        assert totals["lost_spans"] == 1

    async def test_a_run_deleted_in_the_meantime_does_not_block_the_others(
        self, owner, remembering
    ):
        gone = await execute(owner, remembering, ScriptedProvider(says("Gone")))
        connection = await owner_connection()
        try:
            await connection.execute("DELETE FROM agent_runs WHERE id = $1", UUID(gone["id"]))
        finally:
            await connection.close()
        run = await execute(owner, remembering, ScriptedProvider(says("Fine")))
        assert await spans.flush()
        assert "  memory Recall memory" in shape(await read(owner, run["trace_id"]))

    async def test_spans_are_written_without_being_asked(self, owner, remembering, monkeypatch):
        monkeypatch.setattr(spans, "_WRITE_DELAY_SECONDS", 0.01)
        run = await execute(owner, remembering, ScriptedProvider(says("Fine")))
        url = f"/observability/traces/{run['trace_id']}"
        async with asyncio.timeout(20):
            while "memory" not in {  # noqa: ASYNC110
                span["kind"] for span in (await owner.client.get(url)).json()["spans"]
            }:
                await asyncio.sleep(0.02)


async def test_log_lines_carry_the_trace_and_the_span(owner, capsys):
    import structlog

    agent, _ = await create_agent(owner, tools=["calculator"])
    seen = []

    class Watching(FakeTool):
        async def _run(self, arguments: dict) -> str:
            seen.append(structlog.contextvars.get_contextvars())
            return "42"

    fake = Watching()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(toolbox, "SOURCES", (fake.source,))
        run = await start(owner, agent)
        provider = ScriptedProvider(calls("calculator", CALCULATE), says("42"))
        # In a task of its own, as in the worker, so nothing stays behind in this test.
        await asyncio.create_task(RunExecutor(owner.org_id, UUID(run["id"]), provider).execute())
    trace = await read(owner, run["trace_id"])
    [context] = seen
    [called] = [span for span in trace["spans"] if span["kind"] == "tool"]
    assert (context["trace_id"], context["span_id"]) == (run["trace_id"], called["id"])


async def test_an_agent_inside_a_workflow_logs_the_trace_of_the_workflow(owner, monkeypatch):
    import structlog

    helper, _ = await create_agent(owner, tools=["calculator"])
    seen = []

    class Watching(FakeTool):
        async def _run(self, arguments: dict) -> str:
            seen.append(structlog.contextvars.get_contextvars()["trace_id"])
            return "42"

    monkeypatch.setattr(toolbox, "SOURCES", (Watching().source,))
    step = node("agent", agent_version_id=helper["latest_version_id"], input="Go")
    run = await begin(owner, await save(owner, chain(flow_start(), step)))
    provider = ScriptedProvider(calls("calculator", CALCULATE), says("42"))
    await advance(owner, run, provider)
    assert seen == [run["trace_id"]]
