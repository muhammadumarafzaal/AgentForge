from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentforge.models.agents import _tenant_fk
from agentforge.models.base import Base, IdMixin, TenantMixin, TimestampMixin, str_enum


class DeploymentStatus(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"


class ApiKeyScope(StrEnum):
    INVOKE = "invoke"
    READ_RUNS = "runs:read"


class Deployment(TenantMixin, TimestampMixin, Base):
    __tablename__ = "deployments"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "slug"),
        _tenant_fk("project_id", "projects"),
        _tenant_fk("agent_id", "agents"),
    )

    project_id: Mapped[UUID] = mapped_column(index=True)
    agent_id: Mapped[UUID] = mapped_column(index=True)
    name: Mapped[str] = mapped_column(String(120))
    # Part of the public address, so it never changes.
    slug: Mapped[str] = mapped_column(String(63))
    status: Mapped[DeploymentStatus] = mapped_column(
        str_enum(DeploymentStatus, "status"),
        default=DeploymentStatus.ACTIVE,
        server_default="active",
    )
    requests_per_minute: Mapped[int] = mapped_column(server_default="60", default=60)
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class DeploymentRevision(TenantMixin, IdMixin, Base):
    """Append-only. The revision with the highest number is the live one."""

    __tablename__ = "deployment_revisions"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("deployment_id", "number"),
        _tenant_fk("deployment_id", "deployments"),
        _tenant_fk("agent_version_id", "agent_versions"),
    )

    deployment_id: Mapped[UUID]
    number: Mapped[int]
    agent_version_id: Mapped[UUID]
    # The number of the earlier revision that a rollback returned to.
    rollback_of: Mapped[int | None]
    note: Mapped[str] = mapped_column(String(500), server_default="", default="")
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class ApiKey(TenantMixin, IdMixin, Base):
    __tablename__ = "api_keys"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        _tenant_fk("deployment_id", "deployments"),
    )

    name: Mapped[str] = mapped_column(String(120))
    # The first characters, so that people can recognise a key.
    prefix: Mapped[str] = mapped_column(String(20))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    scopes: Mapped[list[str]] = mapped_column(JSONB)
    # NULL allows every deployment of the organization.
    deployment_id: Mapped[UUID | None] = mapped_column(index=True)
    requests_per_minute: Mapped[int] = mapped_column(server_default="60", default=60)
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    expires_at: Mapped[datetime | None]
    last_used_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]
