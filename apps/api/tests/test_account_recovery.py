import asyncio
import re
import smtplib
from email import message_from_string, policy

import jwt
import pytest
from arq import Retry
from cryptography.fernet import Fernet
from sqlalchemy import select

from agentforge.core import security
from agentforge.core.config import get_settings
from agentforge.core.db import session_scope
from agentforge.execution.queue import get_queue
from agentforge.models import ProviderCredential
from agentforge.services.email import deliver
from agentforge.worker import WorkerSettings, send_email, send_password_reset
from scripts.rotate_credentials import rotate
from tests.conftest import PASSWORD, create_provider, make_client

NEW_PASSWORD = "a-brand-new-password"


@pytest.fixture
async def mailbox(monkeypatch):
    """A minimal SMTP server, so messages travel over the real protocol."""
    messages = []

    async def serve(reader, writer):
        def reply(line):
            writer.write(f"{line}\r\n".encode())

        reply("220 test")
        while command := (await reader.readline()).decode().strip().upper():
            if command == "DATA":
                reply("354 go on")
                raw = (await reader.readuntil(b"\r\n.\r\n"))[:-5].decode()
                messages.append(message_from_string(raw, policy=policy.default))
            elif command == "QUIT":
                reply("221 bye")
                break
            reply("250 ok")
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    settings = get_settings()
    monkeypatch.setattr(settings, "smtp_host", "127.0.0.1")
    monkeypatch.setattr(settings, "smtp_port", server.sockets[0].getsockname()[1])
    monkeypatch.setattr(settings, "smtp_security", "none")
    monkeypatch.setattr(settings, "email_from", "AgentForge <no-reply@example.com>")
    yield messages
    server.close()


@pytest.fixture
async def queued(monkeypatch):
    jobs = []

    async def enqueue(name, *args, **_):
        jobs.append((name, args))

    monkeypatch.setattr(get_queue(), "enqueue_job", enqueue)
    return jobs


async def work(jobs):
    """Run queued jobs, including those that jobs add."""
    handlers = {"send_email": send_email, "send_password_reset": send_password_reset}
    while jobs:
        name, args = jobs.pop(0)
        await handlers[name]({"job_try": 1}, *args)


async def request_link(owner, queued, mailbox) -> str:
    response = await owner.client.post("/auth/password/forgot", json={"email": owner.email})
    assert response.status_code == 202
    await work(queued)
    message = mailbox.pop()
    assert message["To"] == owner.email
    return re.search(r"/reset#(\S+)", message.get_content())[1]


def test_email_jobs_are_registered():
    names = {getattr(f, "name", getattr(f, "__name__", "")) for f in WorkerSettings.functions}
    assert {"send_email", "send_password_reset"} <= names


async def test_recovery_is_unavailable_without_an_email_server(owner):
    assert (await owner.client.get("/auth/options")).json() == {"password_recovery": False}
    response = await owner.client.post("/auth/password/forgot", json={"email": owner.email})
    assert response.json()["error"]["code"] == "email_unavailable"


async def test_a_reset_link_works_once_and_ends_every_session(app, owner, queued, mailbox):
    token = await request_link(owner, queued, mailbox)
    body = {"token": token, "new_password": NEW_PASSWORD}
    async with make_client(app) as client:
        assert (await client.post("/auth/password/reset", json=body)).status_code == 204
        assert (await owner.client.get("/auth/me")).status_code == 401
        again = await client.post("/auth/password/reset", json=body)
        assert again.json()["error"]["code"] == "invalid_reset_link"
        old = {"email": owner.email, "password": PASSWORD}
        assert (await client.post("/auth/login", json=old)).status_code == 401
        new = {"email": owner.email, "password": NEW_PASSWORD}
        assert (await client.post("/auth/login", json=new)).status_code == 200


async def test_an_unknown_address_gets_the_same_answer_and_no_message(app, queued, mailbox):
    async with make_client(app) as client:
        response = await client.post("/auth/password/forgot", json={"email": "no@example.com"})
    assert (response.status_code, response.text) == (202, "null")
    assert len(queued) == 1
    await work(queued)
    assert mailbox == []


async def test_reset_and_access_tokens_are_not_interchangeable(app, owner, queued, mailbox):
    reset = await request_link(owner, queued, mailbox)
    access = owner.client.cookies["af_access"]
    async with make_client(app) as client:
        me = await client.get("/auth/me", headers={"Authorization": f"Bearer {reset}"})
        assert me.status_code == 401
        claims = jwt.decode(reset, options={"verify_signature": False})
        forged = jwt.encode(claims, "x" * 40, algorithm="HS256")
        for token in (access, forged, "nonsense"):
            body = {"token": token, "new_password": NEW_PASSWORD}
            assert (await client.post("/auth/password/reset", json=body)).status_code == 401


async def test_expired_links_are_rejected(monkeypatch):
    from datetime import timedelta
    from uuid import uuid4

    monkeypatch.setattr(security, "RESET_TTL", timedelta(seconds=-1))
    assert security.read_reset_token(security.create_reset_token(uuid4(), "hash")) is None


async def test_invitations_are_emailed_and_the_queue_never_holds_the_link(owner, queued, mailbox):
    response = await owner.client.post(
        "/organizations/current/invitations", json={"email": "new@example.com", "role": "viewer"}
    )
    created = response.json()
    assert created["emailed"] is True
    token = created["accept_url"].split("#")[1]
    assert token not in repr(queued)
    await work(queued)
    assert created["accept_url"] in mailbox[0].get_content()


async def test_a_name_cannot_add_email_headers(mailbox):
    subject = "Join Acme\r\nBcc: victim@example.com on AgentForge"
    await asyncio.to_thread(deliver, "a@example.com", subject, "Hi")
    assert mailbox[0]["Bcc"] is None


async def test_a_failed_delivery_is_retried(monkeypatch, mailbox):
    def refuse(**_):
        raise smtplib.SMTPServerDisconnected

    monkeypatch.setattr("agentforge.worker.deliver", refuse)
    payload = security.encrypt_secret('{"to": "a@example.com", "subject": "s", "body": "b"}')
    with pytest.raises(Retry):
        await send_email({"job_try": 1}, payload)


async def test_devices_can_be_listed_and_signed_out(app, owner, signup):
    async with make_client(app) as phone:
        login = {"email": owner.email, "password": PASSWORD}
        await phone.post("/auth/login", json=login, headers={"User-Agent": "Phone"})
        sessions = (await owner.client.get("/auth/sessions")).json()
        assert [s["current"] for s in sessions] == [False, True]
        assert sessions[0]["user_agent"] == "Phone"
        url = f"/auth/sessions/{sessions[0]['id']}"
        stranger = await signup("Stranger")
        assert (await stranger.client.delete(url)).status_code == 404
        assert (await phone.get("/auth/me")).status_code == 200
        assert (await owner.client.delete(url)).status_code == 204
        assert (await phone.get("/auth/me")).status_code == 401
    assert len((await owner.client.get("/auth/sessions")).json()) == 1


async def test_stored_secrets_survive_a_key_rotation(owner, monkeypatch):
    provider = await create_provider(owner, "openai", api_key="sk-rotate-me-please")
    settings = get_settings()
    old = settings.credential_encryption_key.get_secret_value()
    new = Fernet.generate_key().decode()

    async def stored() -> bytes:
        async with session_scope(org_id=owner.org_id) as session:
            statement = select(ProviderCredential.encrypted_value).where(
                ProviderCredential.provider_id == provider["id"]
            )
            return await session.scalar(statement)

    def use(keys: str) -> None:
        secret = type(settings.credential_encryption_key)(keys)
        monkeypatch.setattr(settings, "credential_encryption_key", secret)
        security._fernet.cache_clear()

    try:
        use(f"{new},{old}")
        assert security.decrypt_secret(await stored()) == "sk-rotate-me-please"
        assert (await rotate())["provider_credentials.encrypted_value"] >= 1
        use(new)
        assert security.decrypt_secret(await stored()) == "sk-rotate-me-please"
        # Other tests in this database still use the original key.
        use(f"{old},{new}")
        await rotate()
    finally:
        monkeypatch.undo()
        security._fernet.cache_clear()
