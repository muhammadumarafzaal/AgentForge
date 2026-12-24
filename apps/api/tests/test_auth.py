from datetime import timedelta

import pytest
from sqlalchemy import update

from agentforge.core.db import session_scope
from agentforge.models import AuthSession
from tests.conftest import PASSWORD, make_client


async def test_register_creates_owner_with_default_workspace(owner):
    me = (await owner.client.get("/auth/me")).json()
    assert me["memberships"][0]["role"] == "owner"
    assert "password_hash" not in me["user"]
    workspaces = (await owner.client.get("/workspaces")).json()
    assert [w["name"] for w in workspaces] == ["Default"]


async def test_duplicate_email_is_rejected_case_insensitively(owner):
    response = await owner.client.post(
        "/auth/register",
        json={"email": owner.email.upper(), "name": "Copy", "password": PASSWORD},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "email_taken"


@pytest.mark.parametrize("known", [True, False])
async def test_bad_login_does_not_reveal_whether_the_account_exists(app, owner, known):
    async with make_client(app) as client:
        email = owner.email if known else "nobody@example.com"
        response = await client.post("/auth/login", json={"email": email, "password": "wrong"})
    assert response.status_code == 401
    assert response.json()["error"]["message"] == "Incorrect email or password."


async def test_login_is_rate_limited_per_account(app, owner):
    async with make_client(app) as client:
        body = {"email": owner.email, "password": "wrong"}
        statuses = [(await client.post("/auth/login", json=body)).status_code for _ in range(11)]
        limited = await client.post("/auth/login", json=body)
    assert statuses == [401] * 10 + [429]
    assert int(limited.headers["retry-after"]) > 0


async def test_logout_invalidates_the_access_token_immediately(owner):
    token = owner.client.cookies["af_access"]
    assert (await owner.client.post("/auth/logout")).status_code == 204
    response = await owner.client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


async def test_refresh_rotates_and_reuse_of_an_old_token_ends_the_session(app, owner):
    old = owner.client.cookies["af_refresh"]
    assert (await owner.client.post("/auth/refresh")).status_code == 204
    assert owner.client.cookies["af_refresh"] != old

    async with make_client(app) as other_tab:
        other_tab.cookies.set("af_refresh", old)
        assert (await other_tab.post("/auth/refresh")).status_code == 204

    async with session_scope() as session:
        await session.execute(
            update(AuthSession)
            .where(AuthSession.user_id == owner.user_id)
            .values(rotated_at=AuthSession.rotated_at - timedelta(minutes=5))
        )
        await session.commit()
    async with make_client(app) as thief:
        thief.cookies.set("af_refresh", old)
        assert (await thief.post("/auth/refresh")).status_code == 401
    assert (await owner.client.get("/auth/me")).status_code == 401


async def test_password_change_signs_out_other_sessions(app, owner):
    async with make_client(app) as other:
        login = {"email": owner.email, "password": PASSWORD}
        assert (await other.post("/auth/login", json=login)).status_code == 200
        response = await owner.client.post(
            "/auth/password",
            json={"current_password": PASSWORD, "new_password": "another-long-password"},
        )
        assert response.status_code == 204
        assert (await other.get("/auth/me")).status_code == 401
        assert (await owner.client.get("/auth/me")).status_code == 200


async def test_cookie_requests_without_the_client_header_are_rejected(owner):
    del owner.client.headers["X-AgentForge-Client"]
    response = await owner.client.post("/auth/logout")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "csrf"


async def test_validation_errors_do_not_echo_the_submitted_password(app):
    async with make_client(app) as client:
        response = await client.post(
            "/auth/register", json={"email": "a@example.com", "name": "A", "password": "hunter2"}
        )
    assert response.status_code == 422
    assert "hunter2" not in response.text
