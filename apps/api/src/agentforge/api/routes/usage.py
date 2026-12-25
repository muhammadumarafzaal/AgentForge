from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from agentforge.api.deps import OrgContext, require
from agentforge.api.usage_schemas import (
    AgentUsageOut,
    LimitOut,
    OwnLimitsIn,
    PlanOut,
    UsageDayOut,
    UsageOut,
)
from agentforge.core.errors import Unprocessable
from agentforge.core.permissions import Permission
from agentforge.models import (
    TERMINAL_STATUSES,
    Agent,
    AgentRun,
    OrganizationQuota,
    Project,
    UsageDay,
)
from agentforge.services.access import visible_projects
from agentforge.services.audit import record_audit
from agentforge.services.usage import (
    ALERT_PERCENT,
    Limit,
    LimitName,
    Period,
    current_limits,
    current_plan,
)

router = APIRouter(prefix="/usage", tags=["usage"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]
ManageCtx = Annotated[OrgContext, Depends(require(Permission.ORG_MANAGE))]

_TOP_AGENTS = 10


def _limit_out(limit: Limit) -> LimitOut:
    return LimitOut(
        name=limit.name,
        used=limit.used,
        limit=limit.limit,
        plan_limit=limit.plan_limit,
        own_limit=limit.own_limit,
        percent=limit.percent,
        resets_at=limit.resets_at,
    )


async def _agents(ctx: OrgContext, since: datetime) -> list[AgentUsageOut]:
    runs = func.count(AgentRun.id)
    rows = await ctx.session.execute(
        select(
            Agent.id,
            Agent.name,
            runs,
            runs.filter(AgentRun.is_mock),
            func.sum(AgentRun.input_tokens + AgentRun.output_tokens),
            func.coalesce(func.sum(AgentRun.cost_usd), 0),
            runs.filter(AgentRun.cost_usd.is_(None), AgentRun.status.in_(TERMINAL_STATUSES)),
        )
        .join(Agent, Agent.id == AgentRun.agent_id)
        .where(
            AgentRun.organization_id == ctx.org_id,
            AgentRun.created_at >= since,
            AgentRun.project_id.in_(visible_projects(ctx).with_only_columns(Project.id)),
        )
        .group_by(Agent.id, Agent.name)
        .order_by(runs.desc(), Agent.name)
        .limit(_TOP_AGENTS)
    )
    return [
        AgentUsageOut(
            agent_id=row[0],
            agent_name=row[1],
            runs=row[2],
            mock_runs=row[3],
            tokens=row[4],
            cost_usd=row[5],
            unpriced_runs=row[6],
        )
        for row in rows
    ]


async def _usage(ctx: OrgContext) -> UsageOut:
    now = datetime.now(UTC)
    period = Period.at(now)
    plan = await current_plan(ctx.session, ctx.org_id)
    days = {
        row.day: row
        for row in await ctx.session.scalars(
            select(UsageDay).where(
                UsageDay.organization_id == ctx.org_id, UsageDay.day >= period.month.date()
            )
        )
    }
    daily = []
    for offset in range((period.today - period.month).days + 1):
        day = (period.month + timedelta(days=offset)).date()
        used = days.get(day)
        daily.append(
            UsageDayOut(
                day=day,
                runs=used.runs if used else 0,
                tokens=used.input_tokens + used.output_tokens if used else 0,
                cost_usd=used.cost_usd if used else Decimal(0),
            )
        )
    return UsageOut(
        plan=PlanOut(key=plan.key, name=plan.name),
        month_start=period.month,
        month_ends=period.month_ends,
        limits=[
            _limit_out(limit) for limit in await current_limits(ctx.session, ctx.org_id, plan, now)
        ],
        unpriced_calls=sum(row.unpriced_calls for row in days.values()),
        daily=daily,
        agents=await _agents(ctx, period.month),
    )


@router.get("")
async def read_usage(ctx: ReadCtx) -> UsageOut:
    return await _usage(ctx)


@router.get("/alerts")
async def list_alerts(ctx: ReadCtx) -> list[LimitOut]:
    """Limits that are at least 80 percent used, for a notice on every page.

    Concurrent runs are left out: that limit is often reached and free again a moment later.
    """
    plan = await current_plan(ctx.session, ctx.org_id)
    limits = await current_limits(ctx.session, ctx.org_id, plan, datetime.now(UTC))
    return [
        _limit_out(limit)
        for limit in limits
        if limit.name is not LimitName.CONCURRENT_RUNS
        and limit.percent is not None
        and limit.percent >= ALERT_PERCENT
    ]


@router.put("/limits")
async def set_own_limits(body: OwnLimitsIn, ctx: ManageCtx) -> UsageOut:
    limits = body.model_dump()
    plan = await current_plan(ctx.session, ctx.org_id)
    for name, value in limits.items():
        allowed = getattr(plan, name)
        if value is not None and allowed is not None and value > allowed:
            raise Unprocessable(
                f"The {plan.name} plan allows at most {allowed:,}.", code="above_plan"
            )
    await ctx.session.execute(
        insert(OrganizationQuota)
        .values(id=uuid4(), organization_id=ctx.org_id, **limits)
        .on_conflict_do_update(
            index_elements=[OrganizationQuota.organization_id],
            set_=limits | {"updated_at": func.now()},
        )
    )
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action="limits.updated",
        resource_type="organization",
        resource_id=ctx.org_id,
        **{name: None if value is None else str(value) for name, value in limits.items()},
    )
    await ctx.session.commit()
    return await _usage(ctx)
