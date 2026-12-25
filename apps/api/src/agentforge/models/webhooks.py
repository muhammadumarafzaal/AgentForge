from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentforge.models.agents import _tenant_fk
from agentforge.models.base import Base, IdMixin, TenantMixin, TimestampMixin, str_enum


class WebhookEvent(StrEnum):
    RUN_SUCCEEDED = "run.succeeded"
    RUN_FAILED = "run.failed"
    APPROVAL_REQUESTED = "approval.requested"


# Sent only when a person asks for it, so nobody subscribes to it.
TEST_EVENT = "webhook.test"


class DeliveryStatus(StrEnum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class WebhookEndpoint(TenantMixin, TimestampMixin, Base):
    __tablename__ = "webhook_endpoints"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        _tenant_fk("deployment_id", "deployments"),
    )

    url: Mapped[str] = mapped_column(String(500))
    events: Mapped[list[str]] = mapped_column(JSONB)
    # NULL sends the events of every run in the organization.
    deployment_id: Mapped[UUID | None] = mapped_column(index=True)
    encrypted_secret: Mapped[bytes] = mapped_column(info={"encrypted": True})
    # Signs next to the current secret until it expires, so receivers can switch without a gap.
    encrypted_previous_secret: Mapped[bytes | None] = mapped_column(info={"encrypted": True})
    previous_secret_expires_at: Mapped[datetime | None]
    enabled: Mapped[bool] = mapped_column(server_default=text("true"), default=True)
    # Failed attempts since the last success. Too many of them disable the endpoint.
    consecutive_failures: Mapped[int] = mapped_column(server_default="0", default=0)
    # Set when failures, and not a person, disabled the endpoint.
    auto_disabled_at: Mapped[datetime | None]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class WebhookDelivery(TenantMixin, IdMixin, Base):
    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        _tenant_fk("endpoint_id", "webhook_endpoints"),
        Index("ix_webhook_deliveries_endpoint_created", "endpoint_id", "created_at"),
        Index(
            "ix_webhook_deliveries_due",
            "next_attempt_at",
            postgresql_where=text("status = 'pending'"),
        ),
    )

    endpoint_id: Mapped[UUID]
    # A redelivery repeats the event id, so a receiver can recognise it.
    event_id: Mapped[UUID]
    event_type: Mapped[str] = mapped_column(String(60))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[DeliveryStatus] = mapped_column(
        str_enum(DeliveryStatus, "status"),
        default=DeliveryStatus.PENDING,
        server_default="pending",
    )
    attempts: Mapped[int] = mapped_column(server_default="0", default=0)
    next_attempt_at: Mapped[datetime]
    last_attempt_at: Mapped[datetime | None]
    response_status: Mapped[int | None]
    response_excerpt: Mapped[str | None] = mapped_column(String(1000))
    error_message: Mapped[str | None] = mapped_column(String(500))
