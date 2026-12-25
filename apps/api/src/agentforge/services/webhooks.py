"""Outgoing webhooks, signed as described on https://www.standardwebhooks.com.

A delivery is stored in the transaction that records the event, so an event cannot be lost. The
database also holds the time of the next attempt: a periodic job picks up whatever is due.
"""

import base64
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx2
import structlog
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.core.config import get_settings
from agentforge.core.db import session_scope
from agentforge.core.logging import redact
from agentforge.core.outbound import outbound_client, parse_hosts
from agentforge.core.security import decrypt_secret, encrypt_secret
from agentforge.execution.queue import get_queue
from agentforge.models import (
    TEST_EVENT,
    AgentRun,
    AgentVersion,
    Approval,
    DeliveryStatus,
    Deployment,
    DeploymentRevision,
    NodeExecution,
    WebhookDelivery,
    WebhookEndpoint,
    WebhookEvent,
    WorkflowRun,
    WorkflowVersion,
)
from agentforge.services.audit import record_audit

log = structlog.get_logger()

SECRET_OVERLAP = timedelta(hours=24)
# The wait after each failed attempt. After the last attempt the delivery has failed.
RETRY_DELAYS = tuple(timedelta(minutes=m) for m in (1, 5, 30, 120, 360))
DISABLE_AFTER_FAILURES = 20
_TIMEOUT_SECONDS = 15
# Longer than an attempt can take. Only then may another worker try the same delivery.
_LEASE = timedelta(minutes=2)
_MAX_EXCERPT = 1000
_SWEEP_LIMIT = 500


def new_secret() -> str:
    return "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode()


def sign(secret: str, event_id: UUID, timestamp: int, body: bytes) -> str:
    key = base64.b64decode(secret.removeprefix("whsec_"))
    signed = f"{event_id}.{timestamp}.".encode() + body
    return "v1," + base64.b64encode(hmac.digest(key, signed, hashlib.sha256)).decode()


def rotate(endpoint: WebhookEndpoint) -> str:
    """Give an endpoint a new secret. The old one keeps signing for a day."""
    secret = new_secret()
    endpoint.encrypted_previous_secret = endpoint.encrypted_secret
    endpoint.previous_secret_expires_at = datetime.now(UTC) + SECRET_OVERLAP
    endpoint.encrypted_secret = encrypt_secret(secret)
    return secret


def add_delivery(
    session: AsyncSession,
    endpoint: WebhookEndpoint,
    event_type: str,
    payload: dict[str, Any],
    event_id: UUID,
) -> UUID:
    delivery = WebhookDelivery(
        id=uuid4(),
        organization_id=endpoint.organization_id,
        endpoint_id=endpoint.id,
        event_id=event_id,
        event_type=event_type,
        payload=payload,
        next_attempt_at=datetime.now(UTC),
    )
    session.add(delivery)
    return delivery.id


async def _publish(
    session: AsyncSession,
    org_id: UUID,
    deployment_id: UUID | None,
    event_type: WebhookEvent,
    data: dict[str, Any],
    event_id: UUID,
) -> list[UUID]:
    endpoints = await session.scalars(
        select(WebhookEndpoint).where(
            WebhookEndpoint.organization_id == org_id,
            WebhookEndpoint.enabled,
            WebhookEndpoint.events.contains([event_type]),
            or_(
                WebhookEndpoint.deployment_id.is_(None),
                WebhookEndpoint.deployment_id == deployment_id,
            ),
        )
    )
    payload = {"type": event_type, "timestamp": datetime.now(UTC).isoformat(), "data": data}
    return [
        add_delivery(session, endpoint, event_type, payload, event_id) for endpoint in endpoints
    ]


_RUN_EVENTS = {"succeeded": WebhookEvent.RUN_SUCCEEDED, "failed": WebhookEvent.RUN_FAILED}


async def _deployment(session: AsyncSession, run: AgentRun | WorkflowRun) -> dict[str, Any]:
    row = (
        await session.execute(
            select(Deployment.slug, DeploymentRevision.number)
            .join(DeploymentRevision, DeploymentRevision.deployment_id == Deployment.id)
            .where(DeploymentRevision.id == run.deployment_revision_id)
        )
    ).one_or_none()
    return {"deployment": row.slug if row else None, "revision": row.number if row else None}


async def _subject(session: AsyncSession, run: AgentRun | WorkflowRun) -> dict[str, Any]:
    if isinstance(run, AgentRun):
        version = select(AgentVersion.number).where(AgentVersion.id == run.agent_version_id)
        return {
            "run_type": "agent",
            "agent_id": str(run.agent_id),
            "agent_version": await session.scalar(version),
        }
    version = select(WorkflowVersion.number).where(WorkflowVersion.id == run.workflow_version_id)
    return {
        "run_type": "workflow",
        "workflow_id": str(run.workflow_id),
        "workflow_version": await session.scalar(version),
    }


async def add_run_event(session: AsyncSession, run: AgentRun | WorkflowRun) -> list[UUID]:
    """Store the deliveries for a run that just ended. Send them with send_soon() after the commit.

    An agent run inside a workflow is a step of it, so only the workflow run is announced.

    The payload says what happened, without the input or the output: whoever may read those asks
    the API for them.
    """
    event_type = _RUN_EVENTS.get(run.status)
    if event_type is None:
        return []
    # An experiment would announce hundreds of runs that nobody waits for.
    if isinstance(run, AgentRun) and (run.node_execution_id or run.experiment_id):
        return []
    data = {
        "run_id": str(run.id),
        "status": run.status,
        **await _subject(session, run),
        **await _deployment(session, run),
        "is_mock": run.is_mock,
        "error_code": run.error_code,
        "input_tokens": run.input_tokens,
        "output_tokens": run.output_tokens,
        "cost_usd": None if run.cost_usd is None else f"{run.cost_usd:f}",
        "created_at": run.created_at.isoformat(),
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }
    return await _publish(
        session, run.organization_id, run.deployment_id, event_type, data, uuid4()
    )


async def add_approval_event(session: AsyncSession, approval: Approval) -> None:
    """Store the deliveries for a new approval. Send them with send_event() after the commit.

    The payload does not say what is to be approved: only people who may decide can read that.
    """
    workflow_run_id = approval.workflow_run_id
    if approval.agent_run_id:
        workflow_run_id = await session.scalar(
            select(NodeExecution.run_id)
            .join(AgentRun, AgentRun.node_execution_id == NodeExecution.id)
            .where(AgentRun.id == approval.agent_run_id)
        )
    # A deployment is called for the whole run, not for a step of it.
    run: AgentRun | WorkflowRun
    if workflow_run_id:
        run = await session.get_one(WorkflowRun, workflow_run_id)
    else:
        run = await session.get_one(AgentRun, approval.agent_run_id)
        # Nobody can approve a step of an experiment. The run is stopped at once.
        if run.experiment_id:
            return
    data = {
        "approval_id": str(approval.id),
        "kind": approval.kind,
        "run_type": "agent" if approval.agent_run_id else "workflow",
        "run_id": str(approval.agent_run_id or approval.workflow_run_id),
        # Also set for an agent run inside a workflow. Its caller knows only the workflow run.
        "workflow_run_id": str(workflow_run_id) if workflow_run_id else None,
        **await _deployment(session, run),
        "expires_at": approval.expires_at.isoformat(),
    }
    await _publish(
        session,
        approval.organization_id,
        run.deployment_id,
        WebhookEvent.APPROVAL_REQUESTED,
        data,
        approval.id,
    )


async def send_soon(org_id: UUID, delivery_ids: list[UUID]) -> None:
    """Queue deliveries now. If this fails, the periodic job sends them a little later."""
    try:
        for delivery_id in delivery_ids:
            await get_queue().enqueue_job("deliver_webhook", str(org_id), str(delivery_id))
    except Exception:
        log.exception("webhook_enqueue_failed", count=len(delivery_ids))


async def send_event(org_id: UUID, event_id: UUID) -> None:
    """Queue the deliveries of a committed event."""
    async with session_scope(org_id=org_id) as session:
        pending = await session.scalars(
            select(WebhookDelivery.id).where(
                WebhookDelivery.event_id == event_id,
                WebhookDelivery.status == DeliveryStatus.PENDING,
            )
        )
        delivery_ids = list(pending)
    await send_soon(org_id, delivery_ids)


async def enqueue_due() -> None:
    async with session_scope() as session:
        due = await session.execute(
            text("SELECT organization_id, id FROM due_webhook_deliveries(:max_count)"),
            {"max_count": _SWEEP_LIMIT},
        )
        rows = due.all()
    for org_id, delivery_id in rows:
        await send_soon(org_id, [delivery_id])


@dataclass(frozen=True)
class _Attempt:
    url: str
    headers: dict[str, str]
    body: bytes


@dataclass(frozen=True)
class _Outcome:
    status: int | None = None
    excerpt: str | None = None
    error: str | None = None


async def _claim(org_id: UUID, delivery_id: UUID) -> _Attempt | None:
    """Take a delivery that is due. Only one worker can succeed until the lease ends."""
    now = datetime.now(UTC)
    async with session_scope(org_id=org_id) as session:
        delivery = await session.scalar(
            update(WebhookDelivery)
            .where(
                WebhookDelivery.id == delivery_id,
                WebhookDelivery.status == DeliveryStatus.PENDING,
                WebhookDelivery.next_attempt_at <= func.now(),
            )
            .values(
                attempts=WebhookDelivery.attempts + 1,
                last_attempt_at=now,
                next_attempt_at=now + _LEASE,
            )
            .returning(WebhookDelivery)
        )
        if delivery is None:
            return None
        endpoint = await session.get_one(WebhookEndpoint, delivery.endpoint_id)
        if not endpoint.enabled:
            delivery.status = DeliveryStatus.FAILED
            delivery.attempts -= 1
            delivery.error_message = "The endpoint was disabled before this was sent."
            await session.commit()
            return None
        await session.commit()
    body = json.dumps(delivery.payload, separators=(",", ":")).encode()
    timestamp = int(now.timestamp())
    keys = [endpoint.encrypted_secret]
    expires = endpoint.previous_secret_expires_at
    if endpoint.encrypted_previous_secret and expires and expires > now:
        keys.append(endpoint.encrypted_previous_secret)
    headers = {
        "content-type": "application/json",
        "user-agent": "AgentForge-Webhooks/1",
        "webhook-id": str(delivery.event_id),
        "webhook-timestamp": str(timestamp),
        "webhook-signature": " ".join(
            sign(decrypt_secret(key), delivery.event_id, timestamp, body) for key in keys
        ),
    }
    return _Attempt(endpoint.url, headers, body)


async def _send(attempt: _Attempt) -> _Outcome:
    client = outbound_client(
        allowed_hosts=parse_hosts(get_settings().webhook_allowed_hosts),
        read_timeout=_TIMEOUT_SECONDS,
        total_timeout=_TIMEOUT_SECONDS,
    )
    try:
        async with (
            client,
            client.stream(
                "POST", attempt.url, headers=attempt.headers, content=attempt.body
            ) as response,
        ):
            received = b""
            async for part in response.aiter_bytes():
                received += part
                if len(received) >= _MAX_EXCERPT:
                    break
    except httpx2.HTTPError as exc:
        return _Outcome(error=str(exc)[:500] or "The connection failed.")
    # NUL cannot be stored as text.
    text_received = received[:_MAX_EXCERPT].decode(errors="replace").replace("\0", "")
    excerpt = redact(text_received)[:_MAX_EXCERPT]
    if response.is_success:
        return _Outcome(response.status_code, excerpt)
    reason = "Redirects are not followed." if response.has_redirect_location else None
    error = reason or f"The server answered with status {response.status_code}."
    return _Outcome(response.status_code, excerpt, error)


async def _record(org_id: UUID, delivery_id: UUID, outcome: _Outcome) -> None:
    now = datetime.now(UTC)
    async with session_scope(org_id=org_id) as session:
        found = (
            await session.execute(
                select(WebhookDelivery, WebhookEndpoint)
                .join(WebhookEndpoint, WebhookEndpoint.id == WebhookDelivery.endpoint_id)
                .where(WebhookDelivery.id == delivery_id)
                .with_for_update()
            )
        ).one_or_none()
        if found is None:
            # The endpoint was deleted during the attempt.
            return
        delivery, endpoint = found
        delivery.response_status = outcome.status
        delivery.response_excerpt = outcome.excerpt
        delivery.error_message = outcome.error
        if outcome.error is None:
            delivery.status = DeliveryStatus.SUCCEEDED
            endpoint.consecutive_failures = 0
        else:
            endpoint.consecutive_failures += 1
            if delivery.event_type == TEST_EVENT or delivery.attempts > len(RETRY_DELAYS):
                delivery.status = DeliveryStatus.FAILED
            else:
                delivery.next_attempt_at = now + RETRY_DELAYS[delivery.attempts - 1]
            if endpoint.enabled and endpoint.consecutive_failures >= DISABLE_AFTER_FAILURES:
                endpoint.enabled = False
                endpoint.auto_disabled_at = now
                record_audit(
                    session,
                    org_id=org_id,
                    actor_id=None,
                    action="webhook.disabled_after_failures",
                    resource_type="webhook",
                    resource_id=endpoint.id,
                    failures=endpoint.consecutive_failures,
                )
        await session.commit()


async def deliver(org_id: UUID, delivery_id: UUID) -> None:
    attempt = await _claim(org_id, delivery_id)
    if attempt is None:
        return
    outcome = await _send(attempt)
    await _record(org_id, delivery_id, outcome)
    log.info(
        "webhook_attempted",
        delivery_id=str(delivery_id),
        status=outcome.status,
        delivered=outcome.error is None,
    )
