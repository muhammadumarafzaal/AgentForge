"""Finds traces, newest first, page by page.

Text is searched only in what the viewer may read, by the same rules as everywhere else. A run that
is hidden from somebody is never found by what is hidden in it.
"""

import json
from base64 import urlsafe_b64decode, urlsafe_b64encode
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import (
    ColumnElement,
    Select,
    Text,
    cast,
    false,
    literal,
    or_,
    select,
    tuple_,
    union_all,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased

from agentforge.models import (
    Agent,
    AgentRun,
    AgentVersion,
    CallStatus,
    EmbeddingInvocation,
    ModelInvocation,
    NodeExecution,
    Project,
    RunStatus,
    Span,
    SpanKind,
    ToolExecution,
    Workflow,
    WorkflowRun,
    WorkflowVersion,
)
from agentforge.services.run_measures import (
    agent_duration_ms,
    step_tool_name,
    tool_steps,
    workflow_duration_ms,
)
from agentforge.services.run_privacy import output_hidden, workflow_output_hidden

type Name = Annotated[str, StringConstraints(min_length=1, max_length=200)]


class TraceFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    since: AwareDatetime | None = None
    until: AwareDatetime | None = None
    project_id: UUID | None = None
    # Also finds workflow runs in which the agent took part.
    agent_id: UUID | None = None
    agent_version_id: UUID | None = None
    workflow_id: UUID | None = None
    workflow_version_id: UUID | None = None
    status: RunStatus | None = None
    # The error of the run, of one of its steps, or of a call to a model.
    error_code: Name | None = None
    model: Name | None = None
    tool: Name | None = None
    # Without the time spent waiting for people.
    min_duration_ms: Annotated[int | None, Field(ge=0, le=10_000_000_000)] = None
    # Runs whose cost is not known never match.
    min_cost_usd: Annotated[Decimal | None, Field(ge=0, le=1_000_000)] = None
    text: Annotated[str | None, StringConstraints(min_length=2, max_length=200)] = None
    mock: bool | None = None
    # Runs of experiments are found only for a given experiment, as in the list of runs.
    experiment_id: UUID | None = None

    @model_validator(mode="after")
    def _bounded(self) -> "TraceFilter":
        if self.text and self.since is None:
            raise ValueError("Searching for text needs a start time")
        return self


@dataclass(frozen=True)
class Cursor:
    created_at: datetime
    run_id: UUID

    def encode(self) -> str:
        return urlsafe_b64encode(f"{self.created_at.isoformat()}|{self.run_id}".encode()).decode()

    @classmethod
    def decode(cls, value: str) -> "Cursor":
        """Raises ValueError for anything that `encode` did not write."""
        created_at, _, run_id = urlsafe_b64decode(value).decode().partition("|")
        cursor = cls(datetime.fromisoformat(created_at), UUID(run_id))
        if cursor.created_at.tzinfo is None:
            raise ValueError("The time has no zone")
        return cursor


@dataclass(frozen=True)
class FoundTrace:
    run: AgentRun | WorkflowRun
    # The agent or the workflow, and the number of the version that ran.
    name: str
    version: int
    # Whether what the run produced is hidden from the viewer.
    hidden: bool
    # Without the time spent waiting for people. None until the run has ended.
    duration_ms: float | None


@dataclass(frozen=True)
class _Inside:
    """Finds the records of the run on the current row of a query. Each function gets a column that
    refers to an agent run or to a workflow step, and returns whether that is part of the run."""

    run: Callable[[InstrumentedAttribute[Any]], ColumnElement[bool]]
    step: Callable[[InstrumentedAttribute[Any]], ColumnElement[bool]]

    def _has(
        self, model: type[ModelInvocation | EmbeddingInvocation | Span], *where: ColumnElement[bool]
    ) -> ColumnElement[bool]:
        caller = or_(self.run(model.run_id), self.step(model.node_execution_id))
        return select(model.id).where(caller, *where).exists()

    def _has_tool_call(self, where: ColumnElement[bool]) -> ColumnElement[bool]:
        return select(ToolExecution.id).where(self.run(ToolExecution.run_id), where).exists()

    def used_model(self, model: str) -> ColumnElement[bool]:
        return or_(
            self._has(ModelInvocation, ModelInvocation.model == model),
            self._has(EmbeddingInvocation, EmbeddingInvocation.model == model),
            self._has(Span, Span.kind == SpanKind.MODEL, Span.name == model),
        )

    def agent_used_tool(self, tool: str) -> ColumnElement[bool]:
        return or_(
            self._has_tool_call(ToolExecution.tool_name == tool),
            self._has(Span, Span.kind == SpanKind.TOOL, Span.name == tool),
        )

    def failed_with(self, code: str) -> ColumnElement[bool]:
        by_call = self._has(ModelInvocation, ModelInvocation.error_code == code)
        if code != "tool_failed":
            return by_call
        # The records of tool calls have no code. All their failures are of this kind.
        return or_(by_call, self._has_tool_call(ToolExecution.status == CallStatus.FAILED))


_IN_AGENT_RUN = _Inside(lambda run_id: run_id == AgentRun.id, lambda _: false())


def _agent_runs(f: TraceFilter, org_id: UUID, viewer_id: UUID) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = [
        AgentRun.node_execution_id.is_(None),
        AgentRun.experiment_id.is_not_distinct_from(f.experiment_id),
    ]
    if f.workflow_id or f.workflow_version_id:
        conditions.append(false())
    if f.agent_id:
        conditions.append(AgentRun.agent_id == f.agent_id)
    if f.agent_version_id:
        conditions.append(AgentRun.agent_version_id == f.agent_version_id)
    if f.model:
        conditions.append(_IN_AGENT_RUN.used_model(f.model))
    if f.tool:
        conditions.append(_IN_AGENT_RUN.agent_used_tool(f.tool))
    if f.error_code:
        conditions.append(
            or_(AgentRun.error_code == f.error_code, _IN_AGENT_RUN.failed_with(f.error_code))
        )
    if f.min_duration_ms is not None:
        conditions.append(agent_duration_ms() >= f.min_duration_ms)
    if f.text:
        # The input is what somebody typed, which everybody who sees the run may read.
        in_output = AgentRun.output.icontains(f.text, autoescape=True)
        conditions.append(
            or_(
                AgentRun.input.icontains(f.text, autoescape=True),
                in_output & ~output_hidden(org_id, viewer_id),
            )
        )
    return conditions


def _workflow_runs(f: TraceFilter, org_id: UUID, viewer_id: UUID) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = []
    step, agent_run = aliased(NodeExecution), aliased(AgentRun)
    # Named, because SQLAlchemy finds the outer query by itself only one level up.
    steps = select(step.id).where(step.run_id == WorkflowRun.id).correlate(WorkflowRun)
    took_part = select(agent_run.id).where(agent_run.node_execution_id.in_(steps))
    inside = _Inside(lambda run_id: run_id.in_(took_part), lambda step_id: step_id.in_(steps))
    if f.experiment_id:
        # Experiments run agents only.
        conditions.append(false())
    if f.workflow_id:
        conditions.append(WorkflowRun.workflow_id == f.workflow_id)
    if f.workflow_version_id:
        conditions.append(WorkflowRun.workflow_version_id == f.workflow_version_id)
    if f.agent_id:
        conditions.append(took_part.where(agent_run.agent_id == f.agent_id).exists())
    if f.agent_version_id:
        version = agent_run.agent_version_id == f.agent_version_id
        conditions.append(took_part.where(version).exists())
    if f.model:
        conditions.append(inside.used_model(f.model))
    if f.tool:
        by_step = tool_steps(NodeExecution.id).where(
            NodeExecution.run_id == WorkflowRun.id, step_tool_name() == f.tool
        )
        conditions.append(or_(inside.agent_used_tool(f.tool), by_step.exists()))
    if f.error_code:
        conditions.append(
            or_(
                WorkflowRun.error_code == f.error_code,
                steps.where(step.error_code == f.error_code).exists(),
                inside.failed_with(f.error_code),
            )
        )
    if f.min_duration_ms is not None:
        conditions.append(workflow_duration_ms() >= f.min_duration_ms)
    if f.text:
        # Both are stored as JSON, in which some characters are escaped.
        text = json.dumps(f.text, ensure_ascii=False)[1:-1]
        in_output = cast(WorkflowRun.output, Text).icontains(text, autoescape=True)
        conditions.append(
            or_(
                cast(WorkflowRun.input, Text).icontains(text, autoescape=True),
                in_output & ~workflow_output_hidden(org_id, viewer_id),
            )
        )
    return conditions


async def search_traces(
    session: AsyncSession,
    f: TraceFilter,
    *,
    org_id: UUID,
    viewer_id: UUID,
    projects: Select[UUID],
    after: Cursor | None,
    limit: int,
) -> tuple[list[FoundTrace], Cursor | None]:
    """Return one page, and where the next one starts if there is one."""

    def page(
        model: type[AgentRun | WorkflowRun], conditions: list[ColumnElement[bool]]
    ) -> Select[bool, UUID, datetime]:
        query = select(literal(model is AgentRun), model.id, model.created_at).where(
            model.organization_id == org_id, model.project_id.in_(projects), *conditions
        )
        if f.since:
            query = query.where(model.created_at >= f.since)
        if f.until:
            query = query.where(model.created_at < f.until)
        if f.project_id:
            query = query.where(model.project_id == f.project_id)
        if f.status:
            query = query.where(model.status == f.status)
        if f.mock is not None:
            query = query.where(model.is_mock.is_(f.mock))
        if f.min_cost_usd is not None:
            query = query.where(model.cost_usd >= f.min_cost_usd)
        if after:
            query = query.where(
                tuple_(model.created_at, model.id) < tuple_(after.created_at, after.run_id)
            )
        return query.order_by(model.created_at.desc(), model.id.desc()).limit(limit + 1)

    both = union_all(
        page(AgentRun, _agent_runs(f, org_id, viewer_id)).subquery().select(),
        page(WorkflowRun, _workflow_runs(f, org_id, viewer_id)).subquery().select(),
    ).subquery()
    is_agent, run_id, created_at = both.c
    rows = list(
        await session.execute(
            select(is_agent, run_id, created_at)
            .order_by(created_at.desc(), run_id.desc())
            .limit(limit + 1)
        )
    )
    more, rows = len(rows) > limit, rows[:limit]
    found = {
        trace.run.id: trace
        for trace in [
            *await _agent_traces(session, [r[1] for r in rows if r[0]], org_id, viewer_id),
            *await _workflow_traces(session, [r[1] for r in rows if not r[0]], org_id, viewer_id),
        ]
    }
    return (
        [found[row[1]] for row in rows if row[1] in found],
        Cursor(rows[-1][2], rows[-1][1]) if more else None,
    )


async def _agent_traces(
    session: AsyncSession, ids: list[UUID], org_id: UUID, viewer_id: UUID
) -> list[FoundTrace]:
    if not ids:
        return []
    rows = await session.execute(
        select(
            AgentRun,
            Agent.name,
            AgentVersion.number,
            output_hidden(org_id, viewer_id),
            agent_duration_ms(),
        )
        .join(Agent, Agent.id == AgentRun.agent_id)
        .join(AgentVersion, AgentVersion.id == AgentRun.agent_version_id)
        .where(AgentRun.id.in_(ids))
    )
    return [FoundTrace(*row) for row in rows]


async def _workflow_traces(
    session: AsyncSession, ids: list[UUID], org_id: UUID, viewer_id: UUID
) -> list[FoundTrace]:
    if not ids:
        return []
    rows = await session.execute(
        select(
            WorkflowRun,
            Workflow.name,
            WorkflowVersion.number,
            workflow_output_hidden(org_id, viewer_id),
            workflow_duration_ms(),
        )
        .join(Workflow, Workflow.id == WorkflowRun.workflow_id)
        .join(WorkflowVersion, WorkflowVersion.id == WorkflowRun.workflow_version_id)
        .where(WorkflowRun.id.in_(ids))
    )
    return [FoundTrace(*row) for row in rows]


async def find_trace(
    session: AsyncSession, trace_id: str, *, org_id: UUID, viewer_id: UUID, projects: Select[UUID]
) -> FoundTrace | None:
    """The trace with this id. An agent run inside a workflow leads to the trace of the workflow."""
    agent_run = await session.scalar(select(AgentRun).where(AgentRun.trace_id == trace_id))
    if agent_run and agent_run.node_execution_id is None:
        found = await _agent_traces(session, [agent_run.id], org_id, viewer_id)
    else:
        of_run = WorkflowRun.trace_id == trace_id
        if agent_run:
            step = select(NodeExecution.run_id).where(
                NodeExecution.id == agent_run.node_execution_id
            )
            of_run = WorkflowRun.id.in_(step)
        run_id = await session.scalar(select(WorkflowRun.id).where(of_run))
        found = await _workflow_traces(session, [run_id] if run_id else [], org_id, viewer_id)
    if not found:
        return None
    visible = await session.scalar(projects.where(Project.id == found[0].run.project_id))
    return found[0] if visible else None
