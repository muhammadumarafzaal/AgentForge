from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Computed,
    ForeignKey,
    Index,
    LargeBinary,
    Numeric,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentforge.models.agents import RunStatus, _tenant_fk
from agentforge.models.base import Base, IdMixin, TenantMixin, TimestampMixin, str_enum


class NodeStatus(StrEnum):
    RUNNING = "running"
    WAITING = "waiting"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    # The attempt was cut off, so nobody knows whether its effects took place.
    INTERRUPTED = "interrupted"


class Workflow(TenantMixin, TimestampMixin, Base):
    __tablename__ = "workflows"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        _tenant_fk("project_id", "projects"),
        Index(
            "uq_workflows_active_name",
            "project_id",
            "name",
            unique=True,
            postgresql_where=text("archived_at IS NULL"),
        ),
    )

    project_id: Mapped[UUID] = mapped_column(index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(2000), server_default="", default="")
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    archived_at: Mapped[datetime | None]


class WorkflowVersion(TenantMixin, IdMixin, Base):
    """Append-only: the application role has no UPDATE or DELETE privilege on this table."""

    __tablename__ = "workflow_versions"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("workflow_id", "number"),
        _tenant_fk("workflow_id", "workflows"),
    )

    workflow_id: Mapped[UUID]
    number: Mapped[int]
    definition: Mapped[dict] = mapped_column(JSONB)
    note: Mapped[str] = mapped_column(String(500), server_default="", default="")
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class WorkflowRun(TenantMixin, IdMixin, Base):
    __tablename__ = "workflow_runs"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "created_by", "idempotency_key"),
        UniqueConstraint("api_key_id", "idempotency_key"),
        _tenant_fk("project_id", "projects"),
        _tenant_fk("workflow_id", "workflows"),
        _tenant_fk("workflow_version_id", "workflow_versions"),
        _tenant_fk("deployment_id", "deployments"),
        _tenant_fk("deployment_revision_id", "deployment_revisions"),
        _tenant_fk("api_key_id", "api_keys"),
        Index("ix_workflow_runs_org_created", "organization_id", "created_at"),
        Index("ix_workflow_runs_workflow_created", "workflow_id", "created_at"),
        Index("ix_workflow_runs_deployment_created", "deployment_id", "created_at"),
        Index("ix_workflow_runs_finished", "finished_at", "id"),
    )

    project_id: Mapped[UUID] = mapped_column(index=True)
    workflow_id: Mapped[UUID]
    workflow_version_id: Mapped[UUID] = mapped_column(index=True)
    trace_id: Mapped[str] = mapped_column(String(32), unique=True)
    status: Mapped[RunStatus] = mapped_column(str_enum(RunStatus, "status"))
    # True when any model call used the mock provider.
    is_mock: Mapped[bool] = mapped_column(server_default=text("false"), default=False)
    input: Mapped[dict[str, Any]] = mapped_column(JSONB)
    output: Mapped[Any | None] = mapped_column(JSONB(none_as_null=True))
    error_code: Mapped[str | None] = mapped_column(String(60))
    error_message: Mapped[str | None] = mapped_column(String(1000))
    input_tokens: Mapped[int] = mapped_column(server_default="0", default=0)
    output_tokens: Mapped[int] = mapped_column(server_default="0", default=0)
    # NULL when any call used a model without a known price.
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(14, 8))
    idempotency_key: Mapped[str | None] = mapped_column(String(100))
    # Set when an API key called a deployment. Such a run acts for no person.
    deployment_id: Mapped[UUID | None]
    deployment_revision_id: Mapped[UUID | None]
    api_key_id: Mapped[UUID | None]
    # Time spent executing. Waiting for an approval is not part of it.
    active_ms: Mapped[int] = mapped_column(server_default="0", default=0)
    # Renewed while a worker executes the run. Once it has passed, another worker may take over.
    lease_expires_at: Mapped[datetime | None]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class NodeExecution(TenantMixin, IdMixin, Base):
    """One attempt to execute one node. A loop visits the same node several times."""

    __tablename__ = "node_executions"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("run_id", "node_id", "visit", "attempt"),
        _tenant_fk("run_id", "workflow_runs"),
        Index("ix_node_executions_org_created", "organization_id", "created_at"),
    )

    run_id: Mapped[UUID]
    node_id: Mapped[str] = mapped_column(String(40))
    node_type: Mapped[str] = mapped_column(String(32))
    node_name: Mapped[str] = mapped_column(String(120))
    visit: Mapped[int]
    attempt: Mapped[int]
    status: Mapped[NodeStatus] = mapped_column(str_enum(NodeStatus, "status"))
    # Redacted and shortened for display. The run itself uses the checkpoint.
    input: Mapped[Any | None] = mapped_column(JSONB(none_as_null=True))
    output: Mapped[Any | None] = mapped_column(JSONB(none_as_null=True))
    error_code: Mapped[str | None] = mapped_column(String(60))
    error_message: Mapped[str | None] = mapped_column(String(1000))
    # The exact encrypted result, for a crash before the next checkpoint. Cleared with the run.
    sealed_result: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    latency_ms: Mapped[int | None]
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]


class _CheckpointMixin:
    """Tenant ownership for the tables of LangGraph's PostgresSaver.

    The saver knows nothing about organizations. Its inserts leave `organization_id` out, so the
    default takes it from the transaction's tenant, and row-level security applies as everywhere
    else. The thread id is the run id, and the foreign key makes a checkpoint for another
    organization's run impossible.
    """

    organization_id: Mapped[UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        server_default=text("app_current_org()"),
    )
    thread_id: Mapped[str] = mapped_column(Text)
    checkpoint_ns: Mapped[str] = mapped_column(Text, server_default="")
    run_id: Mapped[UUID] = mapped_column(Computed("thread_id::uuid", persisted=True), index=True)


class Checkpoint(_CheckpointMixin, TenantMixin, Base):
    __tablename__ = "checkpoints"
    __table_args__ = (
        PrimaryKeyConstraint("thread_id", "checkpoint_ns", "checkpoint_id"),
        _tenant_fk("run_id", "workflow_runs"),
    )

    checkpoint_id: Mapped[str] = mapped_column(Text)
    parent_checkpoint_id: Mapped[str | None] = mapped_column(Text)
    type: Mapped[str | None] = mapped_column(Text)
    checkpoint: Mapped[dict] = mapped_column(JSONB)
    # `metadata` is reserved by SQLAlchemy.
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, server_default="{}")


class CheckpointBlob(_CheckpointMixin, TenantMixin, Base):
    __tablename__ = "checkpoint_blobs"
    __table_args__ = (
        PrimaryKeyConstraint("thread_id", "checkpoint_ns", "channel", "version"),
        _tenant_fk("run_id", "workflow_runs"),
    )

    channel: Mapped[str] = mapped_column(Text)
    version: Mapped[str] = mapped_column(Text)
    type: Mapped[str] = mapped_column(Text)
    blob: Mapped[bytes | None] = mapped_column(LargeBinary)


class CheckpointWrite(_CheckpointMixin, TenantMixin, Base):
    __tablename__ = "checkpoint_writes"
    __table_args__ = (
        PrimaryKeyConstraint("thread_id", "checkpoint_ns", "checkpoint_id", "task_id", "idx"),
        _tenant_fk("run_id", "workflow_runs"),
    )

    checkpoint_id: Mapped[str] = mapped_column(Text)
    task_id: Mapped[str] = mapped_column(Text)
    idx: Mapped[int] = mapped_column(autoincrement=False)
    task_path: Mapped[str] = mapped_column(Text, server_default="")
    channel: Mapped[str] = mapped_column(Text)
    type: Mapped[str | None] = mapped_column(Text)
    blob: Mapped[bytes] = mapped_column(LargeBinary)
