from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from agentforge.core.db import session_scope
from agentforge.models import AuditLog, Base, Organization, Project, TenantMixin, Workspace
from tests.conftest import create_project, default_workspace, owner_connection


async def test_a_user_cannot_enter_another_organization(signup):
    alice, mallory = await signup("Alice"), await signup("Mallory")
    mallory.client.headers["X-Organization-Id"] = str(alice.org_id)
    for path in ("/projects", "/workspaces", "/organizations/current/members"):
        assert (await mallory.client.get(path)).status_code == 403


async def test_ids_from_another_organization_are_not_found(signup):
    alice, mallory = await signup("Alice"), await signup("Mallory")
    project = await create_project(alice)
    url = f"/projects/{project['id']}"
    assert (await mallory.client.get(url)).status_code == 404
    assert (await mallory.client.patch(url, json={"name": "x"})).status_code == 404
    response = await mallory.client.post(
        "/projects", json={"workspace_id": await default_workspace(alice), "name": "x"}
    )
    assert response.status_code == 404


async def test_every_tenant_table_has_row_level_security(database):
    tenant_tables = {
        mapper.class_.__tablename__
        for mapper in Base.registry.mappers
        if issubclass(mapper.class_, TenantMixin)
    } | {"organizations"}
    connection = await owner_connection()
    try:
        rows = await connection.fetch(
            "SELECT c.relname FROM pg_class c JOIN pg_policy p ON p.polrelid = c.oid "
            "WHERE c.relrowsecurity"
        )
    finally:
        await connection.close()
    assert tenant_tables - {row["relname"] for row in rows} == set()


async def test_rls_hides_rows_even_without_a_where_clause(signup):
    alice, bob = await signup("Alice"), await signup("Bob")
    await create_project(alice)
    count = select(func.count()).select_from(Project)
    async with session_scope(org_id=bob.org_id, user_id=bob.user_id) as session:
        assert await session.scalar(count) == 0
    async with session_scope() as session:
        assert await session.scalar(count) == 0
        assert await session.scalar(select(func.count()).select_from(Organization)) == 0
    async with session_scope(org_id=alice.org_id) as session:
        assert await session.scalar(count) == 1


async def test_rls_rejects_writes_into_another_organization(signup):
    alice, bob = await signup("Alice"), await signup("Bob")
    async with session_scope(org_id=bob.org_id, user_id=bob.user_id) as session:
        session.add(Workspace(id=uuid4(), organization_id=alice.org_id, name="planted"))
        with pytest.raises(DBAPIError, match="row-level security"):
            await session.commit()


async def test_tenant_context_is_reapplied_after_commit_and_does_not_leak(signup):
    alice = await signup("Alice")
    current = text("SELECT current_setting('app.org_id', true)")
    async with session_scope(org_id=alice.org_id) as session:
        for _ in range(2):
            assert await session.scalar(current) == str(alice.org_id)
            await session.commit()
    async with session_scope() as session:
        assert await session.scalar(current) in ("", None)


async def test_audit_log_is_append_only_for_the_application(owner):
    async with session_scope(org_id=owner.org_id) as session:
        assert await session.scalar(select(func.count()).select_from(AuditLog)) > 0
        with pytest.raises(DBAPIError, match="permission denied"):
            await session.execute(text("DELETE FROM audit_logs"))
