from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints

from agentforge.api.schemas import Input, Output
from agentforge.models import DeliveryStatus, WebhookEvent

Address = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Events = Annotated[list[WebhookEvent], Field(min_length=1)]


class WebhookIn(Input):
    url: Address
    events: Events = list(WebhookEvent)
    # Omit to send the events of every run in the organization.
    deployment_id: UUID | None = None


class WebhookPatch(Input):
    url: Address | None = None
    events: Events | None = None
    enabled: bool | None = None


class WebhookOut(Output):
    id: UUID
    url: str
    events: list[WebhookEvent]
    deployment_id: UUID | None
    enabled: bool
    consecutive_failures: int
    # Set when repeated failures disabled the endpoint.
    auto_disabled_at: datetime | None
    # Until then deliveries are also signed with the secret before the last rotation.
    previous_secret_expires_at: datetime | None
    created_at: datetime


class WebhookSecretOut(WebhookOut):
    # Shown once.
    secret: str


class DeliveryOut(Output):
    id: UUID
    event_id: UUID
    event_type: str
    payload: dict
    status: DeliveryStatus
    attempts: int
    next_attempt_at: datetime | None
    last_attempt_at: datetime | None
    response_status: int | None
    response_excerpt: str | None
    error_message: str | None
    created_at: datetime


class DeliveryQueuedOut(BaseModel):
    delivery_id: UUID
