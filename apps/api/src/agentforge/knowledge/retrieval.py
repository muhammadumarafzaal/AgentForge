"""Finds the passages that answer a question, limited to what one person may read."""

import time
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, Float, Text, case, cast, func, null, select, update
from sqlalchemy.dialects.postgresql import TSQUERY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from agentforge.core.db import session_scope
from agentforge.execution import spans
from agentforge.execution.config import RetrievalSettings
from agentforge.gateway.embeddings import build_embedder
from agentforge.knowledge.embedding import Embedder, EmbedderFactory, load_target
from agentforge.models import (
    AgentRun,
    Document,
    DocumentChunk,
    DocumentStatus,
    DocumentVisibility,
    KnowledgeBase,
    RetrievalLog,
    SpanKind,
)
from agentforge.services.document_access import document_visible

# Reciprocal rank fusion: a passage scores 1 / (60 + rank) in each ranking it appears in.
_RRF_OFFSET = 60
_CANDIDATES = 50


class NoKnowledgeBase(Exception):
    """None of the requested knowledge bases exists in the project."""


@dataclass(frozen=True)
class Identity:
    """Whom a search acts for. Nothing outside the project is searched, and restricted documents
    are left out unless this person may read them."""

    org_id: UUID
    project_id: UUID
    # None finds only unrestricted documents.
    user_id: UUID | None


@dataclass(frozen=True)
class Passage:
    # The citation number, unique within one run.
    number: int
    chunk_id: UUID
    knowledge_base_id: UUID
    document_id: UUID
    document_name: str
    document_version: int
    restricted: bool
    page: int | None
    section: str | None
    content: str
    # 1 is the best possible: first place in every ranking that was used.
    score: float
    similarity: float | None
    vector_rank: int | None
    keyword_rank: int | None
    # Word stems shared with the question.
    matched_terms: list[str]


async def retrieve(
    identity: Identity,
    knowledge_base_ids: list[UUID],
    query: str,
    settings: RetrievalSettings,
    *,
    run_id: UUID | None = None,
    node_execution_id: UUID | None = None,
    numbers: dict[UUID, int] | None = None,
    max_characters: int | None = None,
    embedder_factory: EmbedderFactory = build_embedder,
) -> list[Passage]:
    """Return the best passages first, and log them.

    The search belongs to an agent run, to a step of a workflow run, or to neither.
    `numbers` keeps citation numbers stable over several searches of one run. Raises
    NoKnowledgeBase, or ProviderError when the question cannot be embedded.
    """
    started_at, clock = datetime.now(UTC), time.perf_counter()
    async with session_scope(org_id=identity.org_id) as session:
        bases = list(
            await session.scalars(
                select(KnowledgeBase).where(
                    KnowledgeBase.id.in_(knowledge_base_ids),
                    KnowledgeBase.organization_id == identity.org_id,
                    KnowledgeBase.project_id == identity.project_id,
                )
            )
        )
        if not bases:
            raise NoKnowledgeBase
        by_vector = settings.mode != "keyword"
        targets = [await load_target(session, base) for base in bases] if by_vector else []

    log_id, parent_id = uuid4(), spans.current_parent()
    with spans.covers(log_id, SpanKind.RETRIEVAL, "Search documents"):
        vectors: dict[UUID, list[float]] = {}
        for base, target in zip(bases, targets, strict=False):
            async with Embedder(
                target, run_id=run_id, node_execution_id=node_execution_id, factory=embedder_factory
            ) as embedder:
                vectors[base.id] = (await embedder.embed([query], "query"))[0]

        numbers = {} if numbers is None else numbers
        async with session_scope(org_id=identity.org_id) as session:
            found = [
                passage
                for base in bases
                for passage in await _search(
                    session, identity, base, query, vectors.get(base.id), settings
                )
            ]
            # Ranks are comparable between knowledge bases, similarities of different models not.
            found.sort(key=lambda p: p.score, reverse=True)
            passages: list[Passage] = []
            length = 0
            for passage in found[: settings.top_k]:
                length += len(passage.content)
                if passages and max_characters is not None and length > max_characters:
                    break
                number = numbers.setdefault(passage.chunk_id, len(numbers) + 1)
                passages.append(replace(passage, number=number))
            restricted = any(passage.restricted for passage in passages)
            session.add(
                RetrievalLog(
                    id=log_id,
                    organization_id=identity.org_id,
                    project_id=identity.project_id,
                    run_id=run_id,
                    node_execution_id=node_execution_id,
                    parent_id=parent_id,
                    started_at=started_at,
                    user_id=identity.user_id,
                    knowledge_base_ids=[base.id for base in bases],
                    query=query,
                    settings=settings.model_dump(mode="json"),
                    results=[_citation(passage) for passage in passages],
                    document_ids=sorted({passage.document_id for passage in passages}),
                    used_restricted=restricted,
                    latency_ms=round((time.perf_counter() - clock) * 1000),
                )
            )
            if restricted and run_id is not None:
                await session.execute(
                    update(AgentRun).where(AgentRun.id == run_id).values(is_private=True)
                )
            await session.commit()
    return passages


def _citation(passage: Passage) -> dict:
    kept = ("number", "chunk_id", "document_id", "page", "section", "score", "similarity")
    values = asdict(passage)
    return {key: str(v) if isinstance(v := values[key], UUID) else v for key in kept}


async def _search(
    session: AsyncSession,
    identity: Identity,
    base: KnowledgeBase,
    query: str,
    vector: list[float] | None,
    settings: RetrievalSettings,
) -> list[Passage]:
    """An exact search over every readable passage of one knowledge base.

    An approximate index would apply the access rule after picking its candidates, and could then
    miss passages the person may read.
    """
    # Any shared word counts. Requiring all of them would make most questions find nothing.
    words = cast(
        func.replace(cast(func.plainto_tsquery("english", query), Text), "&", "|"), TSQUERY
    )
    text_score = case(
        (
            DocumentChunk.search.op("@@", is_comparison=True)(words),
            func.ts_rank_cd(DocumentChunk.search, words),
        )
    )
    similarity: ColumnElement[float | None] = (
        cast(null(), Float)
        if vector is None
        else cast(1 - DocumentChunk.embedding.cosine_distance(vector), Float)
    )
    scored = (
        select(
            DocumentChunk.id,
            similarity.label("similarity"),
            (null() if settings.mode == "vector" else text_score).label("text_score"),
        )
        .join(Document, Document.id == DocumentChunk.document_id)
        .join(KnowledgeBase, KnowledgeBase.id == Document.knowledge_base_id)
        .where(
            DocumentChunk.knowledge_base_id == base.id,
            DocumentChunk.organization_id == identity.org_id,
            # Ready documents always have the dimensions of their knowledge base. If those changed
            # after the question was embedded, nothing is ready and nothing is compared.
            KnowledgeBase.dimensions == base.dimensions,
            Document.status == DocumentStatus.READY,
            document_visible(identity.org_id, identity.user_id),
            Document.attributes.contains(settings.attributes),
        )
        .cte("scored")
    )

    def ranked(column: ColumnElement) -> ColumnElement[int | None]:
        # Equal passages share a rank, so the order never depends on their random ids.
        rank = func.rank().over(order_by=column.desc().nulls_last())
        return case((column.is_not(None) & (rank <= _CANDIDATES), rank))

    ranks = select(
        scored,
        ranked(scored.c.similarity).label("vector_rank"),
        ranked(scored.c.text_score).label("keyword_rank"),
    ).cte("ranks")
    used = 2 if settings.mode == "hybrid" else 1
    score = (
        func.coalesce(1.0 / (_RRF_OFFSET + ranks.c.vector_rank), 0)
        + func.coalesce(1.0 / (_RRF_OFFSET + ranks.c.keyword_rank), 0)
    ) * ((_RRF_OFFSET + 1) / used)
    question = func.tsvector_to_array(func.to_tsvector("english", query))
    statement = (
        select(
            DocumentChunk,
            Document,
            cast(score, Float).label("score"),
            ranks.c.similarity,
            ranks.c.vector_rank,
            ranks.c.keyword_rank,
            func.tsvector_to_array(DocumentChunk.search).label("terms"),
            question.label("question"),
        )
        .join(ranks, ranks.c.id == DocumentChunk.id)
        .join(Document, Document.id == DocumentChunk.document_id)
        .where(ranks.c.vector_rank.is_not(None) | ranks.c.keyword_rank.is_not(None))
        .order_by(
            score.desc(),
            ranks.c.similarity.desc().nulls_last(),
            DocumentChunk.document_id,
            DocumentChunk.position,
        )
        .limit(settings.top_k)
        .options(defer(DocumentChunk.embedding))
    )
    if vector is not None and settings.min_similarity is not None:
        statement = statement.where(ranks.c.similarity >= settings.min_similarity)
    return [
        Passage(
            number=0,
            chunk_id=row.DocumentChunk.id,
            knowledge_base_id=base.id,
            document_id=row.Document.id,
            document_name=row.Document.name,
            document_version=row.Document.version,
            restricted=row.Document.visibility is DocumentVisibility.RESTRICTED,
            page=row.DocumentChunk.page,
            section=row.DocumentChunk.section,
            content=row.DocumentChunk.content,
            score=round(row.score, 4),
            similarity=None if row.similarity is None else round(row.similarity, 4),
            vector_rank=row.vector_rank,
            keyword_rank=row.keyword_rank,
            matched_terms=sorted(set(row.terms) & set(row.question)),
        )
        for row in await session.execute(statement)
    ]
