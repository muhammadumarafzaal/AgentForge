import asyncio
import base64
import hashlib
import hmac
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError

from agentforge.core import outbound
from agentforge.core.config import get_settings
from agentforge.core.db import session_scope
from agentforge.execution.queue import get_queue
from agentforge.execution.runner import RunExecutor
from agentforge.gateway.types import ErrorKind, ProviderError
from agentforge.models import WebhookDelivery, WebhookEndpoint
from agentforge.services import approvals, webhooks
from tests.conftest import create_agent
from tests.deployment_support import (
    call,
    call_and_execute,
    caller,
    create_key,
    deploy,
    deploy_workflow,
)
from tests.mcp_support import run_jobs
from tests.support import ScriptedProvider, calls, execute, says
from tests.workflow_support import (
    advance,
    approval,
    begin,
    chain,
    guard,
    node,
    pending,
    save,
    start,
    tool,
)


@dataclass
class Receiver:
    """A real HTTP server that records what arrives and answers as told."""

    url: str = ""
    reply: bytes = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"
    requests: list[tuple[dict[str, str], bytes]] = field(default_factory=list)

    def answer(self, status: str, body: str = "", *headers: str) -> None:
        head = [f"HTTP/1.1 {status}", f"Content-Length: {len(body)}", "Connection: close"]
        self.reply = "\r\n".join([*head, *headers, "", body]).encode()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode()
        lines = head.split("\r\n")[1:-2]
        headers = {k.lower(): v for k, v in (line.split(": ", 1) for line in lines)}
        body = await reader.readexactly(int(headers["content-length"]))
        self.requests.append((headers, body))
        writer.write(self.reply)
        await writer.drain()
        writer.close()


@pytest.fixture
async def receiver(monkeypatch):
    receiver = Receiver()
    server = await asyncio.start_server(receiver.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(get_settings(), "webhook_allowed_hosts", f"127.0.0.1:{port}")
    receiver.url = f"http://127.0.0.1:{port}/hook"
    yield receiver
    server.close()


@pytest.fixture(autouse=True)
async def _empty_queue():
    """Jobs that other tests left behind would be run here."""
    await get_queue().flushdb()


async def subscribe(account, url: str, **fields) -> dict:
    response = await account.client.post("/webhooks", json={"url": url} | fields)
    assert response.status_code == 201, response.text
    return response.json()


async def deliveries(account, webhook: dict) -> list[dict]:
    return (await account.client.get(f"/webhooks/{webhook['id']}/deliveries")).json()["items"]


async def make_due(account) -> None:
    async with session_scope(org_id=account.org_id) as session:
        await session.execute(update(WebhookDelivery).values(next_attempt_at=datetime.now(UTC)))
        await session.commit()


def verify(secret: str, headers: dict[str, str], body: bytes) -> bool:
    """What a receiver does, written from the Standard Webhooks specification."""
    key = base64.b64decode(secret.removeprefix("whsec_"))
    signed = b".".join(
        [headers["webhook-id"].encode(), headers["webhook-timestamp"].encode(), body]
    )
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    return f"v1,{expected}" in headers["webhook-signature"].split(" ")


def test_the_signature_matches_the_published_example():
    signature = webhooks.sign(
        "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw",
        "msg_p5jXN8AQM9LWM0D4loKWxJek",
        1614265330,
        b'{"test": 2432232314}',
    )
    assert signature == "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="


async def test_a_finished_run_is_announced_with_a_valid_signature(app, owner, receiver):
    agent, _ = await create_agent(owner)
    await deploy(owner, agent)
    webhook = await subscribe(owner, receiver.url)
    client = caller(app, (await create_key(owner))["key"])
    run = (await call_and_execute(client, owner, ScriptedProvider(says("Private answer")))).json()
    failing = ScriptedProvider(ProviderError(ErrorKind.AUTH, "no"))
    await call_and_execute(client, owner, failing)
    await run_jobs()

    assert len(receiver.requests) == 2
    by_type = {json.loads(body)["type"]: (headers, body) for headers, body in receiver.requests}
    headers, body = by_type["run.succeeded"]
    assert verify(webhook["secret"], headers, body)
    assert not verify(webhook["secret"], headers, body + b" ")
    assert abs(int(headers["webhook-timestamp"]) - datetime.now(UTC).timestamp()) < 60
    data = json.loads(body)["data"]
    assert (data["run_id"], data["deployment"], data["revision"]) == (run["id"], "helper", 1)
    assert (data["run_type"], data["agent_id"]) == ("agent", agent["id"])
    # Neither input nor output leaves the platform this way.
    assert b"Private answer" not in body
    assert b"Hello" not in body
    failed = json.loads(by_type["run.failed"][1])["data"]
    assert failed["error_code"] == "provider_auth"
    log = await deliveries(owner, webhook)
    assert {(d["status"], d["attempts"], d["response_status"]) for d in log} == {
        ("succeeded", 1, 200)
    }
    assert log[0]["response_excerpt"] == "ok"


@pytest.fixture
def no_expiry(monkeypatch):
    """run_jobs() would wait for the expiry of an approval, which is days away."""

    async def skip(*_args) -> None:
        return None

    monkeypatch.setattr(approvals, "enqueue_expiry", skip)


def sent(receiver: Receiver) -> list[dict]:
    return [json.loads(body) for _, body in receiver.requests]


async def test_a_finished_workflow_run_is_announced_once(app, owner, receiver):
    """The agent inside it is a step of the run, so it sends no events of its own."""
    agent, _ = await create_agent(owner)
    step = node("agent", agent_version_id=agent["latest_version_id"], input="Secret question")
    flow = chain(start("q"), step, tool("tool", "{{ input.q }}"), output="{{ nodes.agent.text }}")
    workflow = await save(owner, flow)
    deployment = await deploy_workflow(owner, workflow)
    await subscribe(owner, receiver.url, deployment_id=deployment["id"])
    client = caller(app, (await create_key(owner))["key"])
    runs = {}
    for expression, status in (("1 + 1", "succeeded"), ("1 / 0", "failed")):
        run_id = (await call(client, {"q": expression})).json()["id"]
        run = await advance(owner, {"id": run_id}, ScriptedProvider(says("Private answer")))
        assert run["status"] == status, run
        runs[f"run.{status}"] = run
    # A run that a person starts belongs to no deployment.
    by_hand = await begin(owner, workflow, {"q": "1 + 1"})
    await advance(owner, by_hand, ScriptedProvider(says("Hi")))
    await run_jobs()

    events = {event["type"]: event["data"] for event in sent(receiver)}
    assert events.keys() == runs.keys()
    assert len(receiver.requests) == 2
    for event_type, data in events.items():
        run = runs[event_type]
        assert data["run_type"] == "workflow"
        assert (data["run_id"], data["workflow_id"]) == (run["id"], workflow["id"])
        assert (data["workflow_version"], data["deployment"], data["revision"]) == (1, "helper", 1)
        assert (data["output_tokens"], data["error_code"]) == (
            run["output_tokens"],
            run["error_code"],
        )
        assert "error_message" not in data
    assert "Private answer" not in str(events)
    assert "Secret question" not in str(events)


async def test_an_approval_is_announced_without_what_it_is_about(app, owner, receiver, no_expiry):
    flow = chain(start("q"), approval(title="Pay {{ input.q }}?", message="Private"))
    deployment = await deploy_workflow(owner, await save(owner, flow))
    webhook = await subscribe(
        owner, receiver.url, events=["approval.requested"], deployment_id=deployment["id"]
    )
    not_interested = await subscribe(owner, receiver.url, events=["run.failed"])
    client = caller(app, (await create_key(owner))["key"])
    run_id = (await call(client, {"q": "Mallory"})).json()["id"]
    await advance(owner, {"id": run_id})
    # A worker that looks at the waiting run again does not announce it again.
    await advance(owner, {"id": run_id})
    await run_jobs()

    [(headers, body)] = receiver.requests
    assert verify(webhook["secret"], headers, body)
    [request] = await pending(owner)
    event = json.loads(body)
    assert event["type"] == "approval.requested"
    expires_at = event["data"].pop("expires_at")
    assert datetime.fromisoformat(expires_at) == datetime.fromisoformat(request["expires_at"])
    # Nothing else is in there: no title, no message and no arguments.
    assert event["data"] == {
        "approval_id": request["id"],
        "kind": "workflow_node",
        "run_type": "workflow",
        "run_id": run_id,
        "workflow_run_id": run_id,
        "deployment": "helper",
        "revision": 1,
    }
    assert await deliveries(owner, not_interested) == []


async def test_a_tool_call_that_needs_an_approval_is_announced(
    app, owner, receiver, no_expiry, monkeypatch
):
    guard(monkeypatch)
    agent, _ = await create_agent(owner, tools=["calculator"])
    await deploy(owner, agent, "agent")
    step = node("agent", agent_version_id=agent["latest_version_id"], input="Go")
    await deploy_workflow(owner, await save(owner, chain(start(), step)), "flow")
    await subscribe(owner, receiver.url)
    client = caller(app, (await create_key(owner))["key"])
    asks = calls("calculator", {"expression": "1234"})

    alone = (await call(client, "Go", "agent")).json()["id"]
    await RunExecutor(owner.org_id, UUID(alone), ScriptedProvider(asks)).execute()
    in_workflow = (await call(client, {}, "flow")).json()["id"]
    await advance(owner, {"id": in_workflow}, ScriptedProvider(asks))
    await run_jobs()

    # The runs themselves have not ended, so there is nothing else to tell.
    events = sent(receiver)
    assert {event["type"] for event in events} == {"approval.requested"}
    by_deployment = {event["data"]["deployment"]: event["data"] for event in events}
    assert len(events) == 2
    assert {data["run_type"] for data in by_deployment.values()} == {"agent"}
    assert {data["kind"] for data in by_deployment.values()} == {"tool_call"}
    data = by_deployment["agent"]
    assert (data["run_id"], data["workflow_run_id"]) == (alone, None)
    data = by_deployment["flow"]
    # The caller knows the workflow run, and people decide about the agent run inside it.
    assert data["workflow_run_id"] == in_workflow
    [request] = await pending(owner, workflow_run_id=in_workflow)
    assert (data["run_id"], data["approval_id"]) == (request["agent_run_id"], request["id"])
    assert "1234" not in str(events)
    assert "calculator" not in str(events)


async def test_an_approval_event_survives_a_queue_that_is_down(
    owner, receiver, no_expiry, monkeypatch
):
    webhook = await subscribe(owner, receiver.url)
    run = await begin(owner, await save(owner, chain(start(), approval())))

    async def down(*_args, **_kwargs):
        raise ConnectionError

    with monkeypatch.context() as broken:
        broken.setattr(get_queue(), "enqueue_job", down)
        assert (await advance(owner, run))["status"] == "waiting_approval"
    [delivery] = await deliveries(owner, webhook)
    assert (delivery["status"], delivery["event_type"]) == ("pending", "approval.requested")
    await webhooks.enqueue_due()
    await run_jobs()
    assert [event["type"] for event in sent(receiver)] == ["approval.requested"]


async def test_only_matching_endpoints_receive_an_event(owner, receiver):
    agent, _ = await create_agent(owner)
    deployment = await deploy(owner, agent)
    failures = await subscribe(owner, receiver.url, events=["run.failed"])
    scoped = await subscribe(owner, receiver.url, deployment_id=deployment["id"])
    disabled = await subscribe(owner, receiver.url)
    await owner.client.patch(f"/webhooks/{disabled['id']}", json={"enabled": False})
    everything = await subscribe(owner, receiver.url)
    # A run from the test console belongs to no deployment.
    await execute(owner, agent, ScriptedProvider(says("Hi")))
    assert [len(await deliveries(owner, w)) for w in (failures, scoped, disabled, everything)] == [
        0,
        0,
        0,
        1,
    ]


async def test_failures_are_retried_with_growing_delays_and_then_given_up(owner, receiver):
    agent, _ = await create_agent(owner)
    webhook = await subscribe(owner, receiver.url)
    receiver.answer("500 Oops", "try later, token sk-abcdefghijkl")
    await execute(owner, agent, ScriptedProvider(says("Hi")))
    delays = []
    for _attempt in range(len(webhooks.RETRY_DELAYS)):
        await run_jobs()
        delivery = (await deliveries(owner, webhook))[0]
        assert delivery["status"] == "pending"
        waited = datetime.fromisoformat(delivery["next_attempt_at"]) - datetime.fromisoformat(
            delivery["last_attempt_at"]
        )
        delays.append(round(waited.total_seconds() / 60))
        # Nothing is sent before it is due.
        await webhooks.enqueue_due()
        await run_jobs()
        assert len(receiver.requests) == len(delays)
        await make_due(owner)
        await webhooks.enqueue_due()
    await run_jobs()
    delivery = (await deliveries(owner, webhook))[0]
    assert delays == [1, 5, 30, 120, 360]
    assert (delivery["status"], delivery["attempts"], delivery["response_status"]) == (
        "failed",
        6,
        500,
    )
    assert delivery["error_message"] == "The server answered with status 500."
    assert "sk-abc" not in delivery["response_excerpt"]
    # Every attempt carries the same id, so the receiver can recognise a repeat.
    assert len({headers["webhook-id"] for headers, _ in receiver.requests}) == 1

    receiver.answer("204 No Content")
    url = f"/webhooks/{webhook['id']}/deliveries/{delivery['id']}/redeliver"
    assert (await owner.client.post(url)).status_code == 202
    await run_jobs()
    again = (await deliveries(owner, webhook))[0]
    assert (again["status"], again["event_id"]) == ("succeeded", delivery["event_id"])


async def test_a_delivery_is_sent_once_even_if_it_is_queued_twice(owner, receiver):
    agent, _ = await create_agent(owner)
    await subscribe(owner, receiver.url)
    await execute(owner, agent, ScriptedProvider(says("Hi")))
    for _ in range(3):
        await webhooks.enqueue_due()
    await run_jobs()
    assert len(receiver.requests) == 1


async def test_an_event_survives_a_queue_that_is_down(owner, receiver, monkeypatch):
    agent, _ = await create_agent(owner)
    await subscribe(owner, receiver.url)

    class Broken:
        async def enqueue_job(self, *_args):
            raise ConnectionError

    monkeypatch.setattr(webhooks, "get_queue", Broken)
    run = await execute(owner, agent, ScriptedProvider(says("Hi")))
    assert run["status"] == "succeeded"
    monkeypatch.setattr(webhooks, "get_queue", get_queue)
    await webhooks.enqueue_due()
    await run_jobs()
    assert len(receiver.requests) == 1


async def test_redirects_are_not_followed(owner, receiver):
    webhook = await subscribe(owner, receiver.url)
    receiver.answer("307 Temporary Redirect", "", f"Location: {receiver.url}")
    await owner.client.post(f"/webhooks/{webhook['id']}/test")
    await run_jobs()
    delivery = (await deliveries(owner, webhook))[0]
    assert (delivery["status"], delivery["response_status"]) == ("failed", 307)
    assert delivery["error_message"] == "Redirects are not followed."
    assert len(receiver.requests) == 1


async def test_internal_addresses_are_refused_when_saving_and_when_sending(owner, monkeypatch):
    for url in (
        "http://example.com/hook",
        "https://127.0.0.1/hook",
        "https://169.254.169.254/latest",
        "https://user:pass@example.com/",
        "file:///etc/passwd",
    ):
        response = await owner.client.post("/webhooks", json={"url": url})
        assert response.json()["error"]["code"] == "invalid_url", url
    webhook = await subscribe(owner, "https://hooks.example.com/x")
    changed = await owner.client.patch(
        f"/webhooks/{webhook['id']}", json={"url": "https://10.0.0.1/"}
    )
    assert changed.status_code == 422

    # The name was harmless when it was saved, and points inside now.
    async def resolve(_host, _port):
        return ["10.0.0.5"]

    monkeypatch.setattr(outbound, "resolve", resolve)
    await owner.client.post(f"/webhooks/{webhook['id']}/test")
    await run_jobs()
    delivery = (await deliveries(owner, webhook))[0]
    assert (delivery["status"], delivery["response_status"]) == ("failed", None)
    assert "private or reserved address" in delivery["error_message"]


async def test_an_endpoint_that_keeps_failing_is_disabled(owner, receiver, monkeypatch):
    monkeypatch.setattr(webhooks, "DISABLE_AFTER_FAILURES", 3)
    webhook = await subscribe(owner, receiver.url)
    url = f"/webhooks/{webhook['id']}"
    receiver.answer("500 Oops")
    for _ in range(2):
        await owner.client.post(f"{url}/test")
    await run_jobs()
    receiver.answer("200 OK")
    await owner.client.post(f"{url}/test")
    await run_jobs()
    # A success starts the count again.
    assert (await owner.client.get("/webhooks")).json()[0]["consecutive_failures"] == 0
    receiver.answer("500 Oops")
    for _ in range(4):
        await owner.client.post(f"{url}/test")
    await run_jobs()
    state = (await owner.client.get("/webhooks")).json()[0]
    assert state["enabled"] is False
    assert state["auto_disabled_at"]
    assert (await owner.client.post(f"{url}/test")).json()["error"]["code"] == "webhook_disabled"
    logs = (await owner.client.get("/organizations/current/audit-logs?action=webhook")).json()
    assert logs["items"][0]["action"] == "webhook.disabled_after_failures"
    enabled = (await owner.client.patch(url, json={"enabled": True})).json()
    assert (enabled["enabled"], enabled["auto_disabled_at"]) == (True, None)
    assert enabled["consecutive_failures"] == 0


async def test_a_rotated_secret_overlaps_with_the_old_one_for_a_day(owner, receiver):
    webhook = await subscribe(owner, receiver.url)
    url = f"/webhooks/{webhook['id']}"
    new = (await owner.client.post(f"{url}/rotate-secret")).json()["secret"]
    assert new != webhook["secret"]
    await owner.client.post(f"{url}/test")
    await run_jobs()
    assert verify(new, *receiver.requests[0])
    assert verify(webhook["secret"], *receiver.requests[0])
    async with session_scope(org_id=owner.org_id) as session:
        row = await session.scalar(select(WebhookEndpoint))
        assert new.encode() not in row.encrypted_secret
        row.previous_secret_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()
    await owner.client.post(f"{url}/test")
    await run_jobs()
    assert verify(new, *receiver.requests[1])
    assert not verify(webhook["secret"], *receiver.requests[1])
    assert "whsec_" not in (await owner.client.get("/webhooks")).text


async def test_webhooks_are_isolated_and_need_an_administrator(owner, join, signup, receiver):
    webhook = await subscribe(owner, receiver.url)
    url = f"/webhooks/{webhook['id']}"
    await owner.client.post(f"{url}/test")
    await run_jobs()
    delivery = (await deliveries(owner, webhook))[0]
    redeliver = f"{url}/deliveries/{delivery['id']}/redeliver"
    stranger, developer = await signup("Mallory"), await join(owner, "developer")
    for account, status in ((stranger, 404), (developer, 403)):
        client = account.client
        for response in (
            await client.patch(url, json={"enabled": False}),
            await client.delete(url),
            await client.post(f"{url}/test"),
            await client.post(f"{url}/rotate-secret"),
            await client.get(f"{url}/deliveries"),
            await client.post(redeliver),
        ):
            assert response.status_code == status
    assert (await stranger.client.get("/webhooks")).json() == []
    assert (await developer.client.get("/webhooks")).status_code == 403
    assert (await owner.client.delete(url)).status_code == 204
    assert (await owner.client.get("/webhooks")).json() == []


async def test_the_sweep_reveals_only_ids_across_organizations(owner, receiver):
    agent, _ = await create_agent(owner)
    await subscribe(owner, receiver.url)
    await execute(owner, agent, ScriptedProvider(says("Hi")))
    async with session_scope() as session:
        rows = (await session.execute(text("SELECT * FROM due_webhook_deliveries(500)"))).all()
        assert (owner.org_id,) in {(row.organization_id,) for row in rows}
        assert set(rows[0]._mapping) == {"organization_id", "id"}
        assert all(isinstance(row.id, UUID) for row in rows)
        assert await session.scalar(select(WebhookDelivery.id)) is None
        with pytest.raises(DBAPIError, match="permission denied"):
            await session.execute(text("DELETE FROM webhook_deliveries"))
