"""Errors of runs that are hidden from somebody. An error can quote the answer."""

import json

import pytest

from agentforge.core.redis import get_redis
from agentforge.gateway.types import ErrorKind, ProviderError
from agentforge.services.run_privacy import ERROR_HIDDEN
from tests import evaluation_support as evaluation
from tests.conftest import create_agent
from tests.support import ScriptedProvider, calls, execute
from tests.test_knowledge import SECRET, add, create_base
from tests.workflow_support import advance, begin, chain, mock_model, node, save
from tests.workflow_support import start as flow_start

SEARCH = calls("search_knowledge", {"query": "salary"})


def quoting() -> ProviderError:
    return ProviderError(ErrorKind.BAD_OUTPUT, "Expected JSON, got: ninety thousand")


@pytest.fixture
async def base(owner) -> dict:
    """Holds a document that only administrators may read."""
    created = await create_base(owner)
    await add(owner, created, "salaries.md", SECRET, allowed_role="admin")
    return created


@pytest.fixture
async def reader(owner, base) -> dict:
    agent, _ = await create_agent(owner, knowledge={"knowledge_base_ids": [base["id"]]})
    return agent


async def get(account, url: str):
    response = await account.client.get(url)
    assert response.status_code == 200, (url, response.text)
    return response


async def test_the_error_of_a_hidden_run_is_replaced_everywhere(owner, join, reader):
    member = await join(owner, "developer")
    run = await execute(owner, reader, ScriptedProvider(SEARCH, quoting()))
    assert run["status"] == "failed", run
    page, stream = f"/agent-runs/{run['id']}", f"/agent-runs/{run['id']}/events"

    async def check() -> None:
        for url in (page, stream, "/agent-runs", "/overview"):
            assert "ninety thousand" in (await get(owner, url)).text, url
            theirs = (await get(member, url)).text
            assert "ninety" not in theirs, url
            assert ERROR_HIDDEN in theirs, url
            assert "provider_bad_output" in theirs, url

    await check()
    seen = (await get(member, page)).json()
    assert (seen["error_code"], seen["error_message"]) == ("provider_bad_output", ERROR_HIDDEN)
    worked, *attempts = seen["model_invocations"]
    assert (worked["error_code"], worked["error_message"]) == (None, None)
    assert {(a["error_code"], a["error_message"]) for a in attempts} == {
        ("provider_bad_output", ERROR_HIDDEN)
    }
    # Events of calls that worked have an empty error, which must not look like a hidden one.
    events = [
        json.loads(line.removeprefix("data: "))
        for line in (await get(member, stream)).text.splitlines()
        if line.startswith("data: ")
    ]
    shown = [event["error"] for event in events if "error" in event]
    assert shown == [None] + [ERROR_HIDDEN] * len(attempts)

    # Later, the stream has expired, and its last event is made from the stored run.
    await get_redis().delete(f"run:{run['id']}:events")
    await check()


async def test_the_error_of_a_run_that_others_may_read_is_shown(owner, join):
    member = await join(owner, "developer")
    agent, _ = await create_agent(owner)
    run = await execute(owner, agent, ScriptedProvider(quoting()))
    for url in (f"/agent-runs/{run['id']}", f"/agent-runs/{run['id']}/events", "/agent-runs"):
        assert "ninety thousand" in (await get(member, url)).text, url


async def test_errors_inside_a_hidden_workflow_run(owner, join, base, reader):
    member = await join(owner, "developer")
    search = node("retriever", "find", knowledge_base_id=base["id"], query="salary")
    model = await mock_model(owner)
    steps = {
        "llm": node("llm", model=model, prompt="Repeat: {{ nodes.find.text }}"),
        "agent": node("agent", agent_version_id=reader["latest_version_id"], input="Go"),
    }
    for kind, step in steps.items():
        flow = await save(owner, chain(flow_start(), search, step), name=kind)
        run = await advance(owner, await begin(owner, flow), ScriptedProvider(quoting()))
        assert run["status"] == "failed", run
        urls = [f"/workflow-runs/{run['id']}", f"/workflow-runs/{run['id']}/events"]
        nested = [e["agent_run_id"] for e in run["node_executions"] if e["agent_run_id"]]
        assert len(nested) == (kind == "agent")
        urls += [f"/agent-runs/{i}{end}" for i in nested for end in ("", "/events")]
        for url in (*urls, "/workflow-runs", "/agent-runs", "/overview"):
            theirs = (await get(member, url)).text
            assert "ninety" not in theirs, (kind, url)
        for url in urls:
            assert "ninety thousand" in (await get(owner, url)).text, (kind, url)
            assert "provider_bad_output" in (await get(member, url)).text, (kind, url)


async def test_the_result_of_an_experiment_repeats_no_hidden_error(owner, join, reader):
    member = await join(owner, "evaluator")
    dataset = await evaluation.create_dataset(owner, ["Pay?"])
    exact = await evaluation.create_evaluator(owner, "exact_match")
    experiment = await evaluation.begin(owner, dataset, [reader], [exact])
    await evaluation.advance(owner, experiment, ScriptedProvider(SEARCH, quoting()))
    [[result]] = [row["results"] for row in await evaluation.rows(owner, experiment)]
    assert (result["status"], result["error_code"]) == ("failed", "provider_bad_output")
    for url in (
        f"/experiments/{experiment['id']}/results",
        f"/experiment-results/{result['id']}",
        f"/experiments/{experiment['id']}/export?format=csv",
        f"/experiments/{experiment['id']}/export?format=json",
        f"/agent-runs?experiment_id={experiment['id']}",
    ):
        assert "ninety thousand" in (await get(owner, url)).text, url
        theirs = (await get(member, url)).text
        assert "ninety" not in theirs, url
        assert ERROR_HIDDEN in theirs, url
