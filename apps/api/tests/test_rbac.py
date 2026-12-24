import pytest

from tests.conftest import create_project, default_workspace


@pytest.mark.parametrize(
    ("role", "allowed"),
    [("viewer", False), ("evaluator", False), ("developer", True), ("admin", True)],
)
async def test_project_writes_follow_the_role(owner, join, role, allowed):
    member = await join(owner, role)
    project = await create_project(owner)
    response = await member.client.patch(f"/projects/{project['id']}", json={"name": "Renamed"})
    assert response.status_code == (200 if allowed else 403)
    assert (await member.client.get(f"/projects/{project['id']}")).status_code == 200


async def test_admin_cannot_escalate_or_touch_an_owner(owner, join):
    admin, viewer = await join(owner, "admin"), await join(owner, "viewer")
    members = "/organizations/current/members"
    client = admin.client
    grant = await client.patch(f"{members}/{viewer.user_id}", json={"role": "owner"})
    assert grant.status_code == 403
    assert (await client.delete(f"{members}/{owner.user_id}")).status_code == 403
    invite = await client.post(
        "/organizations/current/invitations", json={"email": "x@example.com", "role": "owner"}
    )
    assert invite.status_code == 403


async def test_last_owner_cannot_leave_or_be_demoted(owner):
    url = f"/organizations/current/members/{owner.user_id}"
    assert (await owner.client.delete(url)).json()["error"]["code"] == "last_owner"
    demoted = await owner.client.patch(url, json={"role": "viewer"})
    assert demoted.json()["error"]["code"] == "last_owner"


async def test_removed_member_loses_access(owner, join):
    member = await join(owner, "developer")
    url = f"/organizations/current/members/{member.user_id}"
    assert (await owner.client.delete(url)).status_code == 204
    assert (await member.client.get("/projects")).status_code == 403


async def test_restricted_workspace_is_hidden_until_the_member_is_added(owner, join):
    member = await join(owner, "developer")
    project = await create_project(owner)
    workspace = await default_workspace(owner)
    url = f"/workspaces/{workspace}"
    assert (await owner.client.patch(url, json={"restricted": True})).status_code == 200

    assert (await member.client.get("/workspaces")).json() == []
    assert (await member.client.get("/projects")).json()["total"] == 0
    assert (await member.client.get(f"/projects/{project['id']}")).status_code == 404

    added = await owner.client.post(f"{url}/members", json={"user_id": str(member.user_id)})
    assert added.status_code == 204
    assert (await member.client.get(f"/projects/{project['id']}")).status_code == 200


async def test_invitation_is_bound_to_the_invited_email_and_single_use(owner, signup):
    invited, other = await signup("Invited"), await signup("Other")
    created = await owner.client.post(
        "/organizations/current/invitations", json={"email": invited.email, "role": "viewer"}
    )
    body = {"token": created.json()["accept_url"].split("#")[1]}
    accept = "/organizations/invitations/accept"
    assert (await other.client.post(accept, json=body)).status_code == 403
    assert (await invited.client.post(accept, json=body)).status_code == 200
    assert (await invited.client.post(accept, json=body)).status_code == 404


async def test_project_lifecycle(owner):
    project = await create_project(owner, "Alpha")
    duplicate = await owner.client.post(
        "/projects", json={"workspace_id": project["workspace_id"], "name": "Alpha"}
    )
    assert duplicate.json()["error"]["code"] == "name_taken"
    url = f"/projects/{project['id']}"
    assert (await owner.client.patch(url, json={"archived": True})).json()["archived_at"]
    assert (await owner.client.get("/projects")).json()["total"] == 0
    assert (await owner.client.get("/projects?archived=true")).json()["total"] == 1
    await create_project(owner, "Alpha")
    restored = await owner.client.patch(url, json={"archived": False})
    assert restored.json()["error"]["code"] == "name_taken"

    logs = (await owner.client.get("/organizations/current/audit-logs")).json()
    assert logs["items"][0]["action"] == "project.created"
