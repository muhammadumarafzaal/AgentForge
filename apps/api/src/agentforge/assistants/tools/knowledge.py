"""Search in the knowledge bases, under the same access rules as a search by an agent."""

import asyncio
from typing import Annotated
from uuid import UUID

from pydantic import Field
from sqlalchemy import select, update

from agentforge.api.deps import OrgContext
from agentforge.api.schemas import Input
from agentforge.assistants.toolkit import Found, Turn, tool
from agentforge.core.permissions import Permission
from agentforge.core.redis import enforce_rate_limit
from agentforge.execution.config import RetrievalSettings
from agentforge.execution.tools import ToolError
from agentforge.gateway.types import ProviderError
from agentforge.knowledge.retrieval import Identity, Passage, citation, retrieve
from agentforge.knowledge.tools import MAX_CHARACTERS
from agentforge.models import AssistantRun, KnowledgeBase
from agentforge.services.knowledge import get_knowledge_base, visible_knowledge_bases

_MAX_BASES = 10
_PER_PROJECT = 6
_TIMEOUT_SECONDS = 60


class KnowledgeSearch(Input):
    query: Annotated[str, Field(min_length=1, max_length=2000)]
    knowledge_base_ids: Annotated[
        list[UUID],
        Field(max_length=_MAX_BASES, description="Leave empty to search every knowledge base."),
    ] = []


async def _bases(ctx: OrgContext, wanted: list[UUID]) -> list[KnowledgeBase]:
    if wanted:
        return [await get_knowledge_base(ctx, base_id) for base_id in dict.fromkeys(wanted)]
    query = visible_knowledge_bases(ctx).order_by(KnowledgeBase.updated_at.desc())
    return list(await ctx.session.scalars(query.limit(_MAX_BASES + 1)))


@tool(Permission.AGENTS_RUN, KnowledgeSearch)
async def search_knowledge(ctx: OrgContext, turn: Turn, arguments: KnowledgeSearch) -> Found:
    """Search the documents this person may read. Returns numbered passages. Cite every passage you
    use by its number, for example [1]."""
    await enforce_rate_limit("knowledge-search", str(ctx.org_id), limit=60, window_seconds=60)
    bases = await _bases(ctx, arguments.knowledge_base_ids)
    if not bases:
        raise ToolError("There are no knowledge bases that this person can see.")
    searched, left_out = bases[:_MAX_BASES], len(bases) > _MAX_BASES
    by_project: dict[UUID, list[UUID]] = {}
    for base in searched:
        by_project.setdefault(base.project_id, []).append(base.id)
    # End the transaction so no connection is held while the question is embedded.
    await ctx.session.commit()

    passages: list[Passage] = []
    try:
        async with asyncio.timeout(_TIMEOUT_SECONDS):
            for project_id, base_ids in by_project.items():
                passages += await retrieve(
                    Identity(turn.org_id, project_id, turn.user_id),
                    base_ids,
                    arguments.query,
                    RetrievalSettings(top_k=_PER_PROJECT),
                    numbers=turn.numbers,
                    max_characters=MAX_CHARACTERS // len(by_project),
                )
    except ProviderError as error:
        raise ToolError(f"The search failed: {error.message}") from None
    except TimeoutError:
        raise ToolError("The embedding provider did not respond in time.") from None

    if any(passage.restricted for passage in passages):
        await ctx.session.execute(
            update(AssistantRun).where(AssistantRun.id == turn.run_id).values(used_restricted=True)
        )
        await ctx.session.commit()
    data = {
        "searched": [base.name for base in searched],
        "more_knowledge_bases_not_searched": left_out,
        "passages": [
            {
                "number": passage.number,
                "document": passage.document_name,
                "page": passage.page,
                "section": passage.section,
                "text": passage.content,
            }
            for passage in passages
        ],
    }
    return Found(data, max_text=MAX_CHARACTERS, citations=[citation(p) for p in passages])


async def used_restricted_documents(ctx: OrgContext, thread_id: UUID) -> bool:
    """Whether any turn of the conversation read a document that not everyone may read."""
    found = await ctx.session.scalar(
        select(AssistantRun.id)
        .where(AssistantRun.thread_id == thread_id, AssistantRun.used_restricted)
        .limit(1)
    )
    return found is not None
