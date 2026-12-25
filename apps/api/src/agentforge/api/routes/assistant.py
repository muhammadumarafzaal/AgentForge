import json
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID, uuid4

import structlog
from fastapi import APIRouter, Depends
from sqlalchemy import Select, func, select, update
from sqlalchemy.exc import IntegrityError
from sse_starlette import EventSourceResponse, ServerSentEvent

from agentforge.api.assistant_schemas import (
    AssistantInfoOut,
    AssistantModelIn,
    AssistantModelOut,
    AssistantStatusOut,
    AssistantThreadDetailOut,
    AssistantThreadOut,
    AssistantToolCallOut,
    AssistantTurnOut,
    ConfirmIn,
    PathStepOut,
    ProposalOut,
    QuestionIn,
)
from agentforge.api.deps import OrgContext, PageDep, require
from agentforge.api.routes.agents import visible_agents
from agentforge.api.routes.runs import LastEventId, readable_citations
from agentforge.api.routes.workflows import visible_workflows
from agentforge.api.schemas import AgentIn, Page
from agentforge.api.workflow_schemas import WorkflowIn
from agentforge.assistants import proposals
from agentforge.assistants.definitions import ASSISTANTS
from agentforge.assistants.settings import (
    UNAVAILABLE,
    Availability,
    availability,
    choose_model,
)
from agentforge.assistants.tools.knowledge import used_restricted_documents
from agentforge.core.db import session_scope
from agentforge.core.errors import AppError, Conflict, NotFound
from agentforge.core.permissions import Permission
from agentforge.core.redis import enforce_rate_limit
from agentforge.core.security import seal, unseal
from agentforge.execution import events
from agentforge.execution.config import AgentConfig, ModelRef
from agentforge.execution.queue import enqueue_assistant
from agentforge.models import (
    TERMINAL_STATUSES,
    Agent,
    AgentVersion,
    AssistantKey,
    AssistantProposal,
    AssistantRun,
    AssistantThread,
    AssistantToolCall,
    KnowledgeBase,
    McpTool,
    ModelProviderConfig,
    Project,
    RunStatus,
    Workflow,
    WorkflowVersion,
)
from agentforge.services.access import visible_projects
from agentforge.services.knowledge import visible_knowledge_bases
from agentforge.services.usage import admit_run, lock_usage
from agentforge.workflows.definition import WorkflowDefinition

log = structlog.get_logger()
router = APIRouter(prefix="/assistant", tags=["assistant"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]
AskCtx = Annotated[OrgContext, Depends(require(Permission.AGENTS_RUN))]
# Every kind of proposal changes an agent or a workflow.
ConfirmCtx = Annotated[OrgContext, Depends(require(Permission.AGENTS_WRITE))]
ManageCtx = Annotated[OrgContext, Depends(require(Permission.PROVIDERS_MANAGE))]

_MAX_TURNS = 100
_OUTPUT_PREVIEW = 4000


@router.get("")
async def read_status(ctx: ReadCtx) -> AssistantStatusOut:
    state, ref = await availability(ctx)
    model = None
    if ref is not None:
        provider = await ctx.session.get_one(ModelProviderConfig, ref.provider_id)
        model = AssistantModelOut(
            provider_id=provider.id,
            provider_name=provider.name,
            provider_kind=provider.kind,
            model=ref.model,
        )
    return AssistantStatusOut(
        status=state,
        model=model,
        assistants=[
            AssistantInfoOut(
                key=assistant.key,
                version=assistant.version,
                name=assistant.name,
                description=assistant.description,
                suggestions=[s.text for s in assistant.suggestions if ctx.can(s.permission)],
            )
            for assistant in ASSISTANTS.values()
        ],
    )


@router.put("/model")
async def set_model(body: AssistantModelIn, ctx: ManageCtx) -> AssistantStatusOut:
    """Choose the model that answers for the assistants of this organization."""
    await choose_model(ctx, ModelRef(provider_id=body.provider_id, model=body.model))
    return await read_status(ctx)


def _own_threads(ctx: OrgContext) -> Select[AssistantThread]:
    """A conversation belongs to one person. The policies of the database say the same."""
    return select(AssistantThread).where(
        AssistantThread.organization_id == ctx.org_id, AssistantThread.user_id == ctx.user.id
    )


async def _get_thread(ctx: OrgContext, thread_id: UUID) -> AssistantThread:
    thread = await ctx.session.scalar(_own_threads(ctx).where(AssistantThread.id == thread_id))
    if thread is None:
        raise NotFound("Conversation not found.")
    return thread


async def _get_run(ctx: OrgContext, run_id: UUID) -> AssistantRun:
    run = await ctx.session.scalar(
        select(AssistantRun)
        .where(
            AssistantRun.id == run_id,
            AssistantRun.organization_id == ctx.org_id,
            AssistantRun.user_id == ctx.user.id,
        )
        .execution_options(populate_existing=True)
    )
    if run is None:
        raise NotFound("Answer not found.")
    return run


def _thread_out(thread: AssistantThread) -> AssistantThreadOut:
    return AssistantThreadOut(
        id=thread.id,
        title=unseal(thread.title).decode(),
        created_at=thread.created_at,
        updated_at=thread.updated_at,
    )


async def _turns(ctx: OrgContext, runs: list[AssistantRun]) -> list[AssistantTurnOut]:
    ids = [run.id for run in runs]
    calls: dict[UUID, list[tuple[AssistantToolCall, dict[str, Any]]]] = {i: [] for i in ids}
    for call in await ctx.session.scalars(
        select(AssistantToolCall)
        .where(AssistantToolCall.run_id.in_(ids))
        .order_by(AssistantToolCall.started_at)
    ):
        calls[call.run_id].append((call, json.loads(unseal(call.content))))
    drafted: dict[UUID, list[UUID]] = {i: [] for i in ids}
    for run_id, proposal_id in await ctx.session.execute(
        select(AssistantProposal.run_id, AssistantProposal.id)
        .where(AssistantProposal.run_id.in_(ids))
        .order_by(AssistantProposal.created_at)
    ):
        drafted[run_id].append(proposal_id)
    return [
        AssistantTurnOut(
            id=run.id,
            thread_id=run.thread_id,
            status=run.status,
            path=[PathStepOut.model_validate(step) for step in run.path],
            question=unseal(run.question).decode(),
            answer=None if run.answer is None else unseal(run.answer).decode(),
            error_code=run.error_code,
            error_message=run.error_message,
            tool_calls=[
                AssistantToolCallOut(
                    id=call.id,
                    assistant=call.assistant,
                    tool_name=call.tool_name,
                    status=call.status,
                    arguments=content["arguments"],
                    output=content["output"][:_OUTPUT_PREVIEW],
                    latency_ms=call.latency_ms,
                )
                for call, content in calls[run.id]
            ],
            citations=await readable_citations(
                ctx, [cited for _, content in calls[run.id] for cited in content["citations"]]
            ),
            proposal_ids=drafted[run.id],
            input_tokens=run.input_tokens,
            output_tokens=run.output_tokens,
            cost_usd=run.cost_usd,
            created_at=run.created_at,
            finished_at=run.finished_at,
        )
        for run in runs
    ]


async def _first_assistant(ctx: OrgContext, body: QuestionIn) -> AssistantKey:
    if body.assistant or not body.thread_id:
        return body.assistant or AssistantKey.SUPERVISOR
    path = await ctx.session.scalar(
        select(AssistantRun.path)
        .where(AssistantRun.thread_id == body.thread_id)
        .order_by(AssistantRun.created_at.desc())
        .limit(1)
    )
    return AssistantKey(path[-1]["assistant"]) if path else AssistantKey.SUPERVISOR


@router.post("/messages", status_code=202)
async def ask(body: QuestionIn, ctx: AskCtx) -> AssistantTurnOut:
    """Ask a question. The worker answers it, with the rights the caller has at that moment."""
    await enforce_rate_limit("assistant", str(ctx.user.id), limit=30, window_seconds=60)
    if body.thread_id:
        await _get_thread(ctx, body.thread_id)
    state, _ = await availability(ctx)
    if state is not Availability.READY:
        raise Conflict(UNAVAILABLE[state], code=state)
    assistant = ASSISTANTS[await _first_assistant(ctx, body)]
    run = AssistantRun(
        id=uuid4(),
        organization_id=ctx.org_id,
        thread_id=body.thread_id or uuid4(),
        user_id=ctx.user.id,
        status=RunStatus.QUEUED,
        path=[{"assistant": assistant.key, "version": assistant.version}],
        question=seal(body.input.encode()),
    )
    # An answer counts and is limited like any other run of the organization.
    await lock_usage(ctx.session, ctx.org_id)
    await admit_run(ctx.session, ctx.org_id)
    if body.thread_id:
        await ctx.session.execute(
            update(AssistantThread)
            .where(AssistantThread.id == body.thread_id)
            .values(updated_at=func.now())
        )
    else:
        title = " ".join(body.input.split())[:120]
        ctx.session.add(
            AssistantThread(
                id=run.thread_id,
                organization_id=ctx.org_id,
                user_id=ctx.user.id,
                title=seal(title.encode()),
            )
        )
        await ctx.session.flush()
    try:
        async with ctx.session.begin_nested():
            ctx.session.add(run)
    except IntegrityError:
        raise Conflict(
            "This conversation is still waiting for an answer.", code="thread_busy"
        ) from None
    await ctx.session.commit()
    try:
        await enqueue_assistant(ctx.org_id, ctx.user.id, run.id)
    except Exception:
        log.exception("enqueue_failed", run_id=str(run.id))
        run.status = RunStatus.FAILED
        run.error_code = "queue_unavailable"
        run.error_message = "The question could not be queued."
        run.finished_at = datetime.now(UTC)
        await ctx.session.commit()
        error = AppError("The question could not be queued. Try again.", code="queue_unavailable")
        error.status_code = 503
        raise error from None
    await ctx.session.refresh(run)
    return (await _turns(ctx, [run]))[0]


@router.get("/threads")
async def list_threads(ctx: AskCtx, page: PageDep) -> Page[AssistantThreadOut]:
    query = _own_threads(ctx)
    total = await ctx.session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await ctx.session.scalars(
        query.order_by(AssistantThread.updated_at.desc(), AssistantThread.id)
        .limit(page.limit)
        .offset(page.offset)
    )
    return Page(
        items=[_thread_out(row) for row in rows],
        total=total or 0,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/threads/{thread_id}")
async def read_thread(thread_id: UUID, ctx: AskCtx) -> AssistantThreadDetailOut:
    """A conversation with its latest turns, oldest first."""
    thread = await _get_thread(ctx, thread_id)
    runs = list(
        await ctx.session.scalars(
            select(AssistantRun)
            .where(AssistantRun.thread_id == thread_id)
            .order_by(AssistantRun.created_at.desc())
            .limit(_MAX_TURNS)
        )
    )
    return AssistantThreadDetailOut(
        **_thread_out(thread).model_dump(), turns=await _turns(ctx, runs[::-1])
    )


@router.delete("/threads/{thread_id}", status_code=204)
async def delete_thread(thread_id: UUID, ctx: AskCtx) -> None:
    """Delete a conversation with everything in it. What was confirmed stays."""
    thread = await _get_thread(ctx, thread_id)
    active = await ctx.session.scalar(
        select(AssistantRun.id).where(
            AssistantRun.thread_id == thread_id, AssistantRun.status.not_in(TERMINAL_STATUSES)
        )
    )
    if active is not None:
        raise Conflict("Wait for the current answer or stop it first.", code="thread_busy")
    await ctx.session.delete(thread)
    await ctx.session.commit()


@router.get("/runs/{run_id}")
async def read_turn(run_id: UUID, ctx: AskCtx) -> AssistantTurnOut:
    return (await _turns(ctx, [await _get_run(ctx, run_id)]))[0]


@router.post("/runs/{run_id}/cancel", status_code=202)
async def cancel_turn(run_id: UUID, ctx: AskCtx) -> AssistantTurnOut:
    run = await _get_run(ctx, run_id)
    if run.status in TERMINAL_STATUSES:
        raise Conflict("This answer is already finished.", code="already_finished")
    await events.request_cancel(run_id)
    cancelled = await ctx.session.scalar(
        update(AssistantRun)
        .where(AssistantRun.id == run_id, AssistantRun.status == RunStatus.QUEUED)
        .values(status=RunStatus.CANCELLED, finished_at=func.now())
        .returning(AssistantRun.id)
    )
    await ctx.session.commit()
    if cancelled:
        await events.publish(run_id, "run.cancelled")
    return await read_turn(run_id, ctx)


@router.get("/runs/{run_id}/events")
async def stream_turn(
    run_id: UUID, ctx: AskCtx, last_event_id: LastEventId = "0"
) -> EventSourceResponse:
    """An answer as Server-Sent Events, for the person who asked."""
    await _get_run(ctx, run_id)
    org_id, user_id = ctx.org_id, ctx.user.id
    # A stream can stay open for minutes, so give the connection back before it starts.
    await ctx.session.close()

    async def closing_event() -> ServerSentEvent | None:
        """Built from the database, for streams that have already expired."""
        async with session_scope(org_id=org_id, user_id=user_id) as session:
            run = await session.get(AssistantRun, run_id)
        if run is None or run.status not in TERMINAL_STATUSES:
            return None
        data = {
            "output": None if run.answer is None else unseal(run.answer).decode(),
            "error_code": run.error_code,
            "error_message": run.error_message,
        }
        return ServerSentEvent(json.dumps(data), event=f"run.{run.status}")

    async def stream() -> AsyncIterator[ServerSentEvent]:
        finished = await closing_event()
        if finished is not None and not await events.read(run_id, last_event_id, block_ms=1):
            yield finished
            return
        async for event in events.follow(run_id, last_event_id):
            if event is not None:
                yield ServerSentEvent(json.dumps(event.data), event=event.type, id=event.id)
            elif final := await closing_event():
                yield final
                return

    return EventSourceResponse(
        stream(),
        headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"},
        ping=15,
    )


def _ids(value: Any) -> Iterator[UUID]:
    if isinstance(value, str) and len(value) == 36:
        try:
            yield UUID(value)
        except ValueError:
            return
    elif isinstance(value, dict | list):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _ids(item)


async def _names(ctx: OrgContext, *contents: dict[str, Any] | None) -> dict[str, str]:
    """Names for the ids in a proposal, as far as the caller may see what they belong to."""
    wanted = set(_ids(list(contents)))
    names: dict[str, str] = {}
    for query in (
        select(ModelProviderConfig.id, ModelProviderConfig.name).where(
            ModelProviderConfig.id.in_(wanted), ModelProviderConfig.organization_id == ctx.org_id
        ),
        select(McpTool.id, McpTool.model_name).where(
            McpTool.id.in_(wanted), McpTool.organization_id == ctx.org_id
        ),
        visible_knowledge_bases(ctx)
        .where(KnowledgeBase.id.in_(wanted))
        .with_only_columns(KnowledgeBase.id, KnowledgeBase.name),
        visible_agents(ctx)
        .join(AgentVersion, AgentVersion.agent_id == Agent.id)
        .where(AgentVersion.id.in_(wanted))
        .with_only_columns(AgentVersion.id, Agent.name + func.format(" v%s", AgentVersion.number)),
    ):
        names |= {str(found_id): name for found_id, name in await ctx.session.execute(query)}
    return names


async def _proposal_out(ctx: OrgContext, proposal: AssistantProposal) -> ProposalOut:
    payload = proposals.read_payload(proposal)
    run = await _get_run(ctx, proposal.run_id)
    fields: dict[str, Any] = {"target_id": None, "base_version": None, "before": None}
    project_id: UUID | None = None
    match payload:
        case AgentIn() | WorkflowIn():
            project_id = payload.project_id
            fields |= {
                "name": payload.name,
                "description": payload.description,
                "note": payload.note,
                "after": payload.config.model_dump(mode="json")
                if isinstance(payload, AgentIn)
                else payload.definition,
            }
        case proposals.AgentChange(agent_id=target_id, body=body):
            row = (
                await ctx.session.execute(
                    visible_agents(ctx)
                    .join(AgentVersion, AgentVersion.agent_id == Agent.id)
                    .where(AgentVersion.id == payload.base_version_id)
                    .with_only_columns(
                        Agent.project_id, Agent.name, AgentVersion.number, AgentVersion.config
                    )
                )
            ).one_or_none()
            fields |= {"target_id": target_id, "note": body.note}
            fields["after"] = body.config.model_dump(mode="json")
        case proposals.WorkflowChange(workflow_id=target_id, body=body):
            row = (
                await ctx.session.execute(
                    visible_workflows(ctx)
                    .join(WorkflowVersion, WorkflowVersion.workflow_id == Workflow.id)
                    .where(WorkflowVersion.id == payload.base_version_id)
                    .with_only_columns(
                        Workflow.project_id,
                        Workflow.name,
                        WorkflowVersion.number,
                        WorkflowVersion.definition,
                    )
                )
            ).one_or_none()
            fields |= {"target_id": target_id, "note": body.note, "after": body.definition}
    if fields["target_id"]:
        if row is None:
            # The person lost access to the project after the proposal was made.
            raise NotFound("What this proposal changes was not found.")
        project_id, name, number, before = row
        # With the defaults of settings that are newer than this version, as in the new content.
        schema = AgentConfig if isinstance(payload, proposals.AgentChange) else WorkflowDefinition
        before = schema.model_validate(before).model_dump(mode="json")
        fields |= {"name": name, "description": "", "base_version": number, "before": before}
    return ProposalOut(
        id=proposal.id,
        thread_id=run.thread_id,
        kind=proposal.kind,
        status=proposals.state(proposal),
        project_name=await ctx.session.scalar(
            visible_projects(ctx).where(Project.id == project_id).with_only_columns(Project.name)
        ),
        names=await _names(ctx, fields["before"], fields["after"]),
        used_restricted=await used_restricted_documents(ctx, run.thread_id),
        digest=proposal.digest,
        created_at=proposal.created_at,
        expires_at=proposal.expires_at,
        decided_at=proposal.decided_at,
        resource_id=proposal.resource_id,
        **fields,
    )


@router.get("/proposals/{proposal_id}")
async def read_proposal(proposal_id: UUID, ctx: AskCtx) -> ProposalOut:
    return await _proposal_out(ctx, await proposals.get_proposal(ctx, proposal_id))


@router.post("/proposals/{proposal_id}/confirm")
async def confirm_proposal(proposal_id: UUID, body: ConfirmIn, ctx: ConfirmCtx) -> ProposalOut:
    """Carry out a proposal, once, exactly as its owner saw it."""
    return await _proposal_out(ctx, await proposals.confirm(ctx, proposal_id, body.digest))


@router.post("/proposals/{proposal_id}/dismiss")
async def dismiss_proposal(proposal_id: UUID, ctx: AskCtx) -> ProposalOut:
    return await _proposal_out(ctx, await proposals.dismiss(ctx, proposal_id))
