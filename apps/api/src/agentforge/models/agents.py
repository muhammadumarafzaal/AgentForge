from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentforge.gateway.types import ProviderKind
from agentforge.models.base import Base, IdMixin, TenantMixin, TimestampMixin, str_enum


class HealthStatus(StrEnum):
    UNKNOWN = "unknown"
    HEALTHY = "healthy"
    UNHEALTHY = "unhealthy"


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_STATUSES = frozenset({RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED})


class CallStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"


def _tenant_fk(column: str, table: str, *, ondelete: str = "CASCADE") -> ForeignKeyConstraint:
    """Reference a row of the same organization; a cross-tenant reference is impossible."""
    return ForeignKeyConstraint(
        ["organization_id", column], [f"{table}.organization_id", f"{table}.id"], ondelete=ondelete
    )


class ModelProviderConfig(TenantMixin, TimestampMixin, Base):
    __tablename__ = "model_providers"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "name"),
    )

    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[ProviderKind] = mapped_column(str_enum(ProviderKind, "kind"))
    base_url: Mapped[str | None] = mapped_column(String(500))
    enabled: Mapped[bool] = mapped_column(server_default=text("true"), default=True)
    health: Mapped[HealthStatus] = mapped_column(
        str_enum(HealthStatus, "health"), default=HealthStatus.UNKNOWN, server_default="unknown"
    )
    health_message: Mapped[str | None] = mapped_column(String(500))
    health_checked_at: Mapped[datetime | None]


class ProviderCredential(TenantMixin, IdMixin, Base):
    __tablename__ = "provider_credentials"
    __table_args__ = (_tenant_fk("provider_id", "model_providers"),)

    provider_id: Mapped[UUID] = mapped_column(unique=True)
    encrypted_value: Mapped[bytes] = mapped_column(info={"encrypted": True})
    last_four: Mapped[str] = mapped_column(String(4))
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class CatalogModel(TenantMixin, TimestampMixin, Base):
    __tablename__ = "model_catalog"
    __table_args__ = (
        UniqueConstraint("provider_id", "model"),
        _tenant_fk("provider_id", "model_providers"),
    )

    provider_id: Mapped[UUID]
    model: Mapped[str] = mapped_column(String(200))
    display_name: Mapped[str] = mapped_column(String(200))
    context_window: Mapped[int | None]
    # US dollars per million tokens. NULL means unknown, which is not the same as free.
    input_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    output_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    cached_input_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))


class Agent(TenantMixin, TimestampMixin, Base):
    __tablename__ = "agents"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        _tenant_fk("project_id", "projects"),
        Index(
            "uq_agents_active_name",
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


class AgentVersion(TenantMixin, IdMixin, Base):
    """Append-only: the application role has no UPDATE or DELETE privilege on this table."""

    __tablename__ = "agent_versions"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("agent_id", "number"),
        _tenant_fk("agent_id", "agents"),
    )

    agent_id: Mapped[UUID]
    number: Mapped[int]
    config: Mapped[dict] = mapped_column(JSONB)
    note: Mapped[str] = mapped_column(String(500), server_default="", default="")
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class AgentRun(TenantMixin, IdMixin, Base):
    __tablename__ = "agent_runs"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "created_by", "idempotency_key"),
        UniqueConstraint("api_key_id", "idempotency_key"),
        _tenant_fk("project_id", "projects"),
        _tenant_fk("agent_id", "agents"),
        _tenant_fk("agent_version_id", "agent_versions"),
        _tenant_fk("node_execution_id", "node_executions"),
        _tenant_fk("thread_id", "conversation_threads", ondelete="NO ACTION"),
        _tenant_fk("experiment_id", "experiments"),
        Index("ix_agent_runs_org_created", "organization_id", "created_at"),
        # A conversation has one turn at a time, so no turn can miss the one before it.
        Index(
            "uq_agent_runs_active_thread",
            "thread_id",
            unique=True,
            postgresql_where=text("status NOT IN ('succeeded', 'failed', 'cancelled')"),
        ),
        Index("ix_agent_runs_thread_created", "thread_id", "created_at"),
        Index("ix_agent_runs_agent_created", "agent_id", "created_at"),
        _tenant_fk("deployment_id", "deployments"),
        _tenant_fk("deployment_revision_id", "deployment_revisions"),
        _tenant_fk("api_key_id", "api_keys"),
        Index("ix_agent_runs_deployment_created", "deployment_id", "created_at"),
        Index(
            "ix_agent_runs_finished",
            "finished_at",
            "id",
            postgresql_where=text("node_execution_id IS NULL"),
        ),
        Index(
            "ix_agent_runs_active",
            "organization_id",
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
    )

    project_id: Mapped[UUID] = mapped_column(index=True)
    agent_id: Mapped[UUID]
    agent_version_id: Mapped[UUID] = mapped_column(index=True)
    thread_id: Mapped[UUID | None]
    trace_id: Mapped[str] = mapped_column(String(32), unique=True)
    status: Mapped[RunStatus] = mapped_column(str_enum(RunStatus, "status"))
    # True when any model call used the mock provider.
    is_mock: Mapped[bool] = mapped_column(server_default=text("false"), default=False)
    # True once the run read a restricted document or personal memory. Only the person it acted for
    # may then see what it produced.
    is_private: Mapped[bool] = mapped_column(server_default=text("false"), default=False)
    input: Mapped[str] = mapped_column(Text)
    output: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(String(60))
    error_message: Mapped[str | None] = mapped_column(String(1000))
    iterations: Mapped[int] = mapped_column(server_default="0", default=0)
    input_tokens: Mapped[int] = mapped_column(server_default="0", default=0)
    output_tokens: Mapped[int] = mapped_column(server_default="0", default=0)
    # NULL when any call used a model without a known price.
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(14, 8))
    idempotency_key: Mapped[str | None] = mapped_column(String(100))
    # Set when an API key called a deployment. Such a run acts for no person.
    deployment_id: Mapped[UUID | None]
    deployment_revision_id: Mapped[UUID | None]
    api_key_id: Mapped[UUID | None]
    # Set when a workflow node started the run.
    node_execution_id: Mapped[UUID | None] = mapped_column(index=True)
    # Set when an experiment started the run. Such runs are left out of usage figures.
    experiment_id: Mapped[UUID | None] = mapped_column(index=True)
    # The encrypted conversation of a run that waits for an approval.
    paused_state: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class ModelInvocation(TenantMixin, IdMixin, Base):
    __tablename__ = "model_invocations"
    __table_args__ = (
        _tenant_fk("run_id", "agent_runs"),
        _tenant_fk("node_execution_id", "node_executions"),
        _tenant_fk("experiment_result_id", "experiment_results"),
        _tenant_fk("assistant_run_id", "assistant_runs"),
        CheckConstraint(
            "num_nonnulls(run_id, node_execution_id, experiment_result_id, assistant_run_id) = 1",
            name="one_caller",
        ),
        Index("ix_model_invocations_org_created", "organization_id", "created_at"),
    )

    # An agent run, a workflow node that calls a model directly, a judge of an experiment, or a
    # built-in assistant.
    run_id: Mapped[UUID | None] = mapped_column(index=True)
    node_execution_id: Mapped[UUID | None] = mapped_column(index=True)
    experiment_result_id: Mapped[UUID | None] = mapped_column(index=True)
    assistant_run_id: Mapped[UUID | None] = mapped_column(index=True)
    # Kept without a foreign key so history survives removal of a provider.
    provider_id: Mapped[UUID]
    provider_kind: Mapped[ProviderKind] = mapped_column(str_enum(ProviderKind, "provider_kind"))
    model: Mapped[str] = mapped_column(String(200))
    iteration: Mapped[int]
    attempt: Mapped[int]
    status: Mapped[CallStatus] = mapped_column(str_enum(CallStatus, "status"))
    stop_reason: Mapped[str | None] = mapped_column(String(40))
    error_code: Mapped[str | None] = mapped_column(String(60))
    error_message: Mapped[str | None] = mapped_column(String(1000))
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    cached_input_tokens: Mapped[int]
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(14, 8))
    latency_ms: Mapped[int]
    started_at: Mapped[datetime]


class ToolExecution(TenantMixin, IdMixin, Base):
    __tablename__ = "tool_executions"
    __table_args__ = (
        _tenant_fk("run_id", "agent_runs"),
        Index("ix_tool_executions_org_created", "organization_id", "created_at"),
    )

    run_id: Mapped[UUID] = mapped_column(index=True)
    iteration: Mapped[int]
    call_id: Mapped[str] = mapped_column(String(200))
    tool_name: Mapped[str] = mapped_column(String(200))
    arguments: Mapped[dict | None] = mapped_column(JSONB)
    output: Mapped[str] = mapped_column(Text)
    status: Mapped[CallStatus] = mapped_column(str_enum(CallStatus, "status"))
    latency_ms: Mapped[int]
    started_at: Mapped[datetime]
