from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

import httpx2
from fastapi import APIRouter, Depends
from sqlalchemy import func, or_, select

from agentforge.api.deps import OrgContext, PageDep, require
from agentforge.api.routes.deployments import get_deployment
from agentforge.api.schemas import Page
from agentforge.api.webhook_schemas import (
    DeliveryOut,
    DeliveryQueuedOut,
    WebhookIn,
    WebhookOut,
    WebhookPatch,
    WebhookSecretOut,
)
from agentforge.core.config import get_settings
from agentforge.core.errors import Conflict, NotFound, Unprocessable
from agentforge.core.outbound import check_url, parse_hosts
from agentforge.core.permissions import Permission
from agentforge.core.redis import enforce_rate_limit
from agentforge.core.security import encrypt_secret
from agentforge.models import TEST_EVENT, DeliveryStatus, WebhookDelivery, WebhookEndpoint
from agentforge.services.audit import record_audit
from agentforge.services.webhooks import add_delivery, new_secret, rotate, send_soon

router = APIRouter(prefix="/webhooks", tags=["webhooks"])

ManageCtx = Annotated[OrgContext, Depends(require(Permission.API_ACCESS_MANAGE))]

MAX_ENDPOINTS = 20


def _host(url: str) -> str:
    return httpx2.URL(url).host


def _checked_url(url: str) -> str:
    try:
        return check_url(url, parse_hosts(get_settings().webhook_allowed_hosts))
    except ValueError as exc:
        raise Unprocessable(str(exc), code="invalid_url") from None


async def _get_webhook(ctx: OrgContext, webhook_id: UUID) -> WebhookEndpoint:
    webhook = await ctx.session.scalar(
        select(WebhookEndpoint)
        .where(WebhookEndpoint.id == webhook_id, WebhookEndpoint.organization_id == ctx.org_id)
        .with_for_update()
    )
    if webhook is None:
        raise NotFound("Webhook not found.")
    return webhook


def _audit(ctx: OrgContext, action: str, webhook: WebhookEndpoint, **details: object) -> None:
    # Only the host: the rest of an address often contains a secret.
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action=action,
        resource_type="webhook",
        resource_id=webhook.id,
        host=_host(webhook.url),
        **details,
    )


@router.get("")
async def list_webhooks(ctx: ManageCtx, deployment_id: UUID | None = None) -> list[WebhookOut]:
    """With a deployment, lists every endpoint that receives its events."""
    query = select(WebhookEndpoint).where(WebhookEndpoint.organization_id == ctx.org_id)
    if deployment_id:
        query = query.where(
            or_(
                WebhookEndpoint.deployment_id == deployment_id,
                WebhookEndpoint.deployment_id.is_(None),
            )
        )
    rows = await ctx.session.scalars(query.order_by(WebhookEndpoint.created_at))
    return [WebhookOut.model_validate(row) for row in rows]


@router.post("", status_code=201)
async def create_webhook(body: WebhookIn, ctx: ManageCtx) -> WebhookSecretOut:
    if body.deployment_id is not None:
        await get_deployment(ctx, body.deployment_id)
    existing = await ctx.session.scalar(
        select(func.count()).where(WebhookEndpoint.organization_id == ctx.org_id)
    )
    if (existing or 0) >= MAX_ENDPOINTS:
        raise Conflict(
            f"An organization can have {MAX_ENDPOINTS} webhooks. Delete one first.",
            code="too_many_webhooks",
        )
    secret = new_secret()
    webhook = WebhookEndpoint(
        id=uuid4(),
        organization_id=ctx.org_id,
        url=_checked_url(body.url),
        events=sorted(set(body.events)),
        deployment_id=body.deployment_id,
        encrypted_secret=encrypt_secret(secret),
        created_by=ctx.user.id,
    )
    ctx.session.add(webhook)
    _audit(ctx, "webhook.created", webhook, events=webhook.events)
    await ctx.session.commit()
    await ctx.session.refresh(webhook)
    return WebhookSecretOut(**WebhookOut.model_validate(webhook).model_dump(), secret=secret)


@router.patch("/{webhook_id}")
async def update_webhook(webhook_id: UUID, body: WebhookPatch, ctx: ManageCtx) -> WebhookOut:
    webhook = await _get_webhook(ctx, webhook_id)
    if body.url is not None:
        webhook.url = _checked_url(body.url)
    if body.events is not None:
        webhook.events = sorted(set(body.events))
    if body.enabled is not None:
        webhook.enabled = body.enabled
        webhook.consecutive_failures = 0
        webhook.auto_disabled_at = None
    _audit(ctx, "webhook.updated", webhook, events=webhook.events, enabled=webhook.enabled)
    await ctx.session.commit()
    return WebhookOut.model_validate(webhook)


@router.delete("/{webhook_id}", status_code=204)
async def delete_webhook(webhook_id: UUID, ctx: ManageCtx) -> None:
    webhook = await _get_webhook(ctx, webhook_id)
    _audit(ctx, "webhook.deleted", webhook)
    await ctx.session.delete(webhook)
    await ctx.session.commit()


@router.post("/{webhook_id}/rotate-secret")
async def rotate_webhook_secret(webhook_id: UUID, ctx: ManageCtx) -> WebhookSecretOut:
    webhook = await _get_webhook(ctx, webhook_id)
    secret = rotate(webhook)
    _audit(ctx, "webhook.secret_rotated", webhook)
    await ctx.session.commit()
    return WebhookSecretOut(**WebhookOut.model_validate(webhook).model_dump(), secret=secret)


async def _send_by_hand(
    ctx: OrgContext, webhook: WebhookEndpoint, event_type: str, payload: dict, event_id: UUID
) -> DeliveryQueuedOut:
    await enforce_rate_limit("webhook-manual", str(ctx.org_id), limit=30, window_seconds=60)
    if not webhook.enabled:
        raise Conflict("Enable this webhook first.", code="webhook_disabled")
    delivery_id = add_delivery(ctx.session, webhook, event_type, payload, event_id)
    await ctx.session.commit()
    await send_soon(ctx.org_id, [delivery_id])
    return DeliveryQueuedOut(delivery_id=delivery_id)


@router.post("/{webhook_id}/test", status_code=202)
async def send_test_event(webhook_id: UUID, ctx: ManageCtx) -> DeliveryQueuedOut:
    webhook = await _get_webhook(ctx, webhook_id)
    payload = {
        "type": TEST_EVENT,
        "timestamp": datetime.now(UTC).isoformat(),
        "data": {"message": "This is a test event from AgentForge."},
    }
    return await _send_by_hand(ctx, webhook, TEST_EVENT, payload, uuid4())


@router.get("/{webhook_id}/deliveries")
async def list_deliveries(webhook_id: UUID, ctx: ManageCtx, page: PageDep) -> Page[DeliveryOut]:
    await _get_webhook(ctx, webhook_id)
    scope = WebhookDelivery.endpoint_id == webhook_id
    total = await ctx.session.scalar(select(func.count()).select_from(WebhookDelivery).where(scope))
    rows = await ctx.session.scalars(
        select(WebhookDelivery)
        .where(scope)
        .order_by(WebhookDelivery.created_at.desc(), WebhookDelivery.id)
        .limit(page.limit)
        .offset(page.offset)
    )
    items = [DeliveryOut.model_validate(row) for row in rows]
    for item in items:
        if item.status is not DeliveryStatus.PENDING:
            item.next_attempt_at = None
    return Page(items=items, total=total or 0, limit=page.limit, offset=page.offset)


@router.post("/{webhook_id}/deliveries/{delivery_id}/redeliver", status_code=202)
async def redeliver(webhook_id: UUID, delivery_id: UUID, ctx: ManageCtx) -> DeliveryQueuedOut:
    webhook = await _get_webhook(ctx, webhook_id)
    earlier = await ctx.session.scalar(
        select(WebhookDelivery).where(
            WebhookDelivery.id == delivery_id, WebhookDelivery.endpoint_id == webhook.id
        )
    )
    if earlier is None:
        raise NotFound("Delivery not found.")
    if earlier.status is DeliveryStatus.PENDING:
        raise Conflict("This delivery is still being attempted.", code="delivery_pending")
    return await _send_by_hand(ctx, webhook, earlier.event_type, earlier.payload, earlier.event_id)
