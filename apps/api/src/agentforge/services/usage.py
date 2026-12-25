"""Usage metering and the quota check that every new run passes.

Usage is counted per UTC day, in the transaction that records a run or a model call. Limits come
from the plan, which only the operator changes, and from the organization itself. The lower one
applies.
"""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.core.errors import RateLimited
from agentforge.models import (
    AgentRun,
    Organization,
    OrganizationPlan,
    OrganizationQuota,
    Plan,
    RunStatus,
    UsageDay,
    WorkflowRun,
)

ALERT_PERCENT = 80
_CONCURRENCY_RETRY_SECONDS = 5


class LimitName(StrEnum):
    """Each value is also the name of the column that holds the limit."""

    CONCURRENT_RUNS = "max_concurrent_runs"
    DAILY_RUNS = "max_daily_runs"
    MONTHLY_RUNS = "max_monthly_runs"
    MONTHLY_TOKENS = "max_monthly_tokens"
    MONTHLY_COST = "max_monthly_cost_usd"


@dataclass(frozen=True)
class Limit:
    name: LimitName
    used: Decimal
    plan_limit: Decimal | None
    own_limit: Decimal | None
    # None for concurrent runs, which are free again as soon as one ends.
    resets_at: datetime | None

    @property
    def limit(self) -> Decimal | None:
        return min((x for x in (self.plan_limit, self.own_limit) if x is not None), default=None)

    @property
    def reached(self) -> bool:
        return self.limit is not None and self.used >= self.limit

    @property
    def percent(self) -> int | None:
        if self.limit is None:
            return None
        return 100 if self.reached else int(self.used * 100 / self.limit)


@dataclass(frozen=True)
class Period:
    today: datetime
    month: datetime

    @classmethod
    def at(cls, moment: datetime) -> "Period":
        today = moment.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        return cls(today, today.replace(day=1))

    @property
    def day_ends(self) -> datetime:
        return self.today + timedelta(days=1)

    @property
    def month_ends(self) -> datetime:
        return (self.month + timedelta(days=32)).replace(day=1)


class QuotaExceeded(RateLimited):
    code = "quota_exceeded"


def _exceeded(limit: Limit, now: datetime) -> QuotaExceeded:
    amount = f"{limit.limit:,}"
    if limit.resets_at is None:
        message = (
            f"This organization already has {amount} runs in progress, which is its limit. "
            "Try again when one has finished."
        )
        retry_after = _CONCURRENCY_RETRY_SECONDS
    else:
        subject = {
            LimitName.DAILY_RUNS: f"{amount} runs for today",
            LimitName.MONTHLY_RUNS: f"{amount} runs for this month",
            LimitName.MONTHLY_TOKENS: f"{amount} tokens for this month",
            LimitName.MONTHLY_COST: f"budget of ${amount} for this month",
        }[limit.name]
        message = (
            f"This organization has used its {subject}. "
            f"The limit resets on {limit.resets_at:%Y-%m-%d at %H:%M} UTC."
        )
        retry_after = int((limit.resets_at - now).total_seconds()) + 1
    return QuotaExceeded(
        message,
        headers={"Retry-After": str(retry_after)},
        details={"limit": limit.name, "resets_at": limit.resets_at},
    )


async def current_plan(session: AsyncSession, org_id: UUID) -> Plan:
    assigned = select(OrganizationPlan.plan_id).where(OrganizationPlan.organization_id == org_id)
    plan = await session.scalar(
        select(Plan)
        .where(Plan.is_default | Plan.id.in_(assigned))
        # An assigned plan comes before the default one.
        .order_by(Plan.id.in_(assigned).desc())
        .limit(1)
    )
    if plan is None:
        raise RuntimeError("No plan is marked as the default. Set one with scripts/plans.py.")
    return plan


async def current_limits(
    session: AsyncSession, org_id: UUID, plan: Plan, now: datetime
) -> list[Limit]:
    period = Period.at(now)
    own = await session.scalar(
        select(OrganizationQuota).where(OrganizationQuota.organization_id == org_id)
    )
    in_progress = [RunStatus.QUEUED, RunStatus.RUNNING]
    active_agents = await session.scalar(
        select(func.count()).where(
            AgentRun.organization_id == org_id,
            AgentRun.status.in_(in_progress),
            # The workflow run it belongs to is counted.
            AgentRun.node_execution_id.is_(None),
        )
    )
    active_workflows = await session.scalar(
        select(func.count()).where(
            WorkflowRun.organization_id == org_id, WorkflowRun.status.in_(in_progress)
        )
    )
    # Counted by a function, because everyone can only see their own conversations.
    active_assistants = await session.scalar(select(func.active_assistant_runs()))
    today, runs, tokens, cost = (
        await session.execute(
            select(
                func.coalesce(
                    func.sum(UsageDay.runs).filter(UsageDay.day == period.today.date()), 0
                ),
                func.coalesce(func.sum(UsageDay.runs), 0),
                func.coalesce(func.sum(UsageDay.input_tokens + UsageDay.output_tokens), 0),
                func.coalesce(func.sum(UsageDay.cost_usd), 0),
            ).where(UsageDay.organization_id == org_id, UsageDay.day >= period.month.date())
        )
    ).one()
    measured: list[tuple[LimitName, Any, datetime | None]] = [
        (
            LimitName.CONCURRENT_RUNS,
            (active_agents or 0) + (active_workflows or 0) + (active_assistants or 0),
            None,
        ),
        (LimitName.DAILY_RUNS, today, period.day_ends),
        (LimitName.MONTHLY_RUNS, runs, period.month_ends),
        (LimitName.MONTHLY_TOKENS, tokens, period.month_ends),
        (LimitName.MONTHLY_COST, cost, period.month_ends),
    ]

    def value(source: Plan | OrganizationQuota | None, name: LimitName) -> Decimal | None:
        limit = getattr(source, name, None)
        return None if limit is None else Decimal(limit)

    return [
        Limit(name, Decimal(used), value(plan, name), value(own, name), resets_at)
        for name, used, resets_at in measured
    ]


async def _add(session: AsyncSession, org_id: UUID, now: datetime, **amounts: Any) -> None:
    row = insert(UsageDay).values(
        id=uuid4(), organization_id=org_id, day=now.astimezone(UTC).date(), **amounts
    )
    await session.execute(
        row.on_conflict_do_update(
            index_elements=[UsageDay.organization_id, UsageDay.day],
            set_={name: getattr(UsageDay, name) + row.excluded[name] for name in amounts},
        )
    )


async def lock_usage(session: AsyncSession, org_id: UUID) -> None:
    """Let one transaction at a time start runs for an organization, until it ends."""
    await session.execute(
        select(Organization.id).where(Organization.id == org_id).with_for_update(key_share=True)
    )


async def _check_limits(
    session: AsyncSession, org_id: UUID, now: datetime, names: Collection[LimitName]
) -> None:
    plan = await current_plan(session, org_id)
    for limit in await current_limits(session, org_id, plan, now):
        if limit.reached and limit.name in names:
            raise _exceeded(limit, now)


async def admit_run(session: AsyncSession, org_id: UUID) -> None:
    """Count one more run, or raise QuotaExceeded. The caller must hold lock_usage()."""
    now = datetime.now(UTC)
    await _check_limits(session, org_id, now, LimitName)
    await _add(session, org_id, now, runs=1)


async def admit_continued_run(session: AsyncSession, org_id: UUID, *, in_progress: bool) -> None:
    """Check the limits for a run that continues. It was counted when it started.

    A run that is still in progress already has its place among the concurrent ones. The caller must
    hold lock_usage().
    """
    names = {LimitName.MONTHLY_TOKENS, LimitName.MONTHLY_COST}
    if not in_progress:
        names.add(LimitName.CONCURRENT_RUNS)
    await _check_limits(session, org_id, datetime.now(UTC), names)


async def record_model_usage(
    session: AsyncSession,
    org_id: UUID,
    *,
    input_tokens: int,
    output_tokens: int,
    cost: Decimal | None,
    unpriced: bool,
) -> None:
    """Count one call to a model, in the transaction that stores its record."""
    await _add(
        session,
        org_id,
        datetime.now(UTC),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=cost or Decimal(0),
        unpriced_calls=int(unpriced),
    )
