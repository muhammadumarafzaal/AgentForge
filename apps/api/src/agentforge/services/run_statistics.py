"""Where runs fail, wait and spend: figures for one period, limited to what the caller may see."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import InstrumentedAttribute

from agentforge.api.deps import OrgContext
from agentforge.gateway.types import ProviderKind
from agentforge.models import (
    TERMINAL_STATUSES,
    Agent,
    AgentRun,
    CallStatus,
    ModelInvocation,
    Project,
    RunStatus,
    ToolExecution,
)
from agentforge.services.access import visible_projects

_MAX_ROWS = 20


@dataclass(frozen=True)
class AgentFigures:
    agent_id: UUID
    agent_name: str
    runs: int
    failed: int
    mock_runs: int
    # Of runs that ended, with their waiting time for approvals. None without any.
    median_ms: int | None
    p95_ms: int | None
    tokens: int
    known_cost_usd: Decimal
    # Ended runs whose cost is unknown because a model has no price.
    unpriced_runs: int


@dataclass(frozen=True)
class FailureCount:
    agent_name: str
    error_code: str | None
    runs: int
    latest: datetime


@dataclass(frozen=True)
class ModelFigures:
    provider_kind: ProviderKind
    model: str
    calls: int
    failed: int
    median_ms: int
    p95_ms: int
    known_cost_usd: Decimal


@dataclass(frozen=True)
class ToolFigures:
    tool_name: str
    calls: int
    failed: int
    median_ms: int
    p95_ms: int


@dataclass(frozen=True)
class RunStatistics:
    since: datetime
    agents: list[AgentFigures]
    failures: list[FailureCount]
    models: list[ModelFigures]
    tools: list[ToolFigures]


def _percentile(
    share: float, value: ColumnElement[Any] | InstrumentedAttribute[int]
) -> ColumnElement[Any]:
    return func.percentile_cont(share).within_group(value)


def _rounded(value: float | None) -> int | None:
    return None if value is None else round(value)


async def run_statistics(
    ctx: OrgContext, *, days: int, project_id: UUID | None = None, agent_id: UUID | None = None
) -> RunStatistics:
    """Runs of experiments are left out, as they are in the overview."""
    since = datetime.now(UTC) - timedelta(days=days)
    scope = [
        AgentRun.organization_id == ctx.org_id,
        AgentRun.project_id.in_(visible_projects(ctx).with_only_columns(Project.id)),
        AgentRun.experiment_id.is_(None),
        AgentRun.created_at >= since,
    ]
    if project_id:
        scope.append(AgentRun.project_id == project_id)
    if agent_id:
        scope.append(AgentRun.agent_id == agent_id)

    count = func.count()
    ended = AgentRun.status.in_(TERMINAL_STATUSES)
    duration = func.extract("epoch", AgentRun.finished_at - AgentRun.started_at) * 1000
    agents = await ctx.session.execute(
        select(
            Agent.id,
            Agent.name,
            count,
            count.filter(AgentRun.status == RunStatus.FAILED),
            count.filter(AgentRun.is_mock),
            _percentile(0.5, duration),
            _percentile(0.95, duration),
            func.sum(AgentRun.input_tokens + AgentRun.output_tokens),
            func.coalesce(func.sum(AgentRun.cost_usd), 0),
            count.filter(AgentRun.cost_usd.is_(None), ended),
        )
        .join(Agent, Agent.id == AgentRun.agent_id)
        .where(*scope)
        .group_by(Agent.id)
        .order_by(count.desc(), Agent.name)
        .limit(_MAX_ROWS)
    )
    failures = await ctx.session.execute(
        select(Agent.name, AgentRun.error_code, count, func.max(AgentRun.created_at))
        .join(Agent, Agent.id == AgentRun.agent_id)
        .where(*scope, AgentRun.status == RunStatus.FAILED)
        .group_by(Agent.id, AgentRun.error_code)
        .order_by(count.desc(), Agent.name)
        .limit(_MAX_ROWS)
    )
    models = await ctx.session.execute(
        select(
            ModelInvocation.provider_kind,
            ModelInvocation.model,
            count,
            count.filter(ModelInvocation.status == CallStatus.FAILED),
            _percentile(0.5, ModelInvocation.latency_ms),
            _percentile(0.95, ModelInvocation.latency_ms),
            func.coalesce(func.sum(ModelInvocation.cost_usd), 0),
        )
        .join(AgentRun, AgentRun.id == ModelInvocation.run_id)
        .where(*scope)
        .group_by(ModelInvocation.provider_kind, ModelInvocation.model)
        .order_by(count.desc(), ModelInvocation.model)
        .limit(_MAX_ROWS)
    )
    tools = await ctx.session.execute(
        select(
            ToolExecution.tool_name,
            count,
            count.filter(ToolExecution.status == CallStatus.FAILED),
            _percentile(0.5, ToolExecution.latency_ms),
            _percentile(0.95, ToolExecution.latency_ms),
        )
        .join(AgentRun, AgentRun.id == ToolExecution.run_id)
        .where(*scope)
        .group_by(ToolExecution.tool_name)
        .order_by(count.desc(), ToolExecution.tool_name)
        .limit(_MAX_ROWS)
    )
    return RunStatistics(
        since,
        [
            AgentFigures(
                *row[:5], _rounded(row[5]), _rounded(row[6]), row[7], Decimal(row[8]), row[9]
            )
            for row in agents
        ],
        [FailureCount(*row) for row in failures],
        [ModelFigures(*row[:4], round(row[4]), round(row[5]), Decimal(row[6])) for row in models],
        [ToolFigures(*row[:3], round(row[3]), round(row[4])) for row in tools],
    )
