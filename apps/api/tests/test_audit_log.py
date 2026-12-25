import csv
import io
from datetime import UTC, datetime, timedelta

from agentforge.api.routes import organizations
from tests.conftest import create_project

LOGS = "/organizations/current/audit-logs"


async def actions(account, **params) -> list[str]:
    response = await account.client.get(LOGS, params=params)
    assert response.status_code == 200, response.text
    assert response.json()["total"] == len(response.json()["items"])
    return [entry["action"] for entry in response.json()["items"]]


async def test_entries_can_be_filtered(owner, join):
    developer = await join(owner, "developer")
    await create_project(owner, "Alpha")
    await create_project(developer, "Beta")
    assert await actions(owner, action="project") == ["project.created"] * 2
    assert await actions(owner, action="invitation.created") == ["invitation.created"]
    # A prefix ends at the dot, and wildcards have no meaning.
    assert await actions(owner, action="proj") == []
    assert await actions(owner, action="%") == []
    mine = await actions(owner, actor_id=str(developer.user_id))
    assert "project.created" in mine
    assert "organization.created" not in mine
    soon = (datetime.now(UTC) + timedelta(minutes=1)).isoformat()
    assert await actions(owner, since=soon) == []
    assert len(await actions(owner, until=soon)) >= 4
    assert (await owner.client.get(LOGS, params={"since": "yesterday"})).status_code == 422


async def test_export_holds_the_filtered_entries_and_no_formulas(owner, monkeypatch):
    await create_project(owner, "Alpha")
    invited = {"email": "x@example.com", "role": "viewer"}
    await owner.client.post("/organizations/current/invitations", json=invited)
    await owner.client.patch("/auth/me", json={"name": '=HYPERLINK("http://evil.example")'})
    response = await owner.client.get(f"{LOGS}/export", params={"action": "project"})
    assert response.headers["content-type"] == "text/csv; charset=utf-8"
    assert 'filename="audit-log.csv"' in response.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert [row["action"] for row in rows] == ["project.created"]
    assert rows[0]["actor"].startswith("'=HYPERLINK")
    assert "Alpha" in rows[0]["details"]
    assert (await actions(owner))[0] == "audit_log.exported"
    monkeypatch.setattr(organizations, "MAX_EXPORT", 1)
    too_large = await owner.client.get(f"{LOGS}/export")
    assert too_large.json()["error"]["code"] == "export_too_large"


async def test_export_needs_the_audit_permission_and_stays_in_the_organization(owner, join, signup):
    await create_project(owner, "Secret project")
    developer = await join(owner, "developer")
    assert (await developer.client.get(f"{LOGS}/export")).status_code == 403
    stranger = await signup("Mallory")
    assert "Secret project" not in (await stranger.client.get(f"{LOGS}/export")).text
