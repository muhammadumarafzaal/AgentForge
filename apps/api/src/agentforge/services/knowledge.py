"""Lookups and queueing for knowledge bases and documents. Routes should not query them directly."""

from uuid import UUID

import structlog
from sqlalchemy import ColumnElement, Select, select, update

from agentforge.api.deps import OrgContext
from agentforge.core.errors import NotFound, Unprocessable
from agentforge.execution.config import AgentConfig
from agentforge.execution.queue import enqueue_ingestion
from agentforge.models import Document, DocumentStatus, KnowledgeBase, Project
from agentforge.services.access import visible_projects
from agentforge.services.document_access import document_visible

log = structlog.get_logger()


def visible_knowledge_bases(ctx: OrgContext) -> Select[KnowledgeBase]:
    projects = visible_projects(ctx).with_only_columns(Project.id)
    return select(KnowledgeBase).where(
        KnowledgeBase.organization_id == ctx.org_id, KnowledgeBase.project_id.in_(projects)
    )


async def get_knowledge_base(
    ctx: OrgContext, knowledge_base_id: UUID, *, lock: bool = False
) -> KnowledgeBase:
    query = visible_knowledge_bases(ctx).where(KnowledgeBase.id == knowledge_base_id)
    base = await ctx.session.scalar(query.with_for_update() if lock else query)
    if base is None:
        raise NotFound("Knowledge base not found.")
    return base


def visible_documents(ctx: OrgContext) -> Select[Document]:
    bases = visible_knowledge_bases(ctx).with_only_columns(KnowledgeBase.id)
    return select(Document).where(
        Document.organization_id == ctx.org_id,
        Document.knowledge_base_id.in_(bases),
        document_visible(ctx.org_id, ctx.user.id),
    )


async def get_document(ctx: OrgContext, document_id: UUID) -> Document:
    document = await ctx.session.scalar(visible_documents(ctx).where(Document.id == document_id))
    if document is None:
        raise NotFound("Document not found.")
    return document


async def check_knowledge(ctx: OrgContext, project_id: UUID, config: AgentConfig) -> None:
    """An agent can only use knowledge bases of its own project."""
    wanted = set(config.knowledge.knowledge_base_ids)
    if not wanted:
        return
    found = await ctx.session.scalars(
        visible_knowledge_bases(ctx)
        .where(KnowledgeBase.id.in_(wanted), KnowledgeBase.project_id == project_id)
        .with_only_columns(KnowledgeBase.id)
    )
    if wanted - set(found):
        raise Unprocessable(
            "A selected knowledge base does not exist in this project.",
            code="unknown_knowledge_base",
        )


async def requeue(ctx: OrgContext, *which: ColumnElement[bool]) -> list[tuple[UUID, int]]:
    """Mark documents for processing. A job that is still running for them can no longer save.

    Commit, then pass the result to `enqueue`.
    """
    rows = await ctx.session.execute(
        update(Document)
        .where(Document.organization_id == ctx.org_id, *which)
        .values(
            status=DocumentStatus.PENDING,
            generation=Document.generation + 1,
            claim=None,
            error_code=None,
            error_message=None,
            chunk_count=0,
            token_count=0,
            indexed_at=None,
        )
        .returning(Document.id, Document.generation)
    )
    return [(document_id, generation) for document_id, generation in rows]


async def enqueue(ctx: OrgContext, jobs: list[tuple[UUID, int]]) -> None:
    """Hand documents to the worker. If the queue is down they are marked failed, for a retry."""
    try:
        for document_id, generation in jobs:
            await enqueue_ingestion(ctx.org_id, document_id, generation)
    except Exception:
        log.exception("enqueue_failed", documents=len(jobs))
        await ctx.session.execute(
            update(Document)
            .where(
                Document.organization_id == ctx.org_id,
                Document.id.in_([document_id for document_id, _ in jobs]),
                Document.status == DocumentStatus.PENDING,
            )
            .values(
                status=DocumentStatus.FAILED,
                error_code="queue_unavailable",
                error_message="The document could not be queued. Try again.",
            )
        )
        await ctx.session.commit()
