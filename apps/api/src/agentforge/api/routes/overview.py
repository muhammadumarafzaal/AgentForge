from datetime import datetime, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query
from pydantic import AfterValidator
from sqlalchemy import func, select

from agentforge.api.deps import OrgContext, require
from agentforge.api.routes.runs import summary, visible_runs
from agentforge.api.schemas import DailyUsageOut, OverviewOut
from agentforge.core.permissions import Permission
from agentforge.models import Agent, AgentRun, Project, RunStatus
from agentforge.services.access import visible_projects

router = APIRouter(prefix="/overview", tags=["overview"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]


def _known_timezone(name: str) -> str:
    try:
        ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        raise ValueError("Unknown time zone") from None
    return name


TimeZoneName = Annotated[
    str,
    AfterValidator(_known_timezone),
    Query(max_length=64, description="IANA time zone that decides where each day starts."),
]


@router.get("")
async def overview(
    ctx: ReadCtx,
    days: Annotated[int, Query(ge=1, le=90)] = 7,
    timezone: TimeZoneName = "UTC",
) -> OverviewOut:
    zone = ZoneInfo(timezone)
    today = datetime.now(zone).date()
    first_day = today - timedelta(days=days - 1)
    since = datetime(first_day.year, first_day.month, first_day.day, tzinfo=zone)

    active = visible_projects(ctx).where(Project.archived_at.is_(None))
    active_ids = active.with_only_columns(Project.id)
    projects = await ctx.session.scalar(select(func.count()).select_from(active_ids.subquery()))
    agents = await ctx.session.scalar(
        select(func.count()).where(
            Agent.organization_id == ctx.org_id,
            Agent.project_id.in_(active_ids),
            Agent.archived_at.is_(None),
        )
    )

    window = (
        AgentRun.organization_id == ctx.org_id,
        AgentRun.project_id.in_(visible_projects(ctx).with_only_columns(Project.id)),
        AgentRun.created_at >= since,
        AgentRun.experiment_id.is_(None),
    )
    succeeded = func.count().filter(AgentRun.status == RunStatus.SUCCEEDED)
    failed = func.count().filter(AgentRun.status == RunStatus.FAILED)
    duration = func.extract("epoch", AgentRun.finished_at - AgentRun.started_at) * 1000
    totals = (
        await ctx.session.execute(
            select(
                func.count(),
                succeeded,
                failed,
                func.coalesce(func.sum(AgentRun.input_tokens), 0),
                func.coalesce(func.sum(AgentRun.output_tokens), 0),
                func.coalesce(func.sum(AgentRun.cost_usd), 0),
                func.count().filter(
                    AgentRun.cost_usd.is_(None), AgentRun.status == RunStatus.SUCCEEDED
                ),
                func.avg(duration).filter(AgentRun.status == RunStatus.SUCCEEDED),
            ).where(*window)
        )
    ).one()

    day = func.date(func.timezone(timezone, AgentRun.created_at))
    by_day = {
        row[0]: row
        for row in await ctx.session.execute(
            select(day, succeeded, failed, func.sum(AgentRun.input_tokens + AgentRun.output_tokens))
            .where(*window)
            .group_by(day)
        )
    }
    daily = []
    for offset in range(days):
        date = first_day + timedelta(days=offset)
        _, ok, bad, tokens = by_day.get(date, (date, 0, 0, 0))
        daily.append(DailyUsageOut(day=date, succeeded=ok, failed=bad, tokens=tokens))

    recent = (
        visible_runs(ctx)
        .where(AgentRun.experiment_id.is_(None))
        .order_by(AgentRun.created_at.desc(), AgentRun.id)
        .limit(6)
    )
    return OverviewOut(
        days=days,
        projects=projects or 0,
        agents=agents or 0,
        runs=totals[0],
        succeeded=totals[1],
        failed=totals[2],
        input_tokens=totals[3],
        output_tokens=totals[4],
        cost_usd=totals[5],
        unpriced_runs=totals[6],
        average_duration_ms=round(totals[7]) if totals[7] is not None else None,
        daily=daily,
        recent_runs=[summary(row) for row in await ctx.session.execute(recent)],
        recent_failures=[
            summary(row)
            for row in await ctx.session.execute(recent.where(AgentRun.status == RunStatus.FAILED))
        ],
    )
