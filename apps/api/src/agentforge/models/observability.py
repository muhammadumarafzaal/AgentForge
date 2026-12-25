from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentforge.models.agents import _tenant_fk
from agentforge.models.base import Base, IdMixin, TenantMixin, str_enum


class SpanKind(StrEnum):
    WORKFLOW = "workflow"
    AGENT = "agent"
    STEP = "step"
    MODEL = "model"
    TOOL = "tool"
    MCP = "mcp"
    RETRIEVAL = "retrieval"
    EMBEDDING = "embedding"
    MEMORY = "memory"
    APPROVAL = "approval"
    # Stands for spans that could not be stored. Its attributes hold their number.
    LOST = "lost"


class Span(TenantMixin, IdMixin, Base):
    """An operation of a run that no other table records.

    Runs, steps, model calls, tool calls, searches and approvals have tables of their own, which a
    trace is put together from. This one adds requests to MCP servers, reads of memory, and calls
    that were cut off before their own record was written. It never holds input or output.
    """

    __tablename__ = "spans"
    __table_args__ = (
        _tenant_fk("run_id", "agent_runs"),
        _tenant_fk("node_execution_id", "node_executions"),
        CheckConstraint("num_nonnulls(run_id, node_execution_id) = 1", name="one_caller"),
    )

    run_id: Mapped[UUID | None] = mapped_column(index=True)
    node_execution_id: Mapped[UUID | None] = mapped_column(index=True)
    # The record of the operation that this one is part of. NULL means the caller itself. Without a
    # foreign key, because that record is written when the outer operation ends.
    parent_id: Mapped[UUID | None]
    kind: Mapped[SpanKind] = mapped_column(str_enum(SpanKind, "kind"))
    name: Mapped[str] = mapped_column(String(200))
    # NULL when it succeeded.
    error_code: Mapped[str | None] = mapped_column(String(60))
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    started_at: Mapped[datetime]
    latency_ms: Mapped[int]
