from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, model_validator

from agentforge.api.schemas import Input, Name, Output
from agentforge.core.permissions import Role
from agentforge.execution.config import RetrievalSettings
from agentforge.execution.memory import MAX_VALUE_LENGTH
from agentforge.gateway.embeddings import MAX_DIMENSIONS
from agentforge.gateway.types import ProviderKind
from agentforge.knowledge.files import DocumentType
from agentforge.models import DocumentStatus, DocumentVisibility, MemoryNamespace, RunStatus

ModelName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
AttributeName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)
]
AttributeValue = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]


class EmbeddingModelOut(Output):
    """A suggestion. Any other model name of a supported provider is accepted as well."""

    kind: ProviderKind
    model: str
    dimensions: int


class EmbeddingIn(Input):
    provider_id: UUID
    model: ModelName
    dimensions: int = Field(ge=8, le=MAX_DIMENSIONS)


class ChunkingIn(Input):
    # Both in estimated tokens.
    size: int = Field(default=400, ge=50, le=2000)
    overlap: int = Field(default=60, ge=0, le=1000)

    @model_validator(mode="after")
    def _overlap_fits(self) -> "ChunkingIn":
        if self.overlap * 2 > self.size:
            raise ValueError("The overlap can be at most half of the passage size")
        return self


class KnowledgeBaseIn(Input):
    project_id: UUID
    name: Name
    description: str = Field(default="", max_length=2000)
    embedding: EmbeddingIn
    chunking: ChunkingIn = ChunkingIn()


class KnowledgeBasePatch(Input):
    name: Name | None = None
    description: str | None = Field(default=None, max_length=2000)


class ReindexIn(Input):
    """Settings that change what is stored for every document, so all are processed again."""

    embedding: EmbeddingIn | None = None
    chunking: ChunkingIn | None = None


class KnowledgeBaseOut(BaseModel):
    id: UUID
    project_id: UUID
    name: str
    description: str
    embedding_provider_id: UUID
    # None when the provider was removed.
    embedding_provider_kind: ProviderKind | None
    embedding_model: str
    dimensions: int
    chunk_size: int
    chunk_overlap: int
    # Counts only the documents the caller may read.
    documents: int
    ready: int
    failed: int
    created_at: datetime
    updated_at: datetime


class AccessIn(Input):
    visibility: DocumentVisibility
    allowed_roles: list[Role] = Field(default=[], max_length=5)
    allowed_user_ids: list[UUID] = Field(default=[], max_length=100)

    @model_validator(mode="after")
    def _someone_is_allowed(self) -> "AccessIn":
        chosen = bool(self.allowed_roles or self.allowed_user_ids)
        if (self.visibility is DocumentVisibility.RESTRICTED) != chosen:
            raise ValueError("Choose roles or members for a restricted document, and only then")
        return self


class DocumentPatch(Input):
    access: AccessIn | None = None
    attributes: dict[AttributeName, AttributeValue] | None = Field(default=None, max_length=20)


class DocumentOut(Output):
    id: UUID
    knowledge_base_id: UUID
    name: str
    type: DocumentType
    size_bytes: int
    content_hash: str
    version: int
    attributes: dict[str, str]
    visibility: DocumentVisibility
    allowed_roles: list[Role]
    allowed_user_ids: list[UUID]
    status: DocumentStatus
    error_code: str | None
    error_message: str | None
    page_count: int | None
    chunk_count: int
    token_count: int
    created_at: datetime
    updated_at: datetime
    indexed_at: datetime | None


class ChunkOut(Output):
    id: UUID
    position: int
    content: str
    page: int | None
    section: str | None
    token_count: int


class SearchIn(Input):
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    settings: RetrievalSettings = RetrievalSettings()


class PassageOut(Output):
    number: int
    chunk_id: UUID
    document_id: UUID
    document_name: str
    document_version: int
    page: int | None
    section: str | None
    content: str
    score: float
    similarity: float | None
    vector_rank: int | None
    keyword_rank: int | None
    matched_terms: list[str]


class MemoryOut(BaseModel):
    id: UUID
    project_id: UUID
    namespace: MemoryNamespace
    agent_id: UUID | None
    agent_name: str | None
    key: str
    value: str
    source_run_id: UUID | None
    expires_at: datetime | None
    created_at: datetime
    updated_at: datetime


class MemoryPatch(Input):
    value: Annotated[str, StringConstraints(min_length=1, max_length=MAX_VALUE_LENGTH)] | None = (
        None
    )
    # Send null to keep the entry until someone deletes it.
    expires_at: datetime | None = None


class ThreadIn(Input):
    agent_id: UUID


class ThreadOut(Output):
    id: UUID
    agent_id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


class TurnOut(Output):
    id: UUID
    status: RunStatus
    input: str
    output: str | None
    error_message: str | None
    created_at: datetime


class ThreadDetailOut(ThreadOut):
    # The latest 100, oldest first.
    turns: list[TurnOut]
