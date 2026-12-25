import json
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy import Select

from agentforge.api.deps import OrgContext, require
from agentforge.api.observability_schemas import (
    AnalyticsDayOut,
    AnalyticsGroupOut,
    AnalyticsOut,
    AnalyticsTotalsOut,
    ErrorGroupOut,
    RetentionIn,
    RetentionOut,
    SpanDetailOut,
    SpanOut,
    TraceNamesOut,
    TraceOut,
    TracePageOut,
    TraceSummaryOut,
)
from agentforge.api.routes.overview import TimeZoneName
from agentforge.core.errors import NotFound, Unprocessable
from agentforge.core.logging import redact
from agentforge.core.permissions import Permission
from agentforge.execution.spans import span_id
from agentforge.models import AgentRun, Organization, Project, SpanKind
from agentforge.services import analytics
from agentforge.services.access import visible_projects
from agentforge.services.audit import record_audit
from agentforge.services.trace_search import (
    Cursor,
    FoundTrace,
    TraceFilter,
    find_trace,
    search_traces,
)
from agentforge.services.traces import Payload, Trace, TraceSpan, load_payload, load_trace

router = APIRouter(prefix="/observability", tags=["observability"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]
ManageCtx = Annotated[OrgContext, Depends(require(Permission.ORG_MANAGE))]

TraceId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]
SpanId = Annotated[str, Path(pattern=r"^[0-9a-f]{16}$")]
Days = Annotated[int, Query(ge=1, le=90)]

_PREVIEW = 200
_NAME_DAYS = 90


class TraceQuery(TraceFilter):
    cursor: Annotated[str | None, Query(max_length=200)] = None
    limit: Annotated[int, Query(ge=1, le=100)] = 25


def _projects(ctx: OrgContext) -> Select[UUID]:
    return visible_projects(ctx).with_only_columns(Project.id)


def _summary(found: FoundTrace) -> TraceSummaryOut:
    run = found.run
    by_agent = isinstance(run, AgentRun)
    text = run.input if isinstance(run, AgentRun) else json.dumps(run.input, ensure_ascii=False)
    return TraceSummaryOut(
        trace_id=run.trace_id,
        kind="agent" if by_agent else "workflow",
        run_id=run.id,
        project_id=run.project_id,
        resource_id=run.agent_id if isinstance(run, AgentRun) else run.workflow_id,
        name=found.name,
        version_id=(run.agent_version_id if isinstance(run, AgentRun) else run.workflow_version_id),
        version=found.version,
        status=run.status,
        is_mock=run.is_mock,
        input_preview=redact(text)[:_PREVIEW],
        error_code=run.error_code,
        error_message=None if found.hidden else run.error_message,
        output_hidden=found.hidden,
        experiment_id=run.experiment_id if isinstance(run, AgentRun) else None,
        duration_ms=None if found.duration_ms is None else round(found.duration_ms),
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        cost_usd=run.cost_usd,
        created_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )


def _span(span: TraceSpan, *, hidden: bool) -> SpanOut:
    return SpanOut(
        id=span.id,
        parent_id=span_id(span.parent_id) if span.depth and span.parent_id else None,
        depth=span.depth,
        kind=span.kind,
        name=span.name,
        status=span.status,
        started_at=span.started_at,
        ended_at=span.ended_at,
        error_code=span.error_code,
        error_message=None if hidden else span.error_message,
        input_tokens=span.input_tokens,
        output_tokens=span.output_tokens,
        cost_usd=span.cost_usd,
        cost_unknown=span.cost_unknown,
        attributes=span.attributes,
        agent_run_id=span.agent_run_id,
        approval_id=span.approval_id,
    )


async def _load(ctx: OrgContext, trace_id: str) -> tuple[FoundTrace, Trace]:
    found = await find_trace(
        ctx.session, trace_id, org_id=ctx.org_id, viewer_id=ctx.user.id, projects=_projects(ctx)
    )
    if found is None:
        raise NotFound("Trace not found.")
    return found, await load_trace(ctx.session, found.run)


@router.get("/traces")
async def list_traces(ctx: ReadCtx, query: Annotated[TraceQuery, Query()]) -> TracePageOut:
    """Search traces, newest first. Text is searched only in what the caller may read."""
    try:
        after = Cursor.decode(query.cursor) if query.cursor else None
    except ValueError:
        raise Unprocessable("This page does not exist.", code="invalid_cursor") from None
    traces, following = await search_traces(
        ctx.session,
        query,
        org_id=ctx.org_id,
        viewer_id=ctx.user.id,
        projects=_projects(ctx),
        after=after,
        limit=query.limit,
    )
    return TracePageOut(
        items=[_summary(trace) for trace in traces],
        next_cursor=following.encode() if following else None,
    )


@router.get("/traces/{trace_id}")
async def read_trace(trace_id: TraceId, ctx: ReadCtx) -> TraceOut:
    """A run with everything it did. The id of an agent run inside a workflow leads to the trace of
    the workflow run."""
    found, trace = await _load(ctx, trace_id)
    return TraceOut(
        **_summary(found).model_dump(),
        spans=[_span(span, hidden=found.hidden) for span in trace.spans],
        truncated=trace.truncated,
    )


@router.get("/traces/{trace_id}/spans/{span_id}")
async def read_span(trace_id: TraceId, span_id: SpanId, ctx: ReadCtx) -> SpanDetailOut:
    found, trace = await _load(ctx, trace_id)
    span = next((span for span in trace.spans if span.id == span_id), None)
    if span is None:
        raise NotFound("Span not found.")
    # What started the run was typed by a person. Everything after that is what the run produced.
    if not found.hidden or (span.kind in (SpanKind.AGENT, SpanKind.WORKFLOW) and span.depth == 0):
        payload = await load_payload(ctx.session, ctx.org_id, ctx.user.id, span)
    else:
        payload = Payload()
    return SpanDetailOut(
        **_span(span, hidden=found.hidden).model_dump(),
        input=payload.input,
        output=None if found.hidden else payload.output,
        content_hidden=found.hidden,
    )


def _window(
    ctx: OrgContext, now: datetime, days: int, timezone: str, project_id: UUID | None, **filters
) -> analytics.Window:
    projects = _projects(ctx)
    if project_id:
        projects = projects.where(Project.id == project_id)
    return analytics.Window.last_days(
        days,
        timezone,
        now,
        org_id=ctx.org_id,
        viewer_id=ctx.user.id,
        projects=projects,
        **filters,
    )


@router.get("/analytics")
async def read_analytics(
    ctx: ReadCtx,
    days: Days = 7,
    timezone: TimeZoneName = "UTC",
    project_id: UUID | None = None,
    mock: bool | None = None,
) -> AnalyticsOut:
    now = datetime.now(UTC)
    window = _window(ctx, now, days, timezone, project_id, mock=mock)
    today = now.astimezone(ZoneInfo(timezone)).date()
    totals, daily = await analytics.daily(ctx.session, window, today)

    def groups(found: list[analytics.Group]) -> list[AnalyticsGroupOut]:
        return [AnalyticsGroupOut.model_validate(group) for group in found]

    return AnalyticsOut(
        totals=AnalyticsTotalsOut.model_validate(totals),
        daily=[AnalyticsDayOut.model_validate(day) for day in daily],
        agents=groups(await analytics.by_agent(ctx.session, window)),
        workflows=groups(await analytics.by_workflow(ctx.session, window)),
        models=groups(await analytics.by_model(ctx.session, window)),
        tools=groups(await analytics.by_tool(ctx.session, window)),
    )


@router.get("/errors")
async def list_errors(
    ctx: ReadCtx,
    days: Days = 7,
    timezone: TimeZoneName = "UTC",
    project_id: UUID | None = None,
    mock: bool | None = None,
) -> list[ErrorGroupOut]:
    """The most frequent problems. Messages of runs that are hidden from the caller are left out."""
    window = _window(ctx, datetime.now(UTC), days, timezone, project_id, mock=mock)
    return [
        ErrorGroupOut.model_validate(group)
        for group in await analytics.top_errors(ctx.session, window)
    ]


@router.get("/names")
async def list_names(ctx: ReadCtx) -> TraceNamesOut:
    window = _window(ctx, datetime.now(UTC), _NAME_DAYS, "UTC", None)
    models, tools = await analytics.used_names(ctx.session, window)
    return TraceNamesOut(models=models, tools=tools)


@router.get("/retention")
async def read_retention(ctx: ReadCtx) -> RetentionOut:
    organization = await ctx.session.get_one(Organization, ctx.org_id)
    return RetentionOut(days=organization.run_retention_days)


@router.put("/retention")
async def set_retention(body: RetentionIn, ctx: ManageCtx) -> RetentionOut:
    """Choose how long finished runs are kept. A worker deletes older ones within the hour, except
    the runs of experiments, which belong to their experiment."""
    organization = await ctx.session.get_one(Organization, ctx.org_id)
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action="retention.updated",
        resource_type="organization",
        resource_id=ctx.org_id,
        previous_days=organization.run_retention_days,
        days=body.days,
    )
    organization.run_retention_days = body.days
    await ctx.session.commit()
    return RetentionOut(days=body.days)
