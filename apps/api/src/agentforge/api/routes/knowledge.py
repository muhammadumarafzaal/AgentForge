import asyncio
import hashlib
import re
from typing import Annotated, Any
from uuid import UUID, uuid4

import structlog
from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from agentforge.api.deps import OrgContext, PageDep, require
from agentforge.api.knowledge_schemas import (
    AccessIn,
    ChunkOut,
    DocumentOut,
    DocumentPatch,
    EmbeddingIn,
    EmbeddingModelOut,
    KnowledgeBaseIn,
    KnowledgeBaseOut,
    KnowledgeBasePatch,
    PassageOut,
    ReindexIn,
    SearchIn,
)
from agentforge.api.schemas import Page
from agentforge.core.config import get_settings
from agentforge.core.errors import AppError, Conflict, Unprocessable
from agentforge.core.permissions import Permission, Role
from agentforge.core.redis import enforce_rate_limit
from agentforge.gateway.embeddings import EMBEDDING_MODELS
from agentforge.gateway.types import CAPABILITIES, ProviderError
from agentforge.knowledge.files import HEAD_BYTES, FileRejected, detect_type
from agentforge.knowledge.retrieval import Identity, retrieve
from agentforge.knowledge.storage import StorageError, get_store, new_key
from agentforge.models import (
    Document,
    DocumentChunk,
    DocumentStatus,
    DocumentVisibility,
    KnowledgeBase,
    ModelProviderConfig,
    OrganizationMember,
)
from agentforge.services.access import get_project
from agentforge.services.audit import record_audit
from agentforge.services.document_access import document_visible
from agentforge.services.knowledge import (
    enqueue,
    get_document,
    get_knowledge_base,
    requeue,
    visible_documents,
    visible_knowledge_bases,
)

log = structlog.get_logger()
router = APIRouter(tags=["knowledge"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]
RunCtx = Annotated[OrgContext, Depends(require(Permission.AGENTS_RUN))]
WriteCtx = Annotated[OrgContext, Depends(require(Permission.KNOWLEDGE_WRITE))]

MAX_DOCUMENTS = 1000
_SEARCH_TIMEOUT_SECONDS = 20


class FileTooLarge(AppError):
    status_code = 413
    code = "too_large"


def _audit(ctx: OrgContext, action: str, resource_id: UUID, **details: object) -> None:
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action=action,
        resource_type=action.split(".")[0],
        resource_id=resource_id,
        **details,
    )


async def _out(ctx: OrgContext, bases: list[KnowledgeBase]) -> list[KnowledgeBaseOut]:
    ids = [base.id for base in bases]
    counts = {
        base_id: (total, ready, failed)
        for base_id, total, ready, failed in await ctx.session.execute(
            select(
                Document.knowledge_base_id,
                func.count(),
                func.count().filter(Document.status == DocumentStatus.READY),
                func.count().filter(Document.status == DocumentStatus.FAILED),
            )
            .where(Document.knowledge_base_id.in_(ids), document_visible(ctx.org_id, ctx.user.id))
            .group_by(Document.knowledge_base_id)
        )
    }
    providers = await ctx.session.execute(
        select(ModelProviderConfig.id, ModelProviderConfig.kind).where(
            ModelProviderConfig.id.in_([base.embedding_provider_id for base in bases])
        )
    )
    kinds = {provider_id: kind for provider_id, kind in providers}
    result = []
    for base in bases:
        total, ready, failed = counts.get(base.id, (0, 0, 0))
        result.append(
            KnowledgeBaseOut(
                id=base.id,
                project_id=base.project_id,
                name=base.name,
                description=base.description,
                embedding_provider_id=base.embedding_provider_id,
                embedding_provider_kind=kinds.get(base.embedding_provider_id),
                embedding_model=base.embedding_model,
                dimensions=base.dimensions,
                chunk_size=base.chunk_size,
                chunk_overlap=base.chunk_overlap,
                documents=total,
                ready=ready,
                failed=failed,
                created_at=base.created_at,
                updated_at=base.updated_at,
            )
        )
    return result


async def _check_embedding(ctx: OrgContext, embedding: EmbeddingIn) -> None:
    kind = await ctx.session.scalar(
        select(ModelProviderConfig.kind).where(
            ModelProviderConfig.id == embedding.provider_id,
            ModelProviderConfig.organization_id == ctx.org_id,
        )
    )
    if kind is None:
        raise Unprocessable("The embedding provider does not exist.", code="unknown_provider")
    if not CAPABILITIES[kind].embeddings:
        raise Unprocessable(
            f"The provider {kind} has no embeddings API. Choose another one.",
            code="unsupported_setting",
        )


async def _commit_unique_name(ctx: OrgContext) -> None:
    try:
        await ctx.session.commit()
    except IntegrityError:
        raise Conflict(
            "A knowledge base with this name already exists in the project.", code="name_taken"
        ) from None


@router.get("/embedding-models")
async def list_embedding_models(_: ReadCtx) -> list[EmbeddingModelOut]:
    return [EmbeddingModelOut.model_validate(model) for model in EMBEDDING_MODELS]


@router.get("/knowledge-bases")
async def list_knowledge_bases(
    ctx: ReadCtx, page: PageDep, project_id: UUID | None = None
) -> Page[KnowledgeBaseOut]:
    query = visible_knowledge_bases(ctx)
    if project_id:
        query = query.where(KnowledgeBase.project_id == project_id)
    total = await ctx.session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await ctx.session.scalars(
        query.order_by(KnowledgeBase.name, KnowledgeBase.id).limit(page.limit).offset(page.offset)
    )
    return Page(
        items=await _out(ctx, list(rows)), total=total or 0, limit=page.limit, offset=page.offset
    )


@router.post("/knowledge-bases", status_code=201)
async def create_knowledge_base(body: KnowledgeBaseIn, ctx: WriteCtx) -> KnowledgeBaseOut:
    await get_project(ctx, body.project_id, active=True)
    await _check_embedding(ctx, body.embedding)
    base = KnowledgeBase(
        id=uuid4(),
        organization_id=ctx.org_id,
        project_id=body.project_id,
        name=body.name,
        description=body.description,
        embedding_provider_id=body.embedding.provider_id,
        embedding_model=body.embedding.model,
        dimensions=body.embedding.dimensions,
        chunk_size=body.chunking.size,
        chunk_overlap=body.chunking.overlap,
        created_by=ctx.user.id,
    )
    ctx.session.add(base)
    _audit(ctx, "knowledge_base.created", base.id, name=body.name)
    await _commit_unique_name(ctx)
    await ctx.session.refresh(base)
    return (await _out(ctx, [base]))[0]


@router.get("/knowledge-bases/{knowledge_base_id}")
async def read_knowledge_base(knowledge_base_id: UUID, ctx: ReadCtx) -> KnowledgeBaseOut:
    return (await _out(ctx, [await get_knowledge_base(ctx, knowledge_base_id)]))[0]


@router.patch("/knowledge-bases/{knowledge_base_id}")
async def update_knowledge_base(
    knowledge_base_id: UUID, body: KnowledgeBasePatch, ctx: WriteCtx
) -> KnowledgeBaseOut:
    base = await get_knowledge_base(ctx, knowledge_base_id)
    changes = body.model_dump(exclude_none=True)
    for field, value in changes.items():
        setattr(base, field, value)
    _audit(ctx, "knowledge_base.updated", base.id, **changes)
    await _commit_unique_name(ctx)
    await ctx.session.refresh(base)
    return (await _out(ctx, [base]))[0]


@router.post("/knowledge-bases/{knowledge_base_id}/reindex", status_code=202)
async def reindex_knowledge_base(
    knowledge_base_id: UUID, body: ReindexIn, ctx: WriteCtx
) -> KnowledgeBaseOut:
    """Process every document again, with new settings if any are given.

    Vectors of different models cannot be compared, so no document is searchable until it is ready.
    """
    base = await get_knowledge_base(ctx, knowledge_base_id, lock=True)
    if body.embedding is not None:
        await _check_embedding(ctx, body.embedding)
        base.embedding_provider_id = body.embedding.provider_id
        base.embedding_model = body.embedding.model
        base.dimensions = body.embedding.dimensions
    if body.chunking is not None:
        base.chunk_size = body.chunking.size
        base.chunk_overlap = body.chunking.overlap
    jobs = await requeue(ctx, Document.knowledge_base_id == base.id)
    _audit(ctx, "knowledge_base.reindexed", base.id, **body.model_dump(mode="json"))
    await ctx.session.commit()
    await enqueue(ctx, jobs)
    await ctx.session.refresh(base)
    return (await _out(ctx, [base]))[0]


async def _delete_files(keys: list[str]) -> None:
    """The rows are gone already, so a file that cannot be deleted is only logged."""
    for key in keys:
        try:
            await get_store().delete(key)
        except StorageError as exc:
            log.error("orphaned_file", key=key, error=str(exc))


@router.delete("/knowledge-bases/{knowledge_base_id}", status_code=204)
async def delete_knowledge_base(knowledge_base_id: UUID, ctx: WriteCtx) -> None:
    base = await get_knowledge_base(ctx, knowledge_base_id, lock=True)
    keys = await ctx.session.scalars(
        select(Document.storage_key).where(Document.knowledge_base_id == base.id)
    )
    files = list(keys)
    _audit(ctx, "knowledge_base.deleted", base.id, name=base.name, documents=len(files))
    await ctx.session.delete(base)
    await ctx.session.commit()
    await _delete_files(files)


@router.post("/knowledge-bases/{knowledge_base_id}/search")
async def search_knowledge_base(
    knowledge_base_id: UUID, body: SearchIn, ctx: RunCtx
) -> list[PassageOut]:
    """Try a question. Finds exactly what an agent would find when it acts for the caller."""
    await enforce_rate_limit("knowledge-search", str(ctx.org_id), limit=60, window_seconds=60)
    base = await get_knowledge_base(ctx, knowledge_base_id)
    # End the transaction so no connection is held while the question is embedded.
    await ctx.session.commit()
    identity = Identity(ctx.org_id, base.project_id, ctx.user.id)
    try:
        async with asyncio.timeout(_SEARCH_TIMEOUT_SECONDS):
            passages = await retrieve(identity, [base.id], body.query, body.settings)
    except ProviderError as exc:
        raise Unprocessable(exc.message, code=exc.kind) from None
    except TimeoutError:
        raise Unprocessable(
            "The embedding provider did not respond in time.", code="provider_timeout"
        ) from None
    return [PassageOut.model_validate(passage) for passage in passages]


@router.get("/knowledge-bases/{knowledge_base_id}/documents")
async def list_documents(
    knowledge_base_id: UUID,
    ctx: ReadCtx,
    page: PageDep,
    q: Annotated[str | None, Query(max_length=120)] = None,
    status: DocumentStatus | None = None,
) -> Page[DocumentOut]:
    await get_knowledge_base(ctx, knowledge_base_id)
    query = visible_documents(ctx).where(Document.knowledge_base_id == knowledge_base_id)
    if q:
        query = query.where(Document.name.icontains(q, autoescape=True))
    if status:
        query = query.where(Document.status == status)
    total = await ctx.session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await ctx.session.scalars(
        query.order_by(Document.created_at.desc(), Document.id)
        .limit(page.limit)
        .offset(page.offset)
    )
    return Page(
        items=[DocumentOut.model_validate(row) for row in rows],
        total=total or 0,
        limit=page.limit,
        offset=page.offset,
    )


async def _read_body(request: Request) -> bytes:
    """Read the raw body, giving up as soon as it is larger than allowed."""
    limit = get_settings().upload_max_mb * 1_000_000
    data = bytearray()
    async for part in request.stream():
        data += part
        if len(data) > limit:
            raise FileTooLarge(f"A file can be at most {get_settings().upload_max_mb} MB.")
    return bytes(data)


async def _check_members(ctx: OrgContext, access: AccessIn) -> None:
    wanted = set(access.allowed_user_ids)
    found = await ctx.session.scalars(
        select(OrganizationMember.user_id).where(
            OrganizationMember.organization_id == ctx.org_id, OrganizationMember.user_id.in_(wanted)
        )
    )
    if wanted - set(found):
        raise Unprocessable("A selected person is not a member of this organization.")


def _set_access(document: Document, access: AccessIn) -> None:
    document.visibility = access.visibility
    document.allowed_roles = [role.value for role in access.allowed_roles]
    document.allowed_user_ids = access.allowed_user_ids


@router.post(
    "/knowledge-bases/{knowledge_base_id}/documents",
    status_code=202,
    responses={200: {"model": DocumentOut, "description": "This content is already there."}},
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
)
async def upload_document(
    knowledge_base_id: UUID,
    name: Annotated[str, Query(min_length=1, max_length=255)],
    request: Request,
    response: Response,
    ctx: WriteCtx,
    allowed_role: Annotated[list[Role] | None, Query(max_length=5)] = None,
    allowed_user_id: Annotated[list[UUID] | None, Query(max_length=100)] = None,
) -> DocumentOut:
    """Upload a file as the raw request body. Choosing roles or members restricts it from the start.

    A file with the name of a document you can see becomes a new version of it. The body is not a
    multipart form because a form would be stored in full before any limit or permission applies.
    """
    await enforce_rate_limit("uploads", str(ctx.org_id), limit=120, window_seconds=60)
    await get_knowledge_base(ctx, knowledge_base_id)
    access = None
    if allowed_role or allowed_user_id:
        access = AccessIn(
            visibility=DocumentVisibility.RESTRICTED,
            allowed_roles=allowed_role or [],
            allowed_user_ids=allowed_user_id or [],
        )
        await _check_members(ctx, access)
    # A slow upload must not hold a database connection.
    await ctx.session.commit()
    data = await _read_body(request)
    # Shown to people only. The file is stored under a generated key.
    title = re.sub(r"[\x00-\x1f\x7f]", "", re.split(r"[\\/]", name)[-1]).strip()
    try:
        kind = detect_type(title, data[:HEAD_BYTES])
    except FileRejected as exc:
        raise Unprocessable(exc.message, code=exc.code) from None

    digest = hashlib.sha256(data).hexdigest()
    key = new_key(ctx.org_id, knowledge_base_id)
    try:
        await get_store().put(key, data)
    except StorageError as exc:
        log.error("upload_failed", error=str(exc))
        error = AppError("The file could not be stored. Try again.", code="storage")
        error.status_code = 503
        raise error from None
    obsolete = [key]
    try:
        # The lock makes simultaneous uploads of the same file or name follow one another.
        await get_knowledge_base(ctx, knowledge_base_id, lock=True)
        same_base = Document.knowledge_base_id == knowledge_base_id
        existing = await ctx.session.scalar(
            select(Document).where(same_base, Document.content_hash == digest)
        )
        if existing is not None:
            visible = await ctx.session.scalar(
                visible_documents(ctx).where(Document.id == existing.id)
            )
            if visible is None:
                raise Conflict(
                    "This file is already in the knowledge base, but you do not have access to it.",
                    code="duplicate",
                )
            response.status_code = 200
            return DocumentOut.model_validate(visible)

        changes: dict[str, Any] = {
            "type": kind,
            "size_bytes": len(data),
            "content_hash": digest,
            "storage_key": key,
        }
        document = await ctx.session.scalar(
            visible_documents(ctx)
            .where(same_base, Document.name == title)
            .order_by(Document.created_at.desc())
            .limit(1)
        )
        if document is None:
            count = await ctx.session.scalar(
                select(func.count()).select_from(Document).where(same_base)
            )
            if (count or 0) >= MAX_DOCUMENTS:
                raise Conflict(
                    f"A knowledge base can hold at most {MAX_DOCUMENTS:,} documents.",
                    code="knowledge_base_full",
                )
            document = Document(
                id=uuid4(),
                organization_id=ctx.org_id,
                knowledge_base_id=knowledge_base_id,
                name=title,
                created_by=ctx.user.id,
                **changes,
            )
            ctx.session.add(document)
            replaced = []
        else:
            replaced = [document.storage_key]
            document.version += 1
            for field, value in changes.items():
                setattr(document, field, value)
        if access is not None:
            _set_access(document, access)
        await ctx.session.flush()
        jobs = await requeue(ctx, Document.id == document.id)
        # The name of a restricted document may itself be confidential, so only ids are logged.
        _audit(ctx, "document.uploaded", document.id, version=document.version)
        await ctx.session.commit()
        obsolete = replaced
    finally:
        await _delete_files(obsolete)
    await enqueue(ctx, jobs)
    await ctx.session.refresh(document)
    return DocumentOut.model_validate(document)


@router.get("/documents/{document_id}")
async def read_document(document_id: UUID, ctx: ReadCtx) -> DocumentOut:
    return DocumentOut.model_validate(await get_document(ctx, document_id))


@router.patch("/documents/{document_id}")
async def update_document(document_id: UUID, body: DocumentPatch, ctx: WriteCtx) -> DocumentOut:
    document = await get_document(ctx, document_id)
    if body.access is not None:
        await _check_members(ctx, body.access)
        _set_access(document, body.access)
    if body.attributes is not None:
        document.attributes = body.attributes
    _audit(ctx, "document.updated", document.id, fields=sorted(body.model_fields_set))
    await ctx.session.commit()
    await ctx.session.refresh(document)
    return DocumentOut.model_validate(document)


@router.post("/documents/{document_id}/reindex", status_code=202)
async def reindex_document(document_id: UUID, ctx: WriteCtx) -> DocumentOut:
    """Process a document again, for example after a failure."""
    document = await get_document(ctx, document_id)
    jobs = await requeue(ctx, Document.id == document.id)
    await ctx.session.commit()
    await enqueue(ctx, jobs)
    await ctx.session.refresh(document)
    return DocumentOut.model_validate(document)


@router.delete("/documents/{document_id}", status_code=204)
async def delete_document(document_id: UUID, ctx: WriteCtx) -> None:
    document = await get_document(ctx, document_id)
    _audit(ctx, "document.deleted", document.id, knowledge_base_id=str(document.knowledge_base_id))
    key = document.storage_key
    await ctx.session.delete(document)
    await ctx.session.commit()
    await _delete_files([key])


@router.get("/documents/{document_id}/chunks")
async def list_chunks(document_id: UUID, ctx: ReadCtx, page: PageDep) -> Page[ChunkOut]:
    document = await get_document(ctx, document_id)
    rows = []
    # Until the document is ready its passages are incomplete.
    if document.status is DocumentStatus.READY:
        rows = list(
            await ctx.session.execute(
                select(
                    DocumentChunk.id,
                    DocumentChunk.position,
                    DocumentChunk.content,
                    DocumentChunk.page,
                    DocumentChunk.section,
                    DocumentChunk.token_count,
                )
                .where(DocumentChunk.document_id == document_id)
                .order_by(DocumentChunk.position)
                .limit(page.limit)
                .offset(page.offset)
            )
        )
    return Page(
        items=[ChunkOut.model_validate(row) for row in rows],
        total=document.chunk_count,
        limit=page.limit,
        offset=page.offset,
    )
