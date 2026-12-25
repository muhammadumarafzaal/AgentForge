"""The public API of deployments, for programs that hold an API key."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import suppress
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.routing import APIRoute
from sqlalchemy import select
from sse_starlette import EventSourceResponse, ServerSentEvent
from starlette.types import Message

from agentforge.api.deployment_schemas import DeploymentRunOut, InvocationErrorOut, InvokeIn
from agentforge.api.key_auth import KeyContext, require_scope
from agentforge.core.db import session_scope
from agentforge.core.errors import Conflict, NotFound, PayloadTooLarge
from agentforge.core.redis import RateLimit, enforce_rate_limit
from agentforge.execution import events
from agentforge.models import (
    TERMINAL_STATUSES,
    AgentRun,
    ApiKeyScope,
    Deployment,
    DeploymentRevision,
    DeploymentStatus,
    RunStatus,
)
from agentforge.services.deployments import live_revision
from agentforge.services.runs import submit_run

MAX_BODY_BYTES = 1_000_000
# Separate from the limit for new runs, so that following a run does not use that up.
_READS_PER_MINUTE = 300

# A run that needs a decision by a person can wait for days, so nobody waits for it here.
_WAITING = "approval.requested"
_STOPPING = events.TERMINAL_EVENTS | {_WAITING}
# What a caller may see of each event. Tool calls and model calls are left out.
_PUBLIC_FIELDS: dict[str, tuple[str, ...]] = {
    "run.started": (),
    "text.delta": ("text",),
    _WAITING: (),
    "run.succeeded": ("output",),
    "run.failed": ("error_code", "error_message"),
    "run.cancelled": (),
}


class _LimitedBodyRoute(APIRoute):
    """Refuses a large body while it arrives, before it is parsed or fully in memory."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def limited(request: Request) -> Response:
            body = bytearray()
            async for part in request.stream():
                body += part
                if len(body) > MAX_BODY_BYTES:
                    raise PayloadTooLarge(f"The request is larger than {MAX_BODY_BYTES:,} bytes.")

            async def replay() -> Message:
                return {"type": "http.request", "body": bytes(body), "more_body": False}

            return await handler(Request(request.scope, replay))

        return limited


router = APIRouter(
    prefix="/deployments/{slug}", tags=["deployment API"], route_class=_LimitedBodyRoute
)

InvokeCtx = Annotated[KeyContext, Depends(require_scope(ApiKeyScope.INVOKE))]
ReadCtx = Annotated[KeyContext, Depends(require_scope(ApiKeyScope.READ_RUNS))]


async def _find_deployment(ctx: KeyContext, slug: str) -> Deployment:
    query = select(Deployment).where(
        Deployment.organization_id == ctx.org_id, Deployment.slug == slug
    )
    if ctx.key.deployment_id is not None:
        query = query.where(Deployment.id == ctx.key.deployment_id)
    deployment = await ctx.session.scalar(query)
    if deployment is None:
        raise NotFound("Deployment not found.")
    return deployment


async def _limit_calls(ctx: KeyContext, deployment: Deployment) -> RateLimit:
    """Count the call against the key and the deployment. Returns the limit that is closer."""
    by_key = await enforce_rate_limit(
        "api-key", str(ctx.key.id), limit=ctx.key.requests_per_minute, window_seconds=60
    )
    by_deployment = await enforce_rate_limit(
        "deployment", str(deployment.id), limit=deployment.requests_per_minute, window_seconds=60
    )
    return min(by_key, by_deployment, key=lambda state: state.remaining)


async def _limit_reads(ctx: KeyContext) -> RateLimit:
    return await enforce_rate_limit(
        "api-key-reads", str(ctx.key.id), limit=_READS_PER_MINUTE, window_seconds=60
    )


async def _run_out(ctx: KeyContext, deployment: Deployment, run_id: UUID) -> DeploymentRunOut:
    """Read a run that this key started. Runs of other callers are not found."""
    row = (
        await ctx.session.execute(
            select(AgentRun, DeploymentRevision.number)
            .join(DeploymentRevision, DeploymentRevision.id == AgentRun.deployment_revision_id)
            .where(
                AgentRun.id == run_id,
                AgentRun.organization_id == ctx.org_id,
                AgentRun.deployment_id == deployment.id,
                AgentRun.api_key_id == ctx.key.id,
            )
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        raise NotFound("Run not found.")
    run, revision = row
    error = None
    if run.error_code:
        error = InvocationErrorOut(code=run.error_code, message=run.error_message or "")
    return DeploymentRunOut(
        id=run.id,
        deployment=deployment.slug,
        revision=revision,
        status=run.status,
        output=run.output,
        error=error,
        is_mock=run.is_mock,
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        cost_usd=run.cost_usd,
        created_at=run.created_at,
        finished_at=run.finished_at,
    )


async def _wait(run_id: UUID, seconds: int) -> None:
    """Return when the run ends or needs a person, or when the time is up."""
    with suppress(TimeoutError):
        async with asyncio.timeout(seconds):
            async for event in events.follow(run_id):
                if event is not None and event.type in _STOPPING:
                    return


def _final_event(run: DeploymentRunOut) -> ServerSentEvent:
    data = {
        "output": run.output,
        "error_code": run.error.code if run.error else None,
        "error_message": run.error.message if run.error else None,
    }
    event_type = f"run.{run.status}"
    shown = {field: data[field] for field in _PUBLIC_FIELDS[event_type]}
    return ServerSentEvent(json.dumps(shown), event=event_type)


async def _event_stream(
    ctx: KeyContext, deployment: Deployment, run: DeploymentRunOut, after: str
) -> AsyncIterator[ServerSentEvent]:
    async def latest() -> DeploymentRunOut:
        async with session_scope(org_id=ctx.org_id) as session:
            return await _run_out(KeyContext(session, ctx.org_id, ctx.key), deployment, run.id)

    # The events expire some time after the run. Its result does not.
    if run.status in TERMINAL_STATUSES and not await events.read(run.id, after, block_ms=1):
        yield _final_event(run)
        return
    async for event in events.follow(run.id, after):
        if event is None:
            current = await latest()
            if current.status in TERMINAL_STATUSES:
                yield _final_event(current)
                return
        elif event.type in _PUBLIC_FIELDS:
            shown = {field: event.data.get(field) for field in _PUBLIC_FIELDS[event.type]}
            yield ServerSentEvent(json.dumps(shown), event=event.type, id=event.id)
            if event.type in _STOPPING:
                return


async def _stream(
    ctx: KeyContext,
    deployment: Deployment,
    run: DeploymentRunOut,
    limit: RateLimit,
    after: str = "0",
    *,
    announce: bool = False,
) -> EventSourceResponse:
    async def stream() -> AsyncIterator[ServerSentEvent]:
        if announce:
            yield ServerSentEvent(run.model_dump_json(), event="run.created")
        async for event in _event_stream(ctx, deployment, run, after):
            yield event

    # A stream can stay open for minutes, so give the connection back before it starts.
    await ctx.session.close()
    return EventSourceResponse(
        stream(),
        headers={
            "Cache-Control": "no-store, no-transform",
            "X-Accel-Buffering": "no",
            **limit.headers,
        },
        ping=15,
    )


_RESPONSES: dict[int | str, dict[str, Any]] = {
    202: {
        "model": DeploymentRunOut,
        "description": "The run has not finished. Follow it at the address in Location.",
    },
    409: {"description": "The deployment is paused, or the idempotency key was reused."},
    413: {"description": "The request is too large."},
    429: {"description": "A rate limit or a quota is used up. Retry-After says how long to wait."},
}


@router.post("/invoke", response_model=DeploymentRunOut, responses=_RESPONSES)
async def invoke(
    slug: str,
    body: InvokeIn,
    ctx: InvokeCtx,
    request: Request,
    response: Response,
    idempotency_key: Annotated[str | None, Header(min_length=1, max_length=100)] = None,
) -> Any:
    deployment = await _find_deployment(ctx, slug)
    limit = await _limit_calls(ctx, deployment)
    if deployment.status is DeploymentStatus.PAUSED:
        raise Conflict("This deployment is paused.", code="deployment_paused")
    revision = await live_revision(ctx.session, deployment.id)
    run_id = await submit_run(
        ctx.session,
        AgentRun(
            id=uuid4(),
            organization_id=ctx.org_id,
            project_id=deployment.project_id,
            agent_id=deployment.agent_id,
            agent_version_id=revision.agent_version_id,
            deployment_id=deployment.id,
            deployment_revision_id=revision.id,
            api_key_id=ctx.key.id,
            trace_id=uuid4().hex,
            status=RunStatus.QUEUED,
            input=body.input,
            idempotency_key=idempotency_key,
        ),
    )
    run = await _run_out(ctx, deployment, run_id)
    if body.mode == "stream":
        return await _stream(ctx, deployment, run, limit, announce=True)
    if body.mode == "sync" and run.status not in TERMINAL_STATUSES:
        # Nobody holds a database connection while waiting for a model.
        await ctx.session.close()
        await _wait(run_id, body.wait_seconds)
        run = await _run_out(ctx, deployment, run_id)
    response.headers.update(limit.headers)
    if run.status not in TERMINAL_STATUSES:
        response.status_code = 202
        response.headers["Location"] = f"/api/v1/deployments/{slug}/runs/{run.id}"
    return run


@router.get("/runs/{run_id}")
async def read_run(slug: str, run_id: UUID, ctx: ReadCtx, response: Response) -> DeploymentRunOut:
    limit = await _limit_reads(ctx)
    response.headers.update(limit.headers)
    return await _run_out(ctx, await _find_deployment(ctx, slug), run_id)


@router.get("/runs/{run_id}/events")
async def stream_run(
    slug: str,
    run_id: UUID,
    ctx: ReadCtx,
    last_event_id: Annotated[str, Header(pattern=r"^\d{1,20}(-\d{1,20})?$")] = "0",
) -> EventSourceResponse:
    limit = await _limit_reads(ctx)
    deployment = await _find_deployment(ctx, slug)
    run = await _run_out(ctx, deployment, run_id)
    return await _stream(ctx, deployment, run, limit, last_event_id)
