from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Select, func, or_, select

from agentforge.api.deps import OrgContext, PageDep, require
from agentforge.api.knowledge_schemas import MemoryOut, MemoryPatch
from agentforge.api.schemas import Page
from agentforge.core.errors import Forbidden, NotFound
from agentforge.core.logging import redact
from agentforge.core.permissions import Permission
from agentforge.execution.memory import live
from agentforge.models import Agent, MemoryEntry, MemoryNamespace, Project
from agentforge.services.access import visible_projects
from agentforge.services.audit import record_audit

router = APIRouter(prefix="/memories", tags=["memory"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]


def _visible(ctx: OrgContext) -> Select[MemoryEntry, str | None]:
    projects = visible_projects(ctx).with_only_columns(Project.id)
    return (
        select(MemoryEntry, Agent.name)
        .outerjoin(Agent, Agent.id == MemoryEntry.agent_id)
        .where(
            MemoryEntry.organization_id == ctx.org_id,
            MemoryEntry.project_id.in_(projects),
            or_(MemoryEntry.namespace != MemoryNamespace.USER, MemoryEntry.user_id == ctx.user.id),
            live(),
        )
    )


def _out(entry: MemoryEntry, agent_name: str | None) -> MemoryOut:
    return MemoryOut(
        id=entry.id,
        project_id=entry.project_id,
        namespace=entry.namespace,
        agent_id=entry.agent_id,
        agent_name=agent_name,
        key=entry.key,
        value=entry.value,
        source_run_id=entry.source_run_id,
        expires_at=entry.expires_at,
        created_at=entry.created_at,
        updated_at=entry.updated_at,
    )


async def _editable(ctx: OrgContext, memory_id: UUID) -> tuple[MemoryEntry, str | None]:
    """Everyone manages their own entries. Shared ones need the permission to change knowledge."""
    row = (
        await ctx.session.execute(_visible(ctx).where(MemoryEntry.id == memory_id))
    ).one_or_none()
    if row is None:
        raise NotFound("Memory not found.")
    entry, agent_name = row
    if entry.namespace is not MemoryNamespace.USER and not ctx.can(Permission.KNOWLEDGE_WRITE):
        raise Forbidden(f"Your role ({ctx.role}) does not allow this action.")
    return entry, agent_name


def _audit(ctx: OrgContext, action: str, entry: MemoryEntry) -> None:
    if entry.namespace is not MemoryNamespace.USER:
        record_audit(
            ctx.session,
            org_id=ctx.org_id,
            actor_id=ctx.user.id,
            action=action,
            resource_type="memory",
            resource_id=entry.id,
            namespace=entry.namespace,
            entry=entry.key,
        )


@router.get("")
async def list_memories(
    ctx: ReadCtx,
    page: PageDep,
    project_id: UUID | None = None,
    namespace: MemoryNamespace | None = None,
    agent_id: UUID | None = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
) -> Page[MemoryOut]:
    query = _visible(ctx)
    if project_id:
        query = query.where(MemoryEntry.project_id == project_id)
    if namespace:
        query = query.where(MemoryEntry.namespace == namespace)
    if agent_id:
        query = query.where(MemoryEntry.agent_id == agent_id)
    if q:
        query = query.where(
            or_(
                MemoryEntry.key.icontains(q, autoescape=True),
                MemoryEntry.value.icontains(q, autoescape=True),
            )
        )
    total = await ctx.session.scalar(
        select(func.count()).select_from(query.with_only_columns(MemoryEntry.id).subquery())
    )
    rows = await ctx.session.execute(
        query.order_by(MemoryEntry.updated_at.desc(), MemoryEntry.id)
        .limit(page.limit)
        .offset(page.offset)
    )
    return Page(
        items=[_out(entry, agent_name) for entry, agent_name in rows],
        total=total or 0,
        limit=page.limit,
        offset=page.offset,
    )


@router.patch("/{memory_id}")
async def update_memory(memory_id: UUID, body: MemoryPatch, ctx: ReadCtx) -> MemoryOut:
    entry, agent_name = await _editable(ctx, memory_id)
    if body.value is not None:
        entry.value = redact(body.value)
    if "expires_at" in body.model_fields_set:
        entry.expires_at = body.expires_at
    _audit(ctx, "memory.updated", entry)
    await ctx.session.commit()
    await ctx.session.refresh(entry)
    return _out(entry, agent_name)


@router.delete("/{memory_id}", status_code=204)
async def delete_memory(memory_id: UUID, ctx: ReadCtx) -> None:
    entry, _ = await _editable(ctx, memory_id)
    _audit(ctx, "memory.deleted", entry)
    await ctx.session.delete(entry)
    await ctx.session.commit()
