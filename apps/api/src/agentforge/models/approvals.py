from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentforge.models.agents import _tenant_fk
from agentforge.models.base import Base, IdMixin, TenantMixin, str_enum


class ApprovalKind(StrEnum):
    WORKFLOW_NODE = "workflow_node"
    TOOL_CALL = "tool_call"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class Approval(TenantMixin, IdMixin, Base):
    """A request for a person to allow one exact action. Only a pending one can change."""

    __tablename__ = "approvals"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        _tenant_fk("project_id", "projects"),
        _tenant_fk("agent_run_id", "agent_runs"),
        _tenant_fk("workflow_run_id", "workflow_runs"),
        _tenant_fk("node_execution_id", "node_executions"),
        CheckConstraint("num_nonnulls(agent_run_id, workflow_run_id) = 1", name="one_run"),
        Index("ix_approvals_org_status_created", "organization_id", "status", "created_at"),
    )

    project_id: Mapped[UUID] = mapped_column(index=True)
    kind: Mapped[ApprovalKind] = mapped_column(str_enum(ApprovalKind, "kind"))
    agent_run_id: Mapped[UUID | None] = mapped_column(index=True)
    workflow_run_id: Mapped[UUID | None] = mapped_column(index=True)
    node_execution_id: Mapped[UUID | None] = mapped_column(index=True)
    title: Mapped[str] = mapped_column(String(300))
    # What the reviewer sees: redacted, but never shortened.
    action: Mapped[dict] = mapped_column(JSONB)
    # Fingerprint of the exact action. Execution stops when it no longer matches.
    digest: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[ApprovalStatus] = mapped_column(
        str_enum(ApprovalStatus, "status"), default=ApprovalStatus.PENDING, server_default="pending"
    )
    # The person whose run needs the approval.
    requested_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    decided_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime | None]
    comment: Mapped[str] = mapped_column(String(1000), server_default="", default="")
    expires_at: Mapped[datetime]
