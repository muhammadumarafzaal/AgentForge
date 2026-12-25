import json
from uuid import uuid4

import pytest

from agentforge.api.routes import datasets as routes
from tests.conftest import create_project, default_workspace
from tests.evaluation_support import (
    create_dataset,
    create_evaluator,
    save_examples,
    simple_agent,
    sql,
    the_project,
)
from tests.support import ScriptedProvider, calls, execute, says, start
from tests.test_knowledge import SECRET, add, create_base


async def preview(account, data: bytes, format="csv"):
    return await account.client.post(
        "/datasets/import-preview", params={"format": format}, content=data
    )


async def version_of(account, version: dict) -> dict:
    url = f"/datasets/{version['dataset_id']}/versions/{version['number']}"
    return (await account.client.get(url)).json()


async def test_import_preview_save_and_export(owner):
    data = b'input,expected_output,tags\nHow long?,30 days,refunds;policy\n,oops,\n=1+1,"2",\n'
    response = await preview(owner, data)
    assert response.status_code == 200, response.text
    found = response.json()
    assert found["invalid_rows"] == 1
    assert [(e["row"], e["field"]) for e in found["errors"]] == [(3, "input")]
    # Looking at a file saves nothing.
    assert (await owner.client.get("/datasets")).json()["total"] == 0

    version = await create_dataset(owner, found["examples"])
    assert (version["number"], version["example_count"]) == (2, 2)
    stored = (await version_of(owner, version))["examples"]
    assert [(e["position"], e["input"], e["tags"]) for e in stored] == [
        (1, "How long?", ["refunds", "policy"]),
        (2, "=1+1", []),
    ]
    url = f"/datasets/{version['dataset_id']}/versions/2/export"
    for format in ("csv", "json", "jsonl"):
        exported = await owner.client.get(url, params={"format": format})
        assert exported.status_code == 200
        assert exported.headers["content-disposition"].endswith(f'dataset-v2.{format}"')
        assert (await preview(owner, exported.content, format)).json()["examples"] == (
            found["examples"]
        )
    assert "'=1+1" in (await owner.client.get(url, params={"format": "csv"})).text


async def test_unusable_and_large_files_are_refused(owner, monkeypatch):
    response = await preview(owner, b"question\nWhat?\n")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unreadable_file"
    assert "Unknown column 'question'" in response.json()["error"]["message"]
    assert (await preview(owner, b"a", "xlsx")).status_code == 422
    monkeypatch.setattr(routes, "MAX_FILE_BYTES", 100)
    assert (await preview(owner, b"input\n" + b"x" * 200)).status_code == 413


async def test_a_version_never_changes_and_edits_do_not_overwrite_each_other(owner):
    first = await create_dataset(owner, ["One"])
    second = await save_examples(owner, first, ["One", "Two"])
    assert second["number"] == 3
    # Somebody else still has the first one open.
    late = await owner.client.post(
        f"/datasets/{first['dataset_id']}/versions",
        json={"base_version": first["number"], "examples": []},
    )
    assert (late.status_code, late.json()["error"]["code"]) == (409, "version_conflict")
    assert [e["input"] for e in (await version_of(owner, first))["examples"]] == ["One"]
    listed = (await owner.client.get(f"/datasets/{first['dataset_id']}/versions")).json()["items"]
    assert [(v["number"], v["example_count"]) for v in listed] == [(3, 2), (2, 1), (1, 0)]


async def test_the_database_refuses_to_change_what_was_measured():
    granted = await sql(
        "SELECT table_name, privilege_type FROM information_schema.role_table_grants "
        "WHERE privilege_type IN ('UPDATE', 'DELETE') AND grantee LIKE '%app%' "
        "AND table_name IN ('dataset_versions', 'dataset_examples', 'evaluator_versions', "
        "'experiment_variants', 'experiment_evaluators')"
    )
    assert granted == []


async def test_names_are_unique_until_archived(owner):
    version = await create_dataset(owner, ["One"], name="Same")
    body = {"project_id": await the_project(owner), "name": "Same"}
    taken = await owner.client.post("/datasets", json=body)
    assert (taken.status_code, taken.json()["error"]["code"]) == (409, "name_taken")
    url = f"/datasets/{version['dataset_id']}"
    assert (await owner.client.patch(url, json={"archived": True})).status_code == 200
    assert (await owner.client.get("/datasets")).json()["total"] == 0
    assert (await owner.client.get("/datasets", params={"archived": True})).json()["total"] == 1
    refused = await owner.client.post(f"{url}/versions", json={"base_version": 2, "examples": []})
    assert refused.json()["error"]["code"] == "archived"
    assert (await owner.client.post("/datasets", json=body)).status_code == 201
    restored = await owner.client.patch(url, json={"archived": False})
    assert restored.json()["error"]["code"] == "name_taken"


class TestExampleFromRun:
    async def add(self, account, dataset, run, **options):
        return await account.client.post(
            f"/datasets/{dataset['dataset_id']}/examples", json={"run_id": run["id"]} | options
        )

    async def test_it_copies_what_was_asked_for(self, owner):
        dataset = await create_dataset(owner, ["Earlier"])
        agent = await simple_agent(owner, tools=["calculator"])
        run = await execute(
            owner,
            agent,
            ScriptedProvider(calls("calculator", {"expression": "6 * 7"}), says("42")),
            "What is 6 * 7?",
        )
        added = await self.add(owner, dataset, run, include_tools=True, tags=["maths"])
        assert added.status_code == 201, added.text
        assert added.json()["left_out_private"] is False
        corrected = await self.add(owner, dataset, run, expected_output="Forty-two")
        examples = (await version_of(owner, corrected.json()["version"]))["examples"]
        assert [e["input"] for e in examples] == ["Earlier", "What is 6 * 7?", "What is 6 * 7?"]
        assert [e["expected_output"] for e in examples] == [None, "42", "Forty-two"]
        assert examples[1]["expected_tools"] == [
            {"name": "calculator", "arguments": {"expression": "6 * 7"}}
        ]
        assert (examples[1]["tags"], examples[2]["expected_tools"]) == (["maths"], None)

    async def test_private_output_is_never_copied(self, owner):
        """Everyone in the project reads a dataset, also what its author alone may see."""
        base = await create_base(owner)
        await add(owner, base, "salaries.md", SECRET, allowed_user_id=str(owner.user_id))
        agent = await simple_agent(owner, knowledge={"knowledge_base_ids": [base["id"]]})
        run = await execute(
            owner,
            agent,
            ScriptedProvider(
                calls("search_knowledge", {"query": "salary"}), says("It is ninety thousand.")
            ),
            "What does the director earn?",
        )
        assert "ninety" in run["output"]
        dataset = await create_dataset(owner, [])
        added = await self.add(owner, dataset, run, include_tools=True)
        assert added.json()["left_out_private"] is True
        [example] = (await version_of(owner, added.json()["version"]))["examples"]
        assert example["input"] == "What does the director earn?"
        assert (example["expected_output"], example["expected_tools"]) == (None, None)

    async def test_refusals(self, owner, signup):
        dataset = await create_dataset(owner, [])
        agent = await simple_agent(owner)
        queued = await start(owner, agent)
        assert (await self.add(owner, dataset, queued)).json()["error"]["code"] == "not_finished"
        stranger = await signup("Stranger")
        theirs = await execute(stranger, await simple_agent(stranger), ScriptedProvider(says("x")))
        assert (await self.add(owner, dataset, theirs)).status_code == 404


async def test_evaluators_are_versioned_and_checked(owner):
    created = await create_evaluator(owner, "exact_match", ignore_case=True)
    assert [m["label"] for m in created["metrics"]] == ["Exact match"]
    url = f"/evaluators/{created['evaluator_id']}"
    changed = await owner.client.post(f"{url}/versions", json={"config": {"type": "exact_match"}})
    assert (changed.json()["number"], changed.json()["config"]["ignore_case"]) == (2, False)
    other = await owner.client.post(f"{url}/versions", json={"config": {"type": "contains"}})
    assert other.status_code == 422
    project_id = await the_project(owner)
    unknown = {"provider_id": str(uuid4()), "model": "m"}
    for config in (
        {"type": "vibes"},
        {"type": "json_schema", "output_schema": {"type": "nonsense"}},
        {"type": "retrieval", "k": 0},
        {"type": "judge", "criterion": "faithfulness", "model": unknown},
        {"type": "semantic_similarity", "model": unknown, "dimensions": 256},
    ):
        response = await owner.client.post(
            "/evaluators", json={"project_id": project_id, "name": "Wrong", "config": config}
        )
        assert response.status_code == 422, config


@pytest.mark.parametrize(
    ("role", "allowed"),
    [("admin", True), ("developer", True), ("evaluator", True), ("viewer", False)],
)
async def test_writes_follow_the_role(owner, join, role, allowed):
    dataset = await create_dataset(owner, ["One"])
    await simple_agent(owner)
    person = await join(owner, role)
    project_id = await the_project(owner)
    url = f"/datasets/{dataset['dataset_id']}"
    assert (await person.client.get(f"{url}/versions/2")).status_code == 200
    evaluator = {"project_id": project_id, "name": "E", "config": {"type": "exact_match"}}
    writes = [
        await person.client.post("/datasets", json={"project_id": project_id, "name": "New"}),
        await person.client.patch(url, json={"description": "Changed"}),
        await person.client.post(f"{url}/versions", json={"base_version": 2, "examples": []}),
        await preview(person, b"input\nx\n"),
        await person.client.post("/evaluators", json=evaluator),
    ]
    assert [w.status_code for w in writes] == ([201, 200, 201, 200, 201] if allowed else [403] * 5)


async def test_an_evaluator_cannot_edit_agents(owner, join):
    agent = await simple_agent(owner)
    person = await join(owner, "evaluator")
    response = await person.client.patch(f"/agents/{agent['id']}", json={"name": "Mine"})
    assert response.status_code == 403


async def test_other_tenants_and_restricted_workspaces_see_nothing(owner, signup, join):
    dataset = await create_dataset(owner, ["One"])
    evaluator = await create_evaluator(owner, "exact_match")
    stranger, member = await signup("Stranger"), await join(owner, "developer")
    workspace = await default_workspace(owner)
    await owner.client.patch(f"/workspaces/{workspace}", json={"restricted": True})
    url, mine = f"/datasets/{dataset['dataset_id']}", f"/evaluators/{evaluator['evaluator_id']}"
    for person in (stranger, member):
        for path in (
            url,
            f"{url}/versions",
            f"{url}/versions/2",
            f"{url}/versions/2/export?format=csv",
            mine,
        ):
            assert (await person.client.get(path)).status_code == 404
        assert (await person.client.patch(url, json={"name": "x"})).status_code == 404
        body = {"base_version": 2, "examples": []}
        assert (await person.client.post(f"{url}/versions", json=body)).status_code == 404
        config = {"config": {"type": "exact_match"}}
        assert (await person.client.post(f"{mine}/versions", json=config)).status_code == 404
        for path in ("/datasets", "/evaluators"):
            assert (await person.client.get(path)).json()["total"] == 0


async def test_an_example_belongs_to_the_project_of_its_run(owner):
    agent = await simple_agent(owner)
    run = await execute(owner, agent, ScriptedProvider(says("Hi")))
    other = await create_project(owner, "Other")
    created = await owner.client.post("/datasets", json={"project_id": other["id"], "name": "D"})
    response = await owner.client.post(
        f"/datasets/{created.json()['id']}/examples", json={"run_id": run["id"]}
    )
    assert response.status_code == 422, json.dumps(response.json())
