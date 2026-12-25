"""The public API of deployments, for programs that hold an API key."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import suppress
from typing import Annotated, Any
from uuid import UUID, uuid4

import structlog
from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.routing import APIRoute
from sqlalchemy import Select, select
from sse_starlette import EventSourceResponse, ServerSentEvent
from starlette.types import Message

from agentforge.api.deployment_schemas import DeploymentRunOut, InvocationErrorOut, InvokeIn
from agentforge.api.key_auth import KeyContext, require_scope
from agentforge.core.db import session_scope
from agentforge.core.errors import Conflict, NotFound, PayloadTooLarge, Unprocessable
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
    WorkflowRun,
)
from agentforge.services.deployments import live_revision
from agentforge.services.runs import submit_run
from agentforge.services.workflows import InvalidWorkflow, submit_workflow_run

log = structlog.get_logger()

MAX_BODY_BYTES = 1_000_000
# Separate from the limit for new runs, so that following a run does not use that up.
_READS_PER_MINUTE = 300

# A run that needs a decision by a person can wait for days, so nobody waits for it here.
_WAITING = "approval.requested"
# What a caller may see of a run while it goes on. Tool calls, model calls and the steps of a
# workflow are left out.
_AGENT_EVENTS = {
    "run.started": "run.started",
    "text.delta": "text.delta",
    events.APPROVAL_REQUESTED: _WAITING,
}
_WORKFLOW_EVENTS = {"run.started": "run.started", events.WORKFLOW_WAITING: _WAITING}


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
    model: type[AgentRun] | type[WorkflowRun] = WorkflowRun if deployment.workflow_id else AgentRun
    query: Select[Any, int] = (
        select(model, DeploymentRevision.number)
        .join(DeploymentRevision, DeploymentRevision.id == model.deployment_revision_id)
        .where(
            model.id == run_id,
            model.organization_id == ctx.org_id,
            model.deployment_id == deployment.id,
            model.api_key_id == ctx.key.id,
        )
        .execution_options(populate_existing=True)
    )
    row = (await ctx.session.execute(query)).one_or_none()
    if row is None:
        raise NotFound("Run not found.")
    run: AgentRun | WorkflowRun = row[0]
    error = None
    if run.error_code:
        # The message of a workflow names the step that failed.
        message = "The workflow failed." if deployment.workflow_id else run.error_message or ""
        error = InvocationErrorOut(code=run.error_code, message=message)
    return DeploymentRunOut(
        id=run.id,
        deployment=deployment.slug,
        revision=row[1],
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


async def _latest(ctx: KeyContext, deployment: Deployment, run_id: UUID) -> DeploymentRunOut:
    async with session_scope(org_id=ctx.org_id) as session:
        return await _run_out(KeyContext(session, ctx.org_id, ctx.key), deployment, run_id)


def _final_event(run: DeploymentRunOut, event_id: str | None = None) -> ServerSentEvent:
    data: dict[str, Any] = {}
    if run.status is RunStatus.SUCCEEDED:
        data = {"output": run.output}
    elif run.error:
        data = {"error_code": run.error.code, "error_message": run.error.message}
    return ServerSentEvent(json.dumps(data), event=f"run.{run.status}", id=event_id)


async def _event_stream(
    ctx: KeyContext, deployment: Deployment, run: DeploymentRunOut, after: str
) -> AsyncIterator[ServerSentEvent]:
    """Yield what a caller may see, until the run ends or waits for a person."""
    # The events expire some time after the run. Its result does not.
    if run.status in TERMINAL_STATUSES and not await events.read(run.id, after, block_ms=1):
        yield _final_event(run)
        return
    names = _WORKFLOW_EVENTS if deployment.workflow_id else _AGENT_EVENTS
    async for event in events.follow(run.id, after):
        if event is None or event.type in events.TERMINAL_EVENTS:
            current = await _latest(ctx, deployment, run.id)
            if current.status in TERMINAL_STATUSES:
                yield _final_event(current, event.id if event else None)
                return
        elif name := names.get(event.type):
            data = {"text": event.data["text"]} if name == "text.delta" else {}
            yield ServerSentEvent(json.dumps(data), event=name, id=event.id)
            # The decision may have been made since. Then the run goes on, and so does the stream.
            if name == _WAITING:
                current = await _latest(ctx, deployment, run.id)
                if current.status is RunStatus.WAITING_APPROVAL:
                    return


async def _wait(
    ctx: KeyContext, deployment: Deployment, run: DeploymentRunOut, seconds: int
) -> None:
    """Return when the run ends or needs a person, or when the time is up."""
    with suppress(TimeoutError):
        async with asyncio.timeout(seconds):
            async for _ in _event_stream(ctx, deployment, run, "0"):
                pass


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
    409: {
        "description": "The deployment is paused or cannot run, or the idempotency key was reused."
    },
    413: {"description": "The request is too large."},
    429: {"description": "A rate limit or a quota is used up. Retry-After says how long to wait."},
}


async def _submit(
    ctx: KeyContext, deployment: Deployment, body: InvokeIn, idempotency_key: str | None
) -> UUID:
    revision = await live_revision(ctx.session, deployment.id)
    caller = {
        "id": uuid4(),
        "organization_id": ctx.org_id,
        "project_id": deployment.project_id,
        "deployment_id": deployment.id,
        "deployment_revision_id": revision.id,
        "api_key_id": ctx.key.id,
        "trace_id": uuid4().hex,
        "status": RunStatus.QUEUED,
        "idempotency_key": idempotency_key,
    }
    if deployment.workflow_id is None:
        if not isinstance(body.input, str):
            raise Unprocessable(
                "This deployment runs an agent, so the input has to be text.", code="invalid_input"
            )
        agent_run = AgentRun(
            **caller,
            agent_id=deployment.agent_id,
            agent_version_id=revision.agent_version_id,
            input=body.input,
        )
        return await submit_run(ctx.session, agent_run)
    if isinstance(body.input, str):
        raise Unprocessable(
            "This deployment runs a workflow, so the input has to be a JSON object with its "
            "fields.",
            code="invalid_input",
        )
    workflow_run = WorkflowRun(
        **caller,
        workflow_id=deployment.workflow_id,
        workflow_version_id=revision.workflow_version_id,
        input=body.input,
    )
    try:
        return await submit_workflow_run(ctx.session, workflow_run)
    except InvalidWorkflow as error:
        # What is missing is of no use to the caller, and it names parts of the workflow.
        log.warning(
            "deployment_cannot_run", deployment_id=str(deployment.id), problems=error.details
        )
        raise Conflict(
            "This deployment cannot run, because something it uses is not available any more. "
            "Contact its owner.",
            code="deployment_unavailable",
        ) from None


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
    run_id = await _submit(ctx, deployment, body, idempotency_key)
    run = await _run_out(ctx, deployment, run_id)
    if body.mode == "stream":
        return await _stream(ctx, deployment, run, limit, announce=True)
    if body.mode == "sync" and run.status not in TERMINAL_STATUSES:
        # Nobody holds a database connection while waiting for a model.
        await ctx.session.close()
        await _wait(ctx, deployment, run, body.wait_seconds)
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
