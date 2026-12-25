"""The built-in assistants: conversations, their turns and what they propose.

Everything here belongs to one person. The row-level security policies compare `user_id` with the
signed-in person, so nobody else can read it, not even an administrator. Whatever people and models
wrote is encrypted as well.
"""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from sqlalchemy import ForeignKey, Index, LargeBinary, Numeric, String, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentforge.models.agents import CallStatus, RunStatus, _tenant_fk
from agentforge.models.base import Base, IdMixin, TenantMixin, TimestampMixin, str_enum


class AssistantKey(StrEnum):
    SUPERVISOR = "supervisor"
    AGENT_BUILDER = "agent_builder"
    WORKFLOW_PLANNER = "workflow_planner"
    EVALUATION_ANALYST = "evaluation_analyst"
    OBSERVABILITY_ANALYST = "observability_analyst"
    KNOWLEDGE_ASSISTANT = "knowledge_assistant"


class ProposalKind(StrEnum):
    CREATE_AGENT = "create_agent"
    SAVE_AGENT_VERSION = "save_agent_version"
    CREATE_WORKFLOW = "create_workflow"
    SAVE_WORKFLOW_VERSION = "save_workflow_version"


class ProposalStatus(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    DISMISSED = "dismissed"
    EXPIRED = "expired"


class AssistantSettings(TenantMixin, TimestampMixin, Base):
    """The model that an organization chose for its assistants. Without a row they are off."""

    __tablename__ = "assistant_settings"
    __table_args__ = (
        UniqueConstraint("organization_id"),
        _tenant_fk("provider_id", "model_providers"),
    )

    provider_id: Mapped[UUID]
    model: Mapped[str] = mapped_column(String(200))
    updated_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class AssistantThread(TenantMixin, TimestampMixin, Base):
    """A conversation of one person with the assistants."""

    __tablename__ = "assistant_threads"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        Index("ix_assistant_threads_owner", "user_id", "organization_id", "updated_at"),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    title: Mapped[bytes] = mapped_column(LargeBinary, info={"encrypted": True})


class AssistantRun(TenantMixin, IdMixin, Base):
    """One question and its answer."""

    __tablename__ = "assistant_runs"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        _tenant_fk("thread_id", "assistant_threads"),
        Index("ix_assistant_runs_thread_created", "thread_id", "created_at"),
        # A conversation has one turn at a time, so no turn can miss the one before it.
        Index(
            "uq_assistant_runs_active_thread",
            "thread_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
    )

    thread_id: Mapped[UUID]
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    status: Mapped[RunStatus] = mapped_column(str_enum(RunStatus, "status"))
    # Every assistant that took part, in order, as {"assistant", "version"}. The last one answers.
    path: Mapped[list[dict]] = mapped_column(JSONB)
    question: Mapped[bytes] = mapped_column(LargeBinary, info={"encrypted": True})
    answer: Mapped[bytes | None] = mapped_column(LargeBinary, info={"encrypted": True})
    error_code: Mapped[str | None] = mapped_column(String(60))
    error_message: Mapped[str | None] = mapped_column(String(1000))
    # True once the turn read a document that not everyone in its project may read.
    used_restricted: Mapped[bool] = mapped_column(server_default=text("false"), default=False)
    iterations: Mapped[int] = mapped_column(server_default="0", default=0)
    input_tokens: Mapped[int] = mapped_column(server_default="0", default=0)
    output_tokens: Mapped[int] = mapped_column(server_default="0", default=0)
    # NULL when any call used a model without a known price.
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(14, 8))
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class AssistantToolCall(TenantMixin, IdMixin, Base):
    """Append-only."""

    __tablename__ = "assistant_tool_calls"
    __table_args__ = (_tenant_fk("run_id", "assistant_runs"),)

    run_id: Mapped[UUID] = mapped_column(index=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    assistant: Mapped[AssistantKey] = mapped_column(str_enum(AssistantKey, "assistant"))
    iteration: Mapped[int]
    call_id: Mapped[str] = mapped_column(String(200))
    tool_name: Mapped[str] = mapped_column(String(200))
    status: Mapped[CallStatus] = mapped_column(str_enum(CallStatus, "status"))
    # The arguments, the output and the citations, as JSON.
    content: Mapped[bytes] = mapped_column(LargeBinary, info={"encrypted": True})
    latency_ms: Mapped[int]
    started_at: Mapped[datetime]


class AssistantProposal(TenantMixin, IdMixin, Base):
    """A change that an assistant drafted. It happens only when its owner confirms it."""

    __tablename__ = "assistant_proposals"
    __table_args__ = (_tenant_fk("run_id", "assistant_runs"),)

    run_id: Mapped[UUID] = mapped_column(index=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[ProposalKind] = mapped_column(str_enum(ProposalKind, "kind"))
    # Exactly what will be carried out, as JSON.
    payload: Mapped[bytes] = mapped_column(LargeBinary, info={"encrypted": True})
    # Fingerprint of the kind and the payload. The person confirms this fingerprint.
    digest: Mapped[str] = mapped_column(String(64))
    status: Mapped[ProposalStatus] = mapped_column(
        str_enum(ProposalStatus, "status"),
        default=ProposalStatus.PENDING,
        server_default="pending",
    )
    expires_at: Mapped[datetime]
    decided_at: Mapped[datetime | None]
    # The agent or workflow that was created or changed.
    resource_id: Mapped[UUID | None]
