"""Turns an uploaded file into searchable passages. Runs in the worker."""

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import batched
from uuid import UUID, uuid4

import structlog
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.core.db import session_scope
from agentforge.gateway.embeddings import BATCH_SIZE, build_embedder
from agentforge.gateway.types import ProviderError
from agentforge.knowledge.chunking import Chunk
from agentforge.knowledge.embedding import Embedder, EmbedderFactory, EmbeddingTarget, load_target
from agentforge.knowledge.files import DocumentType, FileRejected
from agentforge.knowledge.parsing import Parsed, parse_file
from agentforge.knowledge.storage import StorageError, get_store
from agentforge.models import Document, DocumentChunk, DocumentStatus, KnowledgeBase

log = structlog.get_logger()

# Searches compare the question with every passage, which stays fast up to about this size.
MAX_CHUNKS_PER_BASE = 50_000
# Reading files is heavy on memory and CPU, so one worker reads only a few at a time.
_PARSE_SLOTS = asyncio.Semaphore(2)


class _Superseded(Exception):
    """The document was deleted, replaced or queued again while it was being processed."""


@dataclass(frozen=True)
class _Job:
    document_id: UUID
    knowledge_base_id: UUID
    claim: UUID
    type: DocumentType
    storage_key: str
    chunk_size: int
    chunk_overlap: int
    target: EmbeddingTarget


async def ingest_document(
    org_id: UUID, document_id: UUID, generation: int, factory: EmbedderFactory = build_embedder
) -> None:
    claim = uuid4()
    error: tuple[str, str] | None = None
    try:
        job = await _claim(org_id, document_id, generation, claim)
        if job is None:
            return
        await _process(org_id, job, factory)
    except _Superseded:
        log.info("ingestion_superseded", document_id=str(document_id))
    except FileRejected as exc:
        error = (exc.code, exc.message)
    except ProviderError as exc:
        error = (exc.kind, exc.message)
    except StorageError as exc:
        error = ("storage", str(exc))
    except asyncio.CancelledError:
        # The worker is shutting down or the job took too long.
        await asyncio.shield(
            _fail(org_id, document_id, claim, ("interrupted", "Processing was interrupted."))
        )
        raise
    except Exception:
        log.exception("ingestion_crashed", document_id=str(document_id))
        error = ("internal_error", "Processing failed unexpectedly.")
    if error is not None:
        await _fail(org_id, document_id, claim, error)


async def _claim(org_id: UUID, document_id: UUID, generation: int, claim: UUID) -> _Job | None:
    """Take over the document. A repeated delivery takes over from a worker that disappeared."""
    async with session_scope(org_id=org_id) as session:
        document = await session.scalar(
            update(Document)
            .where(
                Document.id == document_id,
                Document.generation == generation,
                Document.status.in_([DocumentStatus.PENDING, DocumentStatus.PROCESSING]),
            )
            .values(status=DocumentStatus.PROCESSING, claim=claim)
            .returning(Document)
        )
        if document is None:
            return None
        await session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
        base = await session.get_one(KnowledgeBase, document.knowledge_base_id)
        await session.commit()
        return _Job(
            document.id,
            base.id,
            claim,
            document.type,
            document.storage_key,
            base.chunk_size,
            base.chunk_overlap,
            await load_target(session, base),
        )


async def _lock(session: AsyncSession, job: _Job) -> Document:
    document = await session.scalar(
        select(Document)
        .where(Document.id == job.document_id, Document.claim == job.claim)
        .with_for_update()
    )
    if document is None:
        raise _Superseded
    return document


async def _process(org_id: UUID, job: _Job, factory: EmbedderFactory) -> None:
    data = await get_store().get(job.storage_key)
    async with _PARSE_SLOTS:
        parsed = await parse_file(job.type, data, job.chunk_size, job.chunk_overlap)
    await _check_capacity(org_id, job, parsed)
    async with Embedder(job.target, document_id=job.document_id, factory=factory) as embedder:
        for batch in batched(enumerate(parsed.chunks), BATCH_SIZE):
            texts = [_embedded_text(chunk) for _, chunk in batch]
            vectors = await embedder.embed(texts, "document")
            async with session_scope(org_id=org_id) as session:
                await _lock(session, job)
                session.add_all(
                    DocumentChunk(
                        organization_id=org_id,
                        knowledge_base_id=job.knowledge_base_id,
                        document_id=job.document_id,
                        position=position,
                        content=chunk.content,
                        page=chunk.page,
                        section=chunk.section,
                        token_count=chunk.token_count,
                        embedding=vector,
                    )
                    for (position, chunk), vector in zip(batch, vectors, strict=True)
                )
                await session.commit()
    async with session_scope(org_id=org_id) as session:
        document = await _lock(session, job)
        document.status = DocumentStatus.READY
        document.claim = None
        document.page_count = parsed.page_count
        document.chunk_count = len(parsed.chunks)
        document.token_count = sum(chunk.token_count for chunk in parsed.chunks)
        document.indexed_at = datetime.now(UTC)
        await session.commit()
    log.info("document_ready", document_id=str(job.document_id), chunks=len(parsed.chunks))


def _embedded_text(chunk: Chunk) -> str:
    return f"{chunk.section}\n\n{chunk.content}" if chunk.section else chunk.content


async def _check_capacity(org_id: UUID, job: _Job, parsed: Parsed) -> None:
    async with session_scope(org_id=org_id) as session:
        used = await session.scalar(
            select(func.coalesce(func.sum(Document.chunk_count), 0)).where(
                Document.knowledge_base_id == job.knowledge_base_id,
                Document.id != job.document_id,
            )
        )
    if (used or 0) + len(parsed.chunks) > MAX_CHUNKS_PER_BASE:
        raise FileRejected(
            "knowledge_base_full",
            f"A knowledge base can hold at most {MAX_CHUNKS_PER_BASE:,} passages.",
        )


async def _fail(org_id: UUID, document_id: UUID, claim: UUID, error: tuple[str, str]) -> None:
    async with session_scope(org_id=org_id) as session:
        failed = await session.scalar(
            update(Document)
            .where(Document.id == document_id, Document.claim == claim)
            .values(
                status=DocumentStatus.FAILED,
                claim=None,
                error_code=error[0],
                error_message=error[1][:1000],
            )
            .returning(Document.id)
        )
        if failed is not None:
            await session.execute(
                delete(DocumentChunk).where(DocumentChunk.document_id == document_id)
            )
        await session.commit()
    log.info("document_failed", document_id=str(document_id), error_code=error[0])
