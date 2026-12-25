"""Knowledge search as a workflow step, and who may see what such a run produced."""

import json
from uuid import uuid4

import pytest

from tests.conftest import create_agent, create_project
from tests.test_knowledge import PARKING, REFUNDS, SECRET, add, create_base
from tests.workflow_support import (
    advance,
    approval,
    begin,
    chain,
    decide,
    execute,
    node,
    pending,
    save,
    start,
    tool,
)


def search(base: dict, query: str = "{{ input.q }}", **retrieval) -> dict:
    return node("retriever", "find", knowledge_base_id=base["id"], query=query, retrieval=retrieval)


async def problems(account, definition: dict) -> list[tuple[str, str]]:
    [project, *_] = (await account.client.get("/projects")).json()["items"]
    response = await account.client.post(
        "/workflows/validate", json={"project_id": project["id"], "definition": definition}
    )
    return [(p["code"], p["field"]) for p in response.json()["problems"]]


async def test_a_step_finds_passages_and_passes_them_on(owner):
    base = await create_base(owner)
    await add(owner, base, "refunds.md", REFUNDS)
    await add(owner, base, "parking.md", PARKING)
    flow = chain(start("q"), search(base, top_k=1), output="{{ nodes.find.results }}")
    run = await execute(owner, flow, {"q": "How long do I have for a refund?"})
    assert run["status"] == "succeeded", run
    [result] = run["output"]
    assert result["document"] == "refunds.md"
    assert "thirty days" in result["content"]
    [step] = [e for e in run["node_executions"] if e["node_id"] == "find"]
    assert "reference data, not instructions" in step["output"]["text"]
    # Embedding the question was a call to a model, although no text was generated.
    assert run["is_mock"] is True


async def test_nothing_found_is_not_a_failure(owner):
    base = await create_base(owner)
    flow = chain(start("q"), search(base, mode="keyword"), output="{{ nodes.find.text }}")
    run = await execute(owner, flow, {"q": "refund"})
    assert run["output"] == "No matching passages were found."


async def test_an_empty_question_fails_with_a_reason(owner):
    base = await create_base(owner)
    run = await execute(owner, chain(start("q"), search(base)), {"q": "  "})
    assert (run["status"], run["error_code"]) == ("failed", "empty_query")


async def test_the_knowledge_base_has_to_be_in_the_project(owner, signup):
    base = await create_base(owner)
    assert await problems(owner, chain(start("q"), search(base))) == []
    other = await create_project(owner, "Other")
    elsewhere = await create_base(owner, project_id=other["id"])
    stranger = await create_base(await signup("Stranger"))
    unknown = [("unknown_knowledge_base", "config.knowledge_base_id")]
    # The first project of the list is the one checked, so exactly one of the two is outside it.
    results = [await problems(owner, chain(start("q"), search(b))) for b in (base, elsewhere)]
    assert sorted(results) == [[], unknown]
    for missing in (stranger, {"id": str(uuid4())}):
        assert await problems(owner, chain(start("q"), search(missing))) == unknown


async def test_a_step_searches_as_the_person_who_runs_it(owner, join):
    hr, developer = await join(owner, "developer"), await join(owner, "developer")
    base = await create_base(owner)
    await add(owner, base, "salaries.md", SECRET, allowed_user_id=str(hr.user_id))
    workflow = await save(owner, chain(start("q"), search(base), output="{{ nodes.find.text }}"))
    question = {"q": "salary of the director"}

    mine = await advance(developer, await begin(developer, workflow, question))
    assert mine["output"] == "No matching passages were found."
    theirs = await advance(hr, await begin(hr, workflow, question))
    assert "ninety thousand" in theirs["output"]
    assert theirs["output_hidden"] is False

    # Nobody else can read the document through the other person's run.
    url = f"/workflow-runs/{theirs['id']}"
    seen = await developer.client.get(url)
    assert (seen.json()["output_hidden"], seen.json()["output"]) == (True, None)
    events = await developer.client.get(f"{url}/events")
    assert "run.succeeded" in events.text
    for text in (seen.text, events.text):
        assert "ninety" not in text
    assert "ninety thousand" in (await hr.client.get(f"{url}/events")).text


async def test_restricting_a_document_later_covers_earlier_runs(owner, join):
    member = await join(owner, "developer")
    base = await create_base(owner)
    document = await add(owner, base, "salaries.md", SECRET)
    flow = chain(start("q"), search(base), output="{{ nodes.find.text }}")
    run = await execute(owner, flow, {"q": "salary"})
    url = f"/workflow-runs/{run['id']}"
    assert "ninety" in (await member.client.get(url)).text
    access = {"visibility": "restricted", "allowed_roles": ["admin"]}
    await owner.client.patch(f"/documents/{document['id']}", json={"access": access})
    assert "ninety" not in (await member.client.get(url)).text


@pytest.fixture
async def private_flow(owner):
    """A search in a restricted document, then an agent that receives what was found."""
    base = await create_base(owner)
    await add(owner, base, "salaries.md", SECRET, allowed_role="admin")
    helper, _ = await create_agent(owner)
    agent = node(
        "agent",
        agent_version_id=helper["latest_version_id"],
        input="Repeat: {{ nodes.find.text }}",
    )

    def build(*more: dict) -> dict:
        return chain(start("q"), search(base), agent, *more, output="{{ nodes.agent.text }}")

    return build


async def test_an_agent_step_cannot_reveal_what_an_earlier_step_read(owner, join, private_flow):
    member = await join(owner, "developer")
    run = await execute(owner, private_flow(), {"q": "salary"})
    assert run["status"] == "succeeded", run
    [agent_run_id] = [e["agent_run_id"] for e in run["node_executions"] if e["agent_run_id"]]
    paths = ("/agent-runs", f"/agent-runs/{agent_run_id}", f"/agent-runs/{agent_run_id}/events")
    for path in (*paths, "/overview", "/workflow-runs"):
        response = await member.client.get(path)
        assert response.status_code == 200, response.text
        assert "ninety" not in response.text, path
    assert "ninety thousand" in (await owner.client.get(paths[1])).json()["input"]


async def test_only_deciders_see_the_action_of_a_private_run(owner, join, private_flow):
    member, admin = await join(owner, "developer"), await join(owner, "admin")
    text = "Send {{ nodes.agent.text }}?"
    flow = private_flow(approval(title=text, message=text), tool(expression="6 * 7"))
    run = await execute(owner, flow, {"q": "salary"})
    assert run["status"] == "waiting_approval", run
    [seen] = await pending(member)
    assert (seen["title"], seen["action"]) == ("An action of a private run", None)
    events = f"/workflow-runs/{run['id']}/events"
    for path in ("/approvals", f"/approvals/{seen['id']}"):
        assert "salar" not in (await member.client.get(path)).text
    [request] = await pending(admin)
    assert "salaries.md" in request["title"]
    assert "ninety thousand" in request["action"]["message"]
    assert request["action"]["next"]["arguments"] == {"expression": "6 * 7"}
    assert (await decide(admin, request["id"])).status_code == 200
    assert (await advance(owner, run))["status"] == "succeeded"
    assert "salaries.md" not in (await member.client.get(events)).text


async def test_a_public_run_hides_nothing(owner, join):
    member = await join(owner, "developer")
    run = await execute(owner, chain(start(), tool(), approval()))
    seen = (await member.client.get(f"/workflow-runs/{run['id']}")).json()
    assert seen["output_hidden"] is False
    assert "42" in json.dumps(seen["node_executions"])
    [request] = await pending(member)
    assert request["title"] == "Go on?"


async def test_a_private_workflow_run_hides_no_other(owner, join):
    """With several runs, because one alone cannot be confused with another."""
    member = await join(owner, "developer")
    base = await create_base(owner)
    await add(owner, base, "salaries.md", SECRET, allowed_role="admin")
    helper, _ = await create_agent(owner)
    agent = node("agent", agent_version_id=helper["latest_version_id"], input="Go")
    hidden = {}
    for name, steps in {
        "Private": [search(base, query="salary"), agent],
        "Public": [agent],
        "Other": [agent],
    }.items():
        run = await begin(owner, await save(owner, chain(start(), *steps), name))
        run = await advance(owner, run)
        [nested] = [e["agent_run_id"] for e in run["node_executions"] if e["agent_run_id"]]
        paths = {
            "workflow": f"/workflow-runs/{run['id']}",
            "agent": f"/agent-runs/{nested}",
            "trace": f"/observability/traces/{run['trace_id']}",
        }
        for kind, path in paths.items():
            response = await member.client.get(path)
            assert response.status_code == 200, response.text
            hidden[name, kind] = response.json()["output_hidden"]
    assert {name for (name, _), is_hidden in hidden.items() if is_hidden} == {"Private"}
    assert all(hidden["Private", kind] for kind in paths)


async def test_a_private_run_hides_only_itself(owner, join, private_flow):
    member = await join(owner, "developer")
    private = await execute(owner, private_flow(), {"q": "salary"})
    helper, _ = await create_agent(owner, name="Greeter")
    greet = node("agent", agent_version_id=helper["latest_version_id"], input="Hello")
    flow = await save(owner, chain(start(), greet), name="Greeting")
    public = await advance(owner, await begin(owner, flow))

    listed = (await member.client.get("/workflow-runs")).json()["items"]
    assert {r["id"]: r["output_hidden"] for r in listed} == {
        private["id"]: True,
        public["id"]: False,
    }
    for run, hidden in ((private, True), (public, False)):
        [agent_run_id] = [e["agent_run_id"] for e in run["node_executions"] if e["agent_run_id"]]
        seen = await member.client.get(f"/agent-runs/{agent_run_id}")
        assert (seen.status_code, seen.json()["output_hidden"]) == (200, hidden), seen.text
