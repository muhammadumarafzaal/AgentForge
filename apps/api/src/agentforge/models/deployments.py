from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, String, UniqueConstraint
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
        _tenant_fk("workflow_id", "workflows"),
        CheckConstraint("num_nonnulls(agent_id, workflow_id) = 1", name="one_target"),
    )

    project_id: Mapped[UUID] = mapped_column(index=True)
    # What the deployment runs, for good. Only the version of it changes.
    agent_id: Mapped[UUID | None] = mapped_column(index=True)
    workflow_id: Mapped[UUID | None] = mapped_column(index=True)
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

    @property
    def target_id(self) -> UUID:
        return next(target for target in (self.agent_id, self.workflow_id) if target)


class DeploymentRevision(TenantMixin, IdMixin, Base):
    """Append-only. The revision with the highest number is the live one."""

    __tablename__ = "deployment_revisions"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("deployment_id", "number"),
        _tenant_fk("deployment_id", "deployments"),
        _tenant_fk("agent_version_id", "agent_versions"),
        _tenant_fk("workflow_version_id", "workflow_versions"),
        CheckConstraint(
            "num_nonnulls(agent_version_id, workflow_version_id) = 1", name="one_version"
        ),
    )

    deployment_id: Mapped[UUID]
    number: Mapped[int]
    # A version of the deployment's own agent or workflow.
    agent_version_id: Mapped[UUID | None]
    workflow_version_id: Mapped[UUID | None]
    # The number of the earlier revision that a rollback returned to.
    rollback_of: Mapped[int | None]
    note: Mapped[str] = mapped_column(String(500), server_default="", default="")
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    @property
    def version_id(self) -> UUID:
        return next(v for v in (self.agent_version_id, self.workflow_version_id) if v)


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
