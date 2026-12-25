"""Exporting an organization's data, and deleting the organization."""

import io
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID
from zipfile import ZipFile

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from agentforge.core.config import get_settings
from agentforge.core.db import session_scope
from agentforge.execution import spans
from agentforge.models import Base
from agentforge.services import exports, lifecycle
from agentforge.services.exports import build_export
from agentforge.worker import remove_scheduled
from tests import evaluation_support as evaluation
from tests.conftest import PASSWORD, create_agent, create_provider, owner_connection
from tests.deployment_support import create_key, deploy
from tests.support import ScriptedProvider, says
from tests.test_knowledge import PARKING, SECRET, add, create_base, stored_files
from tests.test_memory import ask, new_thread, turn
from tests.test_memory import save as remember
from tests.workflow_support import approval, chain, execute, node, start

EXPORTS = "/organizations/current/exports"
DELETION = "/organizations/current/deletion"


async def fill(account) -> dict:
    """An organization that has something of everything, including references in every direction."""
    await create_provider(account, name="Paid", kind="openai", api_key="sk-live-provider-key-1")
    agent, _ = await create_agent(account, memory={"namespaces": ["user"]})
    base = await create_base(account)
    document = await add(account, base, "parking rules.md", PARKING)
    thread = await new_thread(account, agent)
    provider = ScriptedProvider(remember("user", "colour", "Likes teal."), says("Noted"))
    await turn(account, agent, thread, "Remember this", provider)
    flow = chain(
        start("q"),
        node("retriever", "find", knowledge_base_id=base["id"], query="{{ input.q }}"),
        node("agent", agent_version_id=agent["latest_version_id"], input="Go"),
        approval(),
    )
    waiting = await execute(account, flow, {"q": "parking"}, ScriptedProvider(says("Hi")))
    assert waiting["status"] == "waiting_approval"
    dataset = await evaluation.create_dataset(account, [{"input": "Hi", "expected_output": "Hi"}])
    exact = await evaluation.create_evaluator(account, "exact_match")
    experiment = await evaluation.begin(account, dataset, [agent], [exact])
    await evaluation.advance(account, experiment, ScriptedProvider(says("Hi")))
    await deploy(account, agent)
    key = await create_key(account)
    hook = await account.client.post("/webhooks", json={"url": "https://hooks.example.com/x"})
    assert hook.status_code == 201, hook.text
    retention = await account.client.put("/observability/retention", json={"days": 30})
    assert retention.status_code == 200, retention.text
    # They are written in the background, and must not arrive while a test counts rows.
    assert await spans.flush()
    return {
        "document": document,
        "secrets": ["sk-live-provider-key-1", key["key"], hook.json()["secret"]],
    }


async def export(account) -> ZipFile:
    created = await account.client.post(EXPORTS)
    assert created.status_code == 202, created.text
    await build_export(account.org_id, UUID(created.json()["id"]))
    [newest, *_] = (await account.client.get(EXPORTS)).json()
    assert newest["status"] == "ready", newest
    response = await account.client.get(f"{EXPORTS}/{newest['id']}/download")
    assert response.status_code == 200, response.text
    assert int(response.headers["content-length"]) == len(response.content) == newest["size_bytes"]
    return ZipFile(io.BytesIO(response.content))


def rows(archive: ZipFile, name: str) -> list[dict]:
    return [json.loads(line) for line in archive.read(f"{name}.jsonl").splitlines()]


async def test_an_export_holds_the_data_and_the_files_but_no_secrets(owner):
    made = await fill(owner)
    archive = await export(owner)
    assert archive.testzip() is None
    assert rows(archive, "members")[0]["email"] == owner.email
    [agent] = rows(archive, "agents")
    [version] = rows(archive, "agent_versions")
    assert version["agent_id"] == agent["id"]
    assert version["config"]["memory"]["namespaces"] == ["user"]
    assert rows(archive, "memory_entries")[0]["value"] == "Likes teal."
    assert "Noted" in {run["output"] for run in rows(archive, "agent_runs")}
    assert rows(archive, "workflow_runs")[0]["input"] == {"q": "parking"}
    assert rows(archive, "dataset_examples")[0]["expected_output"] == "Hi"
    [document] = rows(archive, "documents")
    [path] = [name for name in archive.namelist() if name.startswith("files/")]
    assert path.endswith(f"{document['id']}-parking_rules.md")
    assert archive.read(path) == PARKING

    everything = b"".join(archive.read(name) for name in archive.namelist())
    for secret in made["secrets"]:
        assert secret.encode() not in everything
    for name in archive.namelist():
        if name.endswith(".jsonl"):
            for row in rows(archive, name.removesuffix(".jsonl")):
                assert not [column for column in row if "encrypted" in column or "hash" in column]


async def test_an_export_follows_the_rules_for_private_data(owner, join):
    """An owner does not learn from an export what the application hides from them."""
    member = await join(owner, "developer")
    agent, _ = await create_agent(owner, memory={"namespaces": ["user"]})
    provider = ScriptedProvider(remember("user", "salary", "ninety thousand"), says("ninety"))
    await ask(member, agent, provider, "My salary is ninety thousand")
    archive = await export(owner)
    assert rows(archive, "memory_entries") == []
    [run] = rows(archive, "agent_runs")
    seen = (await owner.client.get(f"/agent-runs/{run['id']}")).json()
    assert seen["output_hidden"] is run["hidden"] is True
    assert (run["input"], run["output"]) == (None, None)
    for name in archive.namelist():
        assert b"ninety" not in archive.read(name), name


async def test_every_table_is_exported_or_left_out_on_purpose():
    left_out = {
        # Holds secrets, or states of runs that only this installation can read.
        "provider_credentials",
        "checkpoints",
        "checkpoint_blobs",
        "checkpoint_writes",
        # Computed from the original files.
        "document_chunks",
        # Details of runs, which can be private. The README in the export says so.
        "approvals",
        "embedding_invocations",
        "evaluation_scores",
        "experiment_evaluators",
        "experiment_results",
        "experiment_variants",
        "human_ratings",
        "model_invocations",
        "node_executions",
        "retrieval_logs",
        "spans",
        "tool_executions",
        "webhook_deliveries",
        # Conversations with the assistants belong to one person. Not even an owner sees others'.
        "assistant_proposals",
        "assistant_runs",
        "assistant_threads",
        "assistant_tool_calls",
        # Settings that mean nothing elsewhere.
        "assistant_settings",
        "data_exports",
        "invitations",
        "mcp_tool_permissions",
        "model_catalog",
        "organization_plans",
        "organization_quotas",
        "workspace_members",
    }
    exported = {model.__tablename__ for model in exports._TABLES} | {
        "agent_runs",
        "conversation_threads",
        "documents",
        "organization_members",
        "workflow_runs",
    }
    tenant_tables = {t.name for t in Base.metadata.tables.values() if "organization_id" in t.c}
    assert tenant_tables == exported | left_out
    assert not exported & left_out


async def test_only_the_owner_who_asked_can_download(owner, join, signup):
    second, admin = await join(owner, "owner"), await join(owner, "admin")
    archive_id = (await owner.client.post(EXPORTS)).json()["id"]
    refused = await owner.client.post(EXPORTS)
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "export_pending")
    download = f"{EXPORTS}/{archive_id}/download"
    assert (await owner.client.get(download)).status_code == 404
    await build_export(owner.org_id, UUID(archive_id))
    assert (await owner.client.get(download)).status_code == 200
    assert (await second.client.get(EXPORTS)).json() == []
    assert (await second.client.get(download)).status_code == 404
    assert (await (await signup()).client.get(download)).status_code == 404
    for path in (EXPORTS, download):
        assert (await admin.client.get(path)).status_code == 403


async def test_a_former_owner_gets_no_export(owner, join):
    second = await join(owner, "owner")
    archive_id = (await second.client.post(EXPORTS)).json()["id"]
    body = {"role": "admin"}
    path = f"/organizations/current/members/{second.user_id}"
    assert (await owner.client.patch(path, json=body)).status_code == 204
    before = stored_files()
    await build_export(owner.org_id, UUID(archive_id))
    assert stored_files() == before


async def _overdue(table: str, column: str, row_id) -> None:
    connection = await owner_connection()
    await connection.execute(
        f"UPDATE {table} SET {column} = now() - interval '1 minute' WHERE id = $1",  # noqa: S608
        row_id,
    )
    await connection.close()


async def test_an_export_disappears_after_a_day(owner):
    before = stored_files()
    await export(owner)
    [listed] = (await owner.client.get(EXPORTS)).json()
    expires = datetime.fromisoformat(listed["expires_at"])
    assert timedelta(hours=23) < expires - datetime.now(UTC) <= timedelta(hours=24)
    assert len(stored_files() - before) == 1
    await remove_scheduled({})
    assert len(stored_files() - before) == 1
    await _overdue("data_exports", "expires_at", UUID(listed["id"]))
    assert (await owner.client.get(EXPORTS)).json() == []
    download = f"{EXPORTS}/{listed['id']}/download"
    assert (await owner.client.get(download)).status_code == 404
    await remove_scheduled({})
    assert stored_files() == before


async def test_missing_and_oversized_files_are_named(owner, monkeypatch):
    base = await create_base(owner)
    await add(owner, base, "a.md", PARKING)
    await add(owner, base, "b.md", SECRET)
    monkeypatch.setattr(exports, "MAX_FILES_BYTES", len(PARKING))
    archive = await export(owner)
    assert "b.md: over the size limit" in archive.read("README.txt").decode()
    assert len([name for name in archive.namelist() if name.startswith("files/")]) == 1


async def test_a_failed_export_is_shown_as_failed(owner, monkeypatch):
    async def broken(*_args):
        raise RuntimeError("disk full")

    monkeypatch.setattr(exports, "_write", broken)
    archive_id = (await owner.client.post(EXPORTS)).json()["id"]
    await build_export(owner.org_id, UUID(archive_id))
    assert [e["status"] for e in (await owner.client.get(EXPORTS)).json()] == ["failed"]
    assert (await owner.client.post(EXPORTS)).status_code == 202


async def _name(account) -> str:
    memberships = (await account.client.get("/auth/me")).json()["memberships"]
    return next(
        m["organization_name"] for m in memberships if m["organization_id"] == str(account.org_id)
    )


async def _delete(account, **changes):
    body = {"name": await _name(account), "password": PASSWORD} | changes
    return await account.client.post(DELETION, json=body)


async def rows_of(org_id: UUID) -> dict[str, int]:
    connection = await owner_connection()
    counts = {}
    for table in Base.metadata.tables.values():
        column = "id" if table.name == "organizations" else "organization_id"
        if column in table.c:
            query = f"SELECT count(*) FROM {table.name} WHERE {column} = $1"  # noqa: S608
            counts[table.name] = await connection.fetchval(query, org_id)
    await connection.close()
    return {name: count for name, count in counts.items() if count}


async def test_deleting_an_organization_removes_every_row_and_file(owner, signup):
    other = await signup()
    files = stored_files()
    await add(other, await create_base(other), "kept.md", PARKING)
    kept_files, kept = stored_files() - files, await rows_of(other.org_id)
    await fill(owner)
    await export(owner)
    filled = await rows_of(owner.org_id)
    assert len(filled) > 35, sorted(filled)
    assert filled["spans"] > 0

    response = await _delete(owner)
    assert response.status_code == 200, response.text
    due = datetime.fromisoformat(response.json()["deletion_at"])
    assert timedelta(days=6, hours=23) < due - datetime.now(UTC) <= timedelta(days=7)
    # Asking again does not move the date.
    assert (await _delete(owner)).json() == response.json()
    await remove_scheduled({})
    assert await rows_of(owner.org_id) == filled | {"audit_logs": filled["audit_logs"] + 1}

    await _overdue("organizations", "deletion_at", owner.org_id)
    await remove_scheduled({})
    assert await rows_of(owner.org_id) == {}
    assert stored_files() - files == kept_files
    assert await rows_of(other.org_id) == kept
    # The account belongs to the person and stays.
    me = await owner.client.get("/auth/me")
    assert (me.status_code, me.json()["memberships"]) == (200, [])


async def test_deletion_needs_an_owner_the_name_and_the_password(owner, join):
    admin = await join(owner, "admin")
    assert (await _delete(admin)).status_code == 403
    for changes, status in (({"name": "Other"}, 422), ({"password": "wrong-password"}, 401)):
        assert (await _delete(owner, **changes)).status_code == status
    me = (await owner.client.get("/auth/me")).json()
    assert me["memberships"][0]["deletion_at"] is None


async def test_another_owner_can_stop_a_deletion(owner, join):
    second = await join(owner, "owner")
    retention = "/observability/retention"
    await owner.client.put(retention, json={"days": 30})
    assert (await _delete(owner)).status_code == 200
    stopped = await second.client.delete(DELETION)
    assert (stopped.status_code, stopped.json()["deletion_at"]) == (200, None)
    actions = [e["action"] for e in (await owner.client.get(AUDIT)).json()["items"]]
    assert actions[:2] == ["organization.deletion_cancelled", "organization.deletion_scheduled"]
    await remove_scheduled({})
    assert "organizations" in await rows_of(owner.org_id)
    assert (await owner.client.get(retention)).json() == {"days": 30}


AUDIT = "/organizations/current/audit-logs"


async def test_owners_are_told_by_email(owner, join, monkeypatch):
    second = await join(owner, "owner")
    await join(owner, "admin")
    sent = []

    async def record(to, subject, _body):
        sent.append((to, subject))

    monkeypatch.setattr("agentforge.api.routes.organization_data.enqueue_email", record)
    await _delete(owner)
    assert sent == []
    await owner.client.delete(DELETION)
    monkeypatch.setattr(get_settings(), "smtp_host", "mail.test")
    await _delete(owner)
    assert {to for to, _ in sent} == {owner.email, second.email}
    assert sent[0][1].endswith("will be deleted")


async def test_one_failure_does_not_stop_other_deletions(owner, signup, monkeypatch):
    other = await signup()
    for account in (owner, other):
        await _delete(account)
        await _overdue("organizations", "deletion_at", account.org_id)
    real = lifecycle._delete_organization

    async def fails_for_one(org_id):
        if org_id == owner.org_id:
            raise RuntimeError("storage is down")
        await real(org_id)

    monkeypatch.setattr(lifecycle, "_delete_organization", fails_for_one)
    await remove_scheduled({})
    assert "organizations" in await rows_of(owner.org_id)
    assert await rows_of(other.org_id) == {}


async def test_the_application_role_cannot_delete_an_organization_early(owner):
    async with session_scope() as session:
        deleted = await session.scalar(
            text("SELECT delete_organization(:id)"), {"id": owner.org_id}
        )
        await session.commit()
    assert deleted is False
    async with session_scope(org_id=owner.org_id) as session:
        with pytest.raises(DBAPIError):
            await session.execute(
                text("DELETE FROM organizations WHERE id = :id"), {"id": owner.org_id}
            )
