from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import (
    ARRAY,
    CheckConstraint,
    Computed,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from agentforge.gateway.types import ProviderKind
from agentforge.knowledge.files import DocumentType
from agentforge.models.agents import CallStatus, _tenant_fk
from agentforge.models.base import Base, IdMixin, TenantMixin, TimestampMixin, str_enum


class DocumentStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class DocumentVisibility(StrEnum):
    PROJECT = "project"
    RESTRICTED = "restricted"


class KnowledgeBase(TenantMixin, TimestampMixin, Base):
    __tablename__ = "knowledge_bases"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("project_id", "name"),
        _tenant_fk("project_id", "projects"),
        CheckConstraint("chunk_overlap * 2 <= chunk_size", name="overlap"),
    )

    project_id: Mapped[UUID]
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(2000), server_default="", default="")
    # Kept without a foreign key: the documents outlive a provider and can be re-indexed on another.
    embedding_provider_id: Mapped[UUID]
    embedding_model: Mapped[str] = mapped_column(String(200))
    dimensions: Mapped[int]
    # Both in estimated tokens.
    chunk_size: Mapped[int]
    chunk_overlap: Mapped[int]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class Document(TenantMixin, TimestampMixin, Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("organization_id", "knowledge_base_id", "id"),
        UniqueConstraint("knowledge_base_id", "content_hash"),
        _tenant_fk("knowledge_base_id", "knowledge_bases"),
    )

    knowledge_base_id: Mapped[UUID]
    name: Mapped[str] = mapped_column(String(255))
    type: Mapped[DocumentType] = mapped_column(str_enum(DocumentType, "type"))
    size_bytes: Mapped[int]
    content_hash: Mapped[str] = mapped_column(String(64))
    storage_key: Mapped[str] = mapped_column(String(200))
    # Counts uploads of new content under the same name.
    version: Mapped[int] = mapped_column(server_default="1", default=1)
    attributes: Mapped[dict[str, str]] = mapped_column(JSONB, server_default="{}", default=dict)

    visibility: Mapped[DocumentVisibility] = mapped_column(
        str_enum(DocumentVisibility, "visibility"),
        default=DocumentVisibility.PROJECT,
        server_default="project",
    )
    allowed_roles: Mapped[list[str]] = mapped_column(
        ARRAY(String(32)), server_default="{}", default=list
    )
    allowed_user_ids: Mapped[list[UUID]] = mapped_column(
        ARRAY(Uuid), server_default="{}", default=list
    )

    status: Mapped[DocumentStatus] = mapped_column(
        str_enum(DocumentStatus, "status"), default=DocumentStatus.PENDING
    )
    # Raised by every upload, retry and re-index, which makes jobs for an earlier one obsolete.
    generation: Mapped[int] = mapped_column(server_default="1", default=1)
    # The worker that is processing the document. Another one cannot add passages.
    claim: Mapped[UUID | None]
    error_code: Mapped[str | None] = mapped_column(String(60))
    error_message: Mapped[str | None] = mapped_column(String(1000))
    page_count: Mapped[int | None]
    chunk_count: Mapped[int] = mapped_column(server_default="0", default=0)
    token_count: Mapped[int] = mapped_column(server_default="0", default=0)
    indexed_at: Mapped[datetime | None]
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class DocumentChunk(TenantMixin, IdMixin, Base):
    __tablename__ = "document_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "position"),
        ForeignKeyConstraint(
            ["organization_id", "knowledge_base_id", "document_id"],
            ["documents.organization_id", "documents.knowledge_base_id", "documents.id"],
            ondelete="CASCADE",
        ),
        # No vector or GIN index: every search is limited to one knowledge base and exact. Row-level
        # security would keep the planner from using a GIN index in any case, because the text
        # search operator is not leakproof.
        Index("ix_document_chunks_knowledge_base_id", "knowledge_base_id"),
    )

    knowledge_base_id: Mapped[UUID]
    document_id: Mapped[UUID]
    position: Mapped[int]
    content: Mapped[str] = mapped_column(Text)
    page: Mapped[int | None]
    section: Mapped[str | None] = mapped_column(String(500))
    token_count: Mapped[int]
    # Knowledge bases differ in dimensions, so the column has none. A search checks them.
    embedding: Mapped[list[float]] = mapped_column(VECTOR())
    search: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('english'::regconfig, coalesce(section, '') || ' ' || content)",
            persisted=True,
        ),
        deferred=True,
    )


class EmbeddingInvocation(TenantMixin, IdMixin, Base):
    """Append-only record of every call to an embedding provider."""

    __tablename__ = "embedding_invocations"
    __table_args__ = (
        _tenant_fk("run_id", "agent_runs"),
        _tenant_fk("node_execution_id", "node_executions"),
        _tenant_fk("experiment_result_id", "experiment_results"),
        CheckConstraint(
            "num_nonnulls(knowledge_base_id, experiment_result_id) = 1", name="one_purpose"
        ),
        Index("ix_embedding_invocations_org_created", "organization_id", "created_at"),
    )

    # Kept without foreign keys so usage survives removal of what caused it.
    knowledge_base_id: Mapped[UUID | None] = mapped_column(index=True)
    document_id: Mapped[UUID | None]
    # Set when an experiment compared two texts.
    experiment_result_id: Mapped[UUID | None] = mapped_column(index=True)
    provider_id: Mapped[UUID]
    # The agent run or the workflow step that searched, if any.
    run_id: Mapped[UUID | None] = mapped_column(index=True)
    node_execution_id: Mapped[UUID | None] = mapped_column(index=True)
    # The search it was made for, and when it started. NULL for calls before these were recorded.
    parent_id: Mapped[UUID | None]
    started_at: Mapped[datetime | None]
    provider_kind: Mapped[ProviderKind] = mapped_column(str_enum(ProviderKind, "provider_kind"))
    model: Mapped[str] = mapped_column(String(200))
    purpose: Mapped[Literal["document", "query"]] = mapped_column(String(20))
    text_count: Mapped[int]
    status: Mapped[CallStatus] = mapped_column(str_enum(CallStatus, "status"))
    error_code: Mapped[str | None] = mapped_column(String(60))
    error_message: Mapped[str | None] = mapped_column(String(1000))
    # NULL when the provider reported no count, or when the model has no known price.
    input_tokens: Mapped[int | None]
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(14, 8))
    latency_ms: Mapped[int]


class RetrievalLog(TenantMixin, IdMixin, Base):
    """Append-only. What was searched and found, for citations and later evaluation."""

    __tablename__ = "retrieval_logs"
    __table_args__ = (
        _tenant_fk("project_id", "projects"),
        _tenant_fk("run_id", "agent_runs"),
        _tenant_fk("node_execution_id", "node_executions"),
        Index("ix_retrieval_logs_org_created", "organization_id", "created_at"),
    )

    project_id: Mapped[UUID]
    # The agent run or the workflow step that searched, if any.
    run_id: Mapped[UUID | None] = mapped_column(index=True)
    node_execution_id: Mapped[UUID | None] = mapped_column(index=True)
    # The tool call that searched, if any. NULL for searches before this was recorded.
    parent_id: Mapped[UUID | None]
    started_at: Mapped[datetime | None]
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    knowledge_base_ids: Mapped[list[UUID]] = mapped_column(ARRAY(Uuid))
    query: Mapped[str] = mapped_column(Text)
    settings: Mapped[dict] = mapped_column(JSONB)
    # A list of Citation objects, best match first.
    results: Mapped[list[dict]] = mapped_column(JSONB)
    document_ids: Mapped[list[UUID]] = mapped_column(ARRAY(Uuid))
    # True when any result was a restricted document at that moment.
    used_restricted: Mapped[bool] = mapped_column(server_default=text("false"), default=False)
    latency_ms: Mapped[int]
