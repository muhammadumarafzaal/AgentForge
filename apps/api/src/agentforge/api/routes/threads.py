from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from sqlalchemy import func, select, update

from agentforge.api.deps import OrgContext, PageDep, require
from agentforge.api.knowledge_schemas import ThreadDetailOut, ThreadIn, ThreadOut, TurnOut
from agentforge.api.routes.agents import get_agent, visible_agents
from agentforge.api.schemas import Page
from agentforge.core.errors import Conflict, NotFound
from agentforge.core.permissions import Permission
from agentforge.models import TERMINAL_STATUSES, Agent, AgentRun, ConversationThread

router = APIRouter(prefix="/threads", tags=["threads"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]
RunCtx = Annotated[OrgContext, Depends(require(Permission.AGENTS_RUN))]

_MAX_TURNS = 100


async def get_thread(ctx: OrgContext, thread_id: UUID) -> ConversationThread:
    """A conversation belongs to the person who started it. Nobody else can open or continue it."""
    thread = await ctx.session.scalar(
        select(ConversationThread).where(
            ConversationThread.id == thread_id,
            ConversationThread.organization_id == ctx.org_id,
            ConversationThread.created_by == ctx.user.id,
            ConversationThread.agent_id.in_(visible_agents(ctx).with_only_columns(Agent.id)),
        )
    )
    if thread is None:
        raise NotFound("Conversation not found.")
    return thread


@router.post("", status_code=201)
async def create_thread(body: ThreadIn, ctx: RunCtx) -> ThreadOut:
    agent = await get_agent(ctx, body.agent_id)
    thread = ConversationThread(
        id=uuid4(), organization_id=ctx.org_id, agent_id=agent.id, created_by=ctx.user.id
    )
    ctx.session.add(thread)
    await ctx.session.commit()
    await ctx.session.refresh(thread)
    return ThreadOut.model_validate(thread)


@router.get("")
async def list_threads(
    ctx: ReadCtx, page: PageDep, agent_id: UUID | None = None
) -> Page[ThreadOut]:
    query = select(ConversationThread).where(
        ConversationThread.organization_id == ctx.org_id,
        ConversationThread.created_by == ctx.user.id,
        ConversationThread.agent_id.in_(visible_agents(ctx).with_only_columns(Agent.id)),
    )
    if agent_id:
        query = query.where(ConversationThread.agent_id == agent_id)
    total = await ctx.session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await ctx.session.scalars(
        query.order_by(ConversationThread.updated_at.desc(), ConversationThread.id)
        .limit(page.limit)
        .offset(page.offset)
    )
    return Page(
        items=[ThreadOut.model_validate(row) for row in rows],
        total=total or 0,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/{thread_id}")
async def read_thread(thread_id: UUID, ctx: ReadCtx) -> ThreadDetailOut:
    thread = await get_thread(ctx, thread_id)
    runs = await ctx.session.scalars(
        select(AgentRun)
        .where(AgentRun.thread_id == thread_id)
        .order_by(AgentRun.created_at.desc())
        .limit(_MAX_TURNS)
    )
    turns = [TurnOut.model_validate(run) for run in runs]
    return ThreadDetailOut(
        **ThreadOut.model_validate(thread).model_dump(), turns=list(reversed(turns))
    )


@router.delete("/{thread_id}", status_code=204)
async def delete_thread(thread_id: UUID, ctx: RunCtx) -> None:
    """Forget the conversation. Its runs stay in the run history."""
    thread = await get_thread(ctx, thread_id)
    active = await ctx.session.scalar(
        select(AgentRun.id).where(
            AgentRun.thread_id == thread_id, AgentRun.status.not_in(TERMINAL_STATUSES)
        )
    )
    if active is not None:
        raise Conflict("Wait for the current answer or stop it first.", code="thread_busy")
    await ctx.session.execute(
        update(AgentRun).where(AgentRun.thread_id == thread_id).values(thread_id=None)
    )
    await ctx.session.delete(thread)
    await ctx.session.commit()
