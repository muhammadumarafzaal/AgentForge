from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from agentforge.models.agents import _tenant_fk
from agentforge.models.base import Base, TenantMixin, TimestampMixin, str_enum


class MemoryNamespace(StrEnum):
    USER = "user"
    AGENT = "agent"
    PROJECT = "project"


class ConversationThread(TenantMixin, TimestampMixin, Base):
    """A conversation between one person and one agent. Its turns are agent runs."""

    __tablename__ = "conversation_threads"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        _tenant_fk("agent_id", "agents"),
        Index("ix_conversation_threads_owner", "created_by", "agent_id", "updated_at"),
    )

    agent_id: Mapped[UUID]
    title: Mapped[str] = mapped_column(String(120), server_default="", default="")
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))


class MemoryEntry(TenantMixin, TimestampMixin, Base):
    """One fact an agent keeps between runs. A user's entries are hidden from everyone else by the
    row-level security policy, not only by queries."""

    __tablename__ = "memory_entries"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "namespace",
            "user_id",
            "agent_id",
            "key",
            name="uq_memory_entries_scope_key",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint(
            "(namespace = 'user') = (user_id IS NOT NULL)"
            " AND (namespace = 'agent') = (agent_id IS NOT NULL)",
            name="scope",
        ),
        _tenant_fk("project_id", "projects"),
        _tenant_fk("agent_id", "agents"),
        _tenant_fk("source_run_id", "agent_runs", ondelete="NO ACTION"),
        Index("ix_memory_entries_expires_at", "expires_at"),
        Index("ix_memory_entries_source_run_id", "source_run_id"),
    )

    project_id: Mapped[UUID]
    namespace: Mapped[MemoryNamespace] = mapped_column(str_enum(MemoryNamespace, "namespace"))
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    agent_id: Mapped[UUID | None]
    key: Mapped[str] = mapped_column(String(120))
    value: Mapped[str] = mapped_column(Text)
    source_run_id: Mapped[UUID | None]
    # NULL keeps the entry until someone deletes it.
    expires_at: Mapped[datetime | None]
