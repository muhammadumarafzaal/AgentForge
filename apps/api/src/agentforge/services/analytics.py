"""Statistics about runs, in projects that the viewer can see.

They agree with the metering in services/usage.py: a run counts when it was created, an agent run
inside a workflow is part of that one, and tokens and cost count when a model was called. Three
things differ on purpose. Runs of experiments say nothing about the agents in use, so they appear
only under usage, which counts what the organization consumes. So do calls outside of runs, such as
indexing a document or a judge that rates an answer. Runs that were deleted no longer appear here.
Durations leave out the time a run waited for people.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import (
    ColumnElement,
    Float,
    Select,
    Subquery,
    Text,
    and_,
    case,
    cast,
    func,
    literal,
    or_,
    select,
    tuple_,
    union_all,
)
from sqlalchemy.dialects.postgresql import ARRAY, aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.gateway.types import ProviderKind
from agentforge.models import (
    TERMINAL_STATUSES,
    Agent,
    AgentRun,
    CallStatus,
    EmbeddingInvocation,
    ModelInvocation,
    NodeExecution,
    NodeStatus,
    RunStatus,
    Span,
    SpanKind,
    ToolExecution,
    Workflow,
    WorkflowRun,
)
from agentforge.services.run_measures import (
    agent_duration_ms,
    step_duration_ms,
    step_tool_name,
    tool_steps,
    workflow_duration_ms,
)
from agentforge.services.run_privacy import output_hidden, workflow_output_hidden

_TOP = 20
_TOP_ERRORS = 50
_MAX_NAMES = 200
_PERCENTILES = (0.5, 0.95, 0.99)
_FINISHED = (RunStatus.SUCCEEDED, RunStatus.FAILED)
# Also true where a query joins no agent run.
_NO_EXPERIMENT = AgentRun.experiment_id.is_(None)


@dataclass(frozen=True)
class Window:
    org_id: UUID
    viewer_id: UUID
    # The projects the viewer can see.
    projects: Select[UUID]
    since: datetime
    timezone: str
    # True for runs and calls that used the mock provider only, False for real ones, None for both.
    mock: bool | None = None

    @classmethod
    def last_days(cls, days: int, timezone: str, now: datetime, **values: Any) -> "Window":
        """Whole days in the viewer's time zone, up to and including today."""
        zone = ZoneInfo(timezone)
        first = now.astimezone(zone).date() - timedelta(days=days - 1)
        since = datetime(first.year, first.month, first.day, tzinfo=zone)
        return cls(since=since, timezone=timezone, **values)

    def day(self, moment: ColumnElement[Any]) -> ColumnElement[date]:
        return func.date(func.timezone(self.timezone, moment))


@dataclass(frozen=True)
class Latency:
    """Percentiles in milliseconds. None when nothing has finished."""

    p50_ms: float | None
    p95_ms: float | None
    p99_ms: float | None


@dataclass(frozen=True)
class Spend:
    input_tokens: int
    output_tokens: int
    # The sum of all known costs, and how many calls or runs have none.
    cost_usd: Decimal
    unpriced: int


@dataclass(frozen=True)
class Day:
    day: date
    succeeded: int
    failed: int
    # Cancelled runs, and those that have not ended.
    other: int
    latency: Latency
    spend: Spend


@dataclass(frozen=True)
class Group:
    """Runs of one agent or workflow, or calls to one model or tool."""

    id: UUID | None
    name: str
    provider: ProviderKind | None
    count: int
    succeeded: int
    failed: int
    latency: Latency
    spend: Spend | None


@dataclass(frozen=True)
class Totals:
    succeeded: int
    failed: int
    other: int
    latency: Latency
    spend: Spend
    # Spans that could not be recorded, so some traces are incomplete.
    lost_spans: int


@dataclass(frozen=True)
class ErrorGroup:
    source: str
    code: str | None
    # With names, numbers and ids replaced. None for runs that are hidden from the viewer.
    message: str | None
    count: int
    last_seen_at: datetime
    # The latest trace with this error.
    trace_id: str


def _percentiles(duration: ColumnElement[Any]) -> ColumnElement[list[float | None]]:
    fractions = literal(list(_PERCENTILES), ARRAY(Float))
    return func.percentile_cont(fractions).within_group(duration)


def _latency(percentiles: list[float | None] | None) -> Latency:
    return Latency(*(percentiles or (None, None, None)))


def _runs(window: Window) -> Subquery:
    """One row per run that a person, an API key or a job started."""

    def of(
        model: type[AgentRun | WorkflowRun], duration: ColumnElement[Any], *where: Any
    ) -> Select[*tuple[Any, ...]]:
        # A cancelled run says nothing about how long the work takes.
        measured = case((model.status.in_(_FINISHED), duration))
        query = select(model.created_at, model.status, measured.label("duration")).where(
            model.organization_id == window.org_id,
            model.project_id.in_(window.projects),
            model.created_at >= window.since,
            *where,
        )
        return query if window.mock is None else query.where(model.is_mock.is_(window.mock))

    return union_all(
        of(AgentRun, agent_duration_ms(), AgentRun.node_execution_id.is_(None), _NO_EXPERIMENT),
        of(WorkflowRun, workflow_duration_ms()),
    ).subquery()


def _of_runs(
    query: Select[*tuple[Any, ...]],
    model: type[ModelInvocation | EmbeddingInvocation | Span],
    window: Window,
) -> Select[*tuple[Any, ...]]:
    """Limit records to runs the viewer can see, and join the run or the step that caused them."""
    return (
        query.outerjoin(AgentRun, AgentRun.id == model.run_id)
        .outerjoin(NodeExecution, NodeExecution.id == model.node_execution_id)
        .outerjoin(WorkflowRun, WorkflowRun.id == NodeExecution.run_id)
        .where(
            model.organization_id == window.org_id,
            model.created_at >= window.since,
            # Unknown, and so left out, for calls that no run made.
            func.coalesce(AgentRun.project_id, WorkflowRun.project_id).in_(window.projects),
            _NO_EXPERIMENT,
        )
    )


def _model_calls(window: Window) -> Subquery:
    def of(
        model: type[ModelInvocation | EmbeddingInvocation], output_tokens: ColumnElement[Any]
    ) -> Select[*tuple[Any, ...]]:
        failed = model.status == CallStatus.FAILED
        input_tokens = func.coalesce(model.input_tokens, 0)
        query = select(
            model.created_at,
            model.provider_kind.label("provider"),
            model.model.label("name"),
            failed.label("failed"),
            cast(model.latency_ms, Float).label("duration"),
            input_tokens.label("input_tokens"),
            output_tokens.label("output_tokens"),
            model.cost_usd,
            # As in services/usage.py: a failed call without tokens cost nothing.
            and_(model.cost_usd.is_(None), or_(~failed, input_tokens + output_tokens > 0)).label(
                "unpriced"
            ),
        ).select_from(model)
        query = _of_runs(query, model, window)
        if window.mock is None:
            return query
        is_mock = model.provider_kind == ProviderKind.MOCK
        return query.where(is_mock if window.mock else ~is_mock)

    return union_all(
        of(ModelInvocation, ModelInvocation.output_tokens.expression),
        of(EmbeddingInvocation, literal(0)),
    ).subquery()


def _tool_calls(window: Window) -> Subquery:
    """Calls by agents, calls by workflow steps, and calls that were cut off."""
    in_agent_run = (
        AgentRun.project_id.in_(window.projects),
        _NO_EXPERIMENT,
        *([] if window.mock is None else [AgentRun.is_mock.is_(window.mock)]),
    )
    in_workflow_run = (
        WorkflowRun.project_id.in_(window.projects),
        *([] if window.mock is None else [WorkflowRun.is_mock.is_(window.mock)]),
    )
    by_agent = (
        select(
            ToolExecution.tool_name.label("name"),
            (ToolExecution.status == CallStatus.FAILED).label("failed"),
            cast(ToolExecution.latency_ms, Float).label("duration"),
        )
        .join(AgentRun, AgentRun.id == ToolExecution.run_id)
        .where(
            ToolExecution.organization_id == window.org_id,
            ToolExecution.created_at >= window.since,
            *in_agent_run,
        )
    )
    cut_off = (
        select(Span.name, literal(True), cast(Span.latency_ms, Float))
        .join(AgentRun, AgentRun.id == Span.run_id)
        .where(
            Span.organization_id == window.org_id,
            Span.created_at >= window.since,
            Span.kind == SpanKind.TOOL,
            *in_agent_run,
        )
    )
    ended = [NodeStatus.SUCCEEDED, NodeStatus.FAILED, NodeStatus.INTERRUPTED]
    by_step = (
        tool_steps(
            step_tool_name(), NodeExecution.status != NodeStatus.SUCCEEDED, step_duration_ms()
        )
        .join(WorkflowRun, WorkflowRun.id == NodeExecution.run_id)
        .where(
            NodeExecution.organization_id == window.org_id,
            NodeExecution.created_at >= window.since,
            NodeExecution.status.in_(ended),
            *in_workflow_run,
        )
    )
    return union_all(by_agent, cut_off, by_step).subquery()


async def _with_total(
    session: AsyncSession, day: ColumnElement[date], columns: list[ColumnElement[Any]]
) -> dict[date | None, tuple[Any, ...]]:
    """The columns for each day that has any rows, and under None for all of them together."""
    sets = func.grouping_sets(tuple_(), tuple_(day))
    rows = await session.execute(select(day, *columns).group_by(sets))
    return {row[0]: tuple(row)[1:] for row in rows}


async def daily(session: AsyncSession, window: Window, today: date) -> tuple[Totals, list[Day]]:
    """The whole window, and each of its days."""
    runs, calls = _runs(window).c, _model_calls(window).c
    ended: list[ColumnElement[Any]] = [
        func.count().filter(runs.status == RunStatus.SUCCEEDED),
        func.count().filter(runs.status == RunStatus.FAILED),
        func.count().filter(runs.status.not_in(_FINISHED)),
        _percentiles(runs.duration),
    ]
    spent: list[ColumnElement[Any]] = [
        func.coalesce(func.sum(calls.input_tokens), 0),
        func.coalesce(func.sum(calls.output_tokens), 0),
        func.coalesce(func.sum(calls.cost_usd), 0),
        func.count().filter(calls.unpriced),
    ]
    run_day, call_day = window.day(runs.created_at), window.day(calls.created_at)
    runs_by_day = await _with_total(session, run_day, ended)
    calls_by_day = await _with_total(session, call_day, spent)
    lost = await session.scalar(
        _of_runs(
            select(func.coalesce(func.sum(Span.attributes["count"].as_integer()), 0)).select_from(
                Span
            ),
            Span,
            window,
        ).where(Span.kind == SpanKind.LOST)
    )
    first = window.since.date()
    days = []
    for offset in range((today - first).days + 1):
        day = first + timedelta(days=offset)
        succeeded, failed, other, percentiles = runs_by_day.get(day, (0, 0, 0, None))
        spend = Spend(*calls_by_day.get(day, (0, 0, Decimal(0), 0)))
        days.append(Day(day, succeeded, failed, other, _latency(percentiles), spend))
    succeeded, failed, other, percentiles = runs_by_day[None]
    spend = Spend(*calls_by_day[None])
    return Totals(succeeded, failed, other, _latency(percentiles), spend, lost or 0), days


async def by_agent(session: AsyncSession, window: Window) -> list[Group]:
    """Every run of an agent, also inside workflows."""
    duration = agent_duration_ms()
    return await _by_owner(
        session, window, AgentRun, AgentRun.agent_id, Agent, duration, _NO_EXPERIMENT
    )


async def by_workflow(session: AsyncSession, window: Window) -> list[Group]:
    duration = workflow_duration_ms()
    return await _by_owner(
        session, window, WorkflowRun, WorkflowRun.workflow_id, Workflow, duration
    )


async def _by_owner(
    session: AsyncSession,
    window: Window,
    run: type[AgentRun | WorkflowRun],
    owner_id: Any,
    owner: type[Agent | Workflow],
    duration: ColumnElement[Any],
    *where: ColumnElement[bool],
) -> list[Group]:
    count = func.count(run.id)
    query = (
        select(
            owner.id,
            owner.name,
            count,
            count.filter(run.status == RunStatus.SUCCEEDED),
            count.filter(run.status == RunStatus.FAILED),
            _percentiles(case((run.status.in_(_FINISHED), duration))),
            func.sum(run.input_tokens),
            func.sum(run.output_tokens),
            func.coalesce(func.sum(run.cost_usd), 0),
            count.filter(run.cost_usd.is_(None), run.status.in_(TERMINAL_STATUSES)),
        )
        .join(owner, owner.id == owner_id)
        .where(
            run.organization_id == window.org_id,
            run.project_id.in_(window.projects),
            run.created_at >= window.since,
            *where,
        )
        .group_by(owner.id, owner.name)
        .order_by(count.desc(), owner.name)
        .limit(_TOP)
    )
    if window.mock is not None:
        query = query.where(run.is_mock.is_(window.mock))
    return [
        Group(
            row[0],
            row[1],
            None,
            row[2],
            row[3],
            row[4],
            _latency(row[5]),
            Spend(row[6], row[7], row[8], row[9]),
        )
        for row in await session.execute(query)
    ]


async def by_model(session: AsyncSession, window: Window) -> list[Group]:
    calls = _model_calls(window).c
    count = func.count()
    rows = await session.execute(
        select(
            calls.name,
            calls.provider,
            count,
            count.filter(calls.failed),
            _percentiles(calls.duration),
            func.sum(calls.input_tokens),
            func.sum(calls.output_tokens),
            func.coalesce(func.sum(calls.cost_usd), 0),
            count.filter(calls.unpriced),
        )
        .group_by(calls.name, calls.provider)
        .order_by(count.desc(), calls.name)
        .limit(_TOP)
    )
    return [
        Group(
            None,
            row[0],
            row[1],
            row[2],
            row[2] - row[3],
            row[3],
            _latency(row[4]),
            Spend(*row[5:]),
        )
        for row in rows
    ]


async def by_tool(session: AsyncSession, window: Window) -> list[Group]:
    calls = _tool_calls(window).c
    count = func.count()
    failed = count.filter(calls.failed)
    rows = await session.execute(
        select(calls.name, count, count - failed, failed, _percentiles(calls.duration))
        .group_by(calls.name)
        .order_by(count.desc(), calls.name)
        .limit(_TOP)
    )
    return [Group(None, row[0], None, *row[1:4], _latency(row[4]), None) for row in rows]


async def used_names(session: AsyncSession, window: Window) -> tuple[list[str], list[str]]:
    """The models and the tools that were called, by name."""
    names = []
    for calls in (_model_calls(window).c, _tool_calls(window).c):
        found = select(calls.name).distinct().order_by(calls.name).limit(_MAX_NAMES)
        names.append(list(await session.scalars(found)))
    return names[0], names[1]


def _normalised(message: ColumnElement[Any]) -> ColumnElement[str]:
    """Replace what differs between occurrences of the same problem."""
    for pattern, replacement in (
        (r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", "<id>"),
        (r"https?://\S+", "<url>"),
        (r"'[^']*'|\"[^\"]*\"", "<value>"),
        (r"[0-9]+([.,][0-9]+)*", "<number>"),
    ):
        message = func.regexp_replace(message, pattern, replacement, "g")
    return func.left(message, 300)


async def top_errors(session: AsyncSession, window: Window) -> list[ErrorGroup]:
    """Failed runs, failed calls to models and failed tool calls, the most frequent first.

    One problem can appear as more than one source: a run fails because its model did.
    """
    hidden_agent = output_hidden(window.org_id, window.viewer_id)
    hidden_workflow = workflow_output_hidden(window.org_id, window.viewer_id)

    def mocked(is_mock: ColumnElement[Any]) -> list[ColumnElement[bool]]:
        return [] if window.mock is None else [is_mock if window.mock else ~is_mock]

    def failed_runs(
        run: type[AgentRun | WorkflowRun], hidden: ColumnElement[bool], *where: Any
    ) -> Select[*tuple[Any, ...]]:
        return select(
            literal("run").label("source"),
            run.error_code.label("code"),
            case((~hidden, run.error_message)).label("message"),
            run.created_at,
            run.trace_id,
        ).where(
            run.organization_id == window.org_id,
            run.project_id.in_(window.projects),
            run.created_at >= window.since,
            run.status == RunStatus.FAILED,
            *mocked(run.is_mock.expression),
            *where,
        )

    hidden = case((AgentRun.id.is_not(None), hidden_agent), else_=hidden_workflow)
    model_calls = _of_runs(
        select(
            literal("model"),
            ModelInvocation.error_code,
            case((~hidden, ModelInvocation.error_message)),
            ModelInvocation.created_at,
            func.coalesce(AgentRun.trace_id, WorkflowRun.trace_id),
        ).select_from(ModelInvocation),
        ModelInvocation,
        window,
    ).where(
        ModelInvocation.status == CallStatus.FAILED,
        *mocked(ModelInvocation.provider_kind == ProviderKind.MOCK),
    )
    tool_calls = (
        select(
            literal("tool"),
            literal("tool_failed"),
            case((~hidden_agent, func.left(ToolExecution.output, 1000))),
            ToolExecution.created_at,
            AgentRun.trace_id,
        )
        .join(AgentRun, AgentRun.id == ToolExecution.run_id)
        .where(
            ToolExecution.organization_id == window.org_id,
            ToolExecution.created_at >= window.since,
            ToolExecution.status == CallStatus.FAILED,
            AgentRun.project_id.in_(window.projects),
            _NO_EXPERIMENT,
            *mocked(AgentRun.is_mock.expression),
        )
    )
    errors = (
        union_all(
            failed_runs(
                AgentRun, hidden_agent, AgentRun.node_execution_id.is_(None), _NO_EXPERIMENT
            ),
            failed_runs(WorkflowRun, hidden_workflow),
            model_calls,
            tool_calls,
        )
        .subquery()
        .c
    )
    message = _normalised(errors.message).label("message")
    count = func.count()
    latest = func.max(errors.created_at)
    newest_first = aggregate_order_by(errors.trace_id, errors.created_at.desc())
    traces = func.array_agg(newest_first, type_=ARRAY(Text))
    rows = await session.execute(
        select(errors.source, errors.code, message, count, latest, traces[1])
        .group_by(errors.source, errors.code, message)
        .order_by(count.desc(), latest.desc())
        .limit(_TOP_ERRORS)
    )
    return [ErrorGroup(*row) for row in rows]
