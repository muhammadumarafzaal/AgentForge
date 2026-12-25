"""Drafts of the assistants, and the only way one of them becomes a change."""

import asyncio
from uuid import UUID

import pytest

from agentforge.assistants.definitions import WORKFLOW_EXAMPLE
from agentforge.assistants.toolkit import MAX_DRAFTS
from agentforge.workflows.definition import NodeType
from agentforge.workflows.validation import validate
from tests.assistant_support import answer, confirm, enable, proposal, use
from tests.conftest import create_agent, create_project, create_provider, default_workspace
from tests.evaluation_support import sql
from tests.support import ScriptedProvider, says
from tests.workflow_support import chain, save, start, transform


def _config(ref: dict, **fields) -> dict:
    return {"system_prompt": "Answer briefly.", "model": {"primary": ref}} | fields


async def _draft(account, ref: dict, name="Support helper", **config) -> dict:
    projects = (await account.client.get("/projects")).json()["items"]
    project = projects[0] if projects else await create_project(account)
    provider = ScriptedProvider(
        use("propose_agent", project_id=project["id"], name=name, config=_config(ref, **config)),
        says("Please review it"),
    )
    turn = await answer(account, provider, "Build it", assistant="agent_builder")
    assert len(turn["proposal_ids"]) == 1, turn
    return await proposal(account, turn)


async def _agents(account) -> list[dict]:
    return (await account.client.get("/agents")).json()["items"]


def _code(response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


async def test_a_confirmed_agent_is_exactly_the_draft(owner):
    ref = await enable(owner)
    drafted = await _draft(owner, ref, tools=["calculator"])
    assert (drafted["kind"], drafted["status"]) == ("create_agent", "pending")
    assert (drafted["name"], drafted["before"]) == ("Support helper", None)
    assert drafted["names"][ref["provider_id"]] == "Real"
    assert await _agents(owner) == []

    response = await confirm(owner, drafted)
    assert response.status_code == 200, response.text
    settled = response.json()
    assert settled["status"] == "confirmed"
    [agent] = await _agents(owner)
    assert (agent["id"], agent["name"]) == (settled["resource_id"], "Support helper")
    version = (await owner.client.get(f"/agent-versions/{agent['latest_version_id']}")).json()
    assert version["config"] == drafted["after"]
    audit = (await owner.client.get("/organizations/current/audit-logs")).json()["items"]
    entries = {entry["action"]: entry["details"] for entry in audit}
    assert entries["assistant.proposal_confirmed"]["changed"] == agent["id"]
    assert "agent.created" in entries


async def test_a_proposal_is_carried_out_once(owner):
    drafted = await _draft(owner, await enable(owner))
    responses = await asyncio.gather(*(confirm(owner, drafted) for _ in range(4)))
    assert sorted(r.status_code for r in responses) == [200, 409, 409, 409]
    assert _code(await confirm(owner, drafted)) == (409, "already_decided")
    assert len(await _agents(owner)) == 1
    dismissed = await owner.client.post(f"/assistant/proposals/{drafted['id']}/dismiss")
    assert _code(dismissed) == (409, "already_decided")


async def test_only_the_person_it_was_made_for_can_settle_it(owner, join, signup):
    ref = await enable(owner)
    developer = await join(owner, "developer")
    drafted = await _draft(developer, ref)
    for account in (owner, await join(owner, "admin"), await signup("Mallory")):
        url = f"/assistant/proposals/{drafted['id']}"
        assert (await account.client.get(url)).status_code == 404
        assert (await confirm(account, drafted)).status_code == 404
        assert (await account.client.post(f"{url}/dismiss")).status_code == 404
    assert await _agents(owner) == []


async def test_an_expired_or_dismissed_proposal_does_nothing(owner):
    ref = await enable(owner)
    expired = await _draft(owner, ref)
    await sql(
        "UPDATE assistant_proposals SET expires_at = now() - interval '1 second' WHERE id = $1",
        UUID(expired["id"]),
    )
    seen = await owner.client.get(f"/assistant/proposals/{expired['id']}")
    assert seen.json()["status"] == "expired"
    assert _code(await confirm(owner, expired)) == (409, "proposal_expired")
    dismissed = await _draft(owner, ref)
    response = await owner.client.post(f"/assistant/proposals/{dismissed['id']}/dismiss")
    assert response.json()["status"] == "dismissed"
    assert _code(await confirm(owner, dismissed)) == (409, "already_decided")
    assert await _agents(owner) == []


async def test_only_what_the_person_saw_is_carried_out(owner):
    ref = await enable(owner)
    first, second = await _draft(owner, ref, "One"), await _draft(owner, ref, "Two")
    response = await confirm(owner, first, digest=second["digest"])
    assert _code(response) == (409, "proposal_changed")
    # Someone with access to the database exchanges the content.
    await sql(
        "UPDATE assistant_proposals SET payload = (SELECT payload FROM assistant_proposals "
        "WHERE id = $2) WHERE id = $1",
        UUID(first["id"]),
        UUID(second["id"]),
    )
    assert _code(await confirm(owner, first)) == (409, "proposal_changed")
    assert await _agents(owner) == []


async def test_a_lost_permission_counts_at_the_moment_of_confirming(owner, join):
    ref = await enable(owner)
    developer = await join(owner, "developer")
    drafted = await _draft(developer, ref)
    member = f"/organizations/current/members/{developer.user_id}"
    await owner.client.patch(member, json={"role": "evaluator"})
    assert (await confirm(developer, drafted)).status_code == 403
    await owner.client.patch(member, json={"role": "developer"})
    workspace = await default_workspace(owner)
    await owner.client.patch(f"/workspaces/{workspace}", json={"restricted": True})
    assert (await confirm(developer, drafted)).status_code == 404
    assert await _agents(owner) == []


async def test_a_refused_change_leaves_the_proposal_open(owner):
    ref = await enable(owner)
    drafted = await _draft(owner, ref, "Taken")
    blocker, _ = await create_agent(owner, "Taken")
    assert (await confirm(owner, drafted)).status_code == 409
    seen = await owner.client.get(f"/assistant/proposals/{drafted['id']}")
    assert seen.json()["status"] == "pending"
    await owner.client.patch(f"/agents/{blocker['id']}", json={"name": "Moved"})
    assert (await confirm(owner, drafted)).status_code == 200


async def test_resources_are_checked_again_when_confirming(owner):
    await enable(owner)
    other = await create_provider(owner, name="Going")
    drafted = await _draft(owner, {"provider_id": other["id"], "model": "mock-1"})
    assert (await owner.client.delete(f"/providers/{other['id']}")).status_code == 204
    assert (await confirm(owner, drafted)).status_code == 422
    assert await _agents(owner) == []


async def test_a_new_version_of_an_agent_and_a_target_that_changed(owner):
    await enable(owner)
    agent, _ = await create_agent(owner, "Helper")
    changes = {"system_prompt": "Be kind."}

    async def draft() -> dict:
        provider = ScriptedProvider(
            use("propose_agent_version", agent_id=agent["id"], changes=changes, note="Kinder"),
            says("Look"),
        )
        return await proposal(owner, await answer(owner, provider, assistant="agent_builder"))

    first, second = await draft(), await draft()
    assert (first["base_version"], first["target_id"], first["note"]) == (1, agent["id"], "Kinder")
    # Everything that was not named stays as it is.
    assert first["after"] == first["before"] | changes
    assert (await confirm(owner, first)).status_code == 200
    now = (await owner.client.get(f"/agents/{agent['id']}")).json()
    assert now["latest_version"] == 2
    assert _code(await confirm(owner, second)) == (409, "target_changed")
    assert (await owner.client.get(f"/agents/{agent['id']}")).json()["latest_version"] == 2


async def test_an_archived_target_is_refused(owner):
    await enable(owner)
    agent, _ = await create_agent(owner, "Helper")
    provider = ScriptedProvider(
        use("propose_agent_version", agent_id=agent["id"], changes={"system_prompt": "New"}),
        says("Look"),
    )
    drafted = await proposal(owner, await answer(owner, provider, assistant="agent_builder"))
    archived = await owner.client.patch(f"/agents/{agent['id']}", json={"archived": True})
    assert archived.status_code == 200, archived.text
    assert (await confirm(owner, drafted)).status_code == 409


async def test_an_invalid_agent_goes_back_to_the_model(owner):
    ref = await enable(owner)
    project = await create_project(owner)
    good = {"project_id": project["id"], "name": "Helper", "config": _config(ref)}
    provider = ScriptedProvider(
        use("propose_agent", **good | {"config": _config(ref, temperature=5)}),
        use("propose_agent", **good | {"config": _config(ref, tools=["shell"])}),
        use("propose_agent", **good | {"config": _config(ref | {"model": "gpt-99"})}),
        use("propose_agent", **good),
        says("Now it is valid"),
    )
    turn = await answer(owner, provider, assistant="agent_builder")
    assert [c["status"] for c in turn["tool_calls"]] == ["failed"] * 3 + ["succeeded"]
    assert "config.temperature: Extra inputs" in provider.requests[1].messages[-1].content
    assert len(turn["proposal_ids"]) == 1


async def test_a_model_that_never_gets_it_right_stops_drafting(owner):
    ref = await enable(owner)
    project = await create_project(owner)
    wrong_tool = _config(ref, tools=["shell"])
    bad = use("propose_agent", project_id=project["id"], name="Helper", config=wrong_tool)
    provider = ScriptedProvider(*[bad] * (MAX_DRAFTS + 1), says("I could not do it"))
    turn = await answer(owner, provider, assistant="agent_builder")
    assert turn["status"] == "succeeded"
    assert "Stop drafting" in turn["tool_calls"][-1]["output"]
    assert turn["proposal_ids"] == []


def test_the_example_in_the_prompt_is_a_valid_workflow():
    assert validate(WORKFLOW_EXAMPLE, list(NodeType))[1] == []


async def test_a_workflow_is_validated_corrected_and_created(owner):
    await enable(owner)
    project = await create_project(owner)
    good = chain(start("text"), transform("copy", text="{{ input.text }}"))
    unknown = chain(start("text"), transform("copy", text="{{ input.missing }}"))
    fields = {"project_id": project["id"], "name": "Copy"}
    provider = ScriptedProvider(
        use("propose_workflow", **fields, definition=unknown),
        use("propose_workflow", **fields, definition={"nodes": [], "edges": []}),
        use("propose_workflow", **fields, definition=good),
        says("Look at it"),
    )
    turn = await answer(owner, provider, assistant="workflow_planner")
    assert [c["status"] for c in turn["tool_calls"]] == ["failed", "failed", "succeeded"]
    # The problem names the step it belongs to.
    assert '"copy"' in provider.requests[1].messages[-1].content
    drafted = await proposal(owner, turn)
    assert drafted["kind"] == "create_workflow"
    settled = await confirm(owner, drafted)
    assert settled.status_code == 200, settled.text
    [created] = (await owner.client.get("/workflows")).json()["items"]
    assert (created["id"], created["name"]) == (settled.json()["resource_id"], "Copy")


async def test_a_new_version_of_a_workflow(owner):
    await enable(owner)
    workflow = await save(owner, chain(start("text")))
    changed = chain(start("text"), transform("copy", text="{{ input.text }}"))
    script = [
        use("propose_workflow_version", workflow_id=workflow["id"], definition=changed),
        says("Look"),
    ]
    drafts = [
        await proposal(
            owner, await answer(owner, ScriptedProvider(*script), assistant="workflow_planner")
        )
        for _ in range(2)
    ]
    assert len(drafts[0]["before"]["nodes"]) == 2
    assert len(drafts[0]["after"]["nodes"]) == 3
    assert (await confirm(owner, drafts[0])).status_code == 200
    assert _code(await confirm(owner, drafts[1])) == (409, "target_changed")
    now = (await owner.client.get(f"/workflows/{workflow['id']}")).json()
    assert now["latest_version"] == 2


async def test_a_later_answer_can_read_the_proposal(owner):
    drafted = await _draft(owner, await enable(owner))
    provider = ScriptedProvider(use("get_proposal", proposal_id=drafted["id"]), says("As drafted"))
    turn = await answer(owner, provider, "And now?", thread_id=drafted["thread_id"])
    assert drafted["id"] in provider.requests[0].messages[1].content
    assert "Support helper" in provider.requests[1].messages[-1].content
    assert turn["status"] == "succeeded"


@pytest.mark.parametrize("role", ["evaluator", "viewer"])
async def test_roles_without_write_access_cannot_confirm(owner, join, role):
    drafted = await _draft(owner, await enable(owner))
    assert (await confirm(await join(owner, role), drafted)).status_code == 403
