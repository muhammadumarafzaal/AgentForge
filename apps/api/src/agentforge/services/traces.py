"""Puts the trace of a run together from the records that its execution wrote.

A trace has one root: a workflow run, or an agent run that no workflow started. Every other span is
found through the links between the records, so nesting does not depend on clocks, on the process
that did the work, or on whether the run was paused in between.
"""

from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from agentforge.core.logging import redact
from agentforge.execution.spans import span_id
from agentforge.gateway.types import ProviderKind
from agentforge.models import (
    Agent,
    AgentRun,
    AgentVersion,
    Approval,
    ApprovalStatus,
    CallStatus,
    Document,
    EmbeddingInvocation,
    ModelInvocation,
    NodeExecution,
    NodeStatus,
    RetrievalLog,
    RunStatus,
    Span,
    SpanKind,
    ToolExecution,
    Workflow,
    WorkflowRun,
    WorkflowVersion,
)
from agentforge.services.document_access import document_visible

# For each kind of record, in one trace.
_MAX_RECORDS = 2000

type Root = AgentRun | WorkflowRun
type Caller = type[ModelInvocation | EmbeddingInvocation | RetrievalLog | Span]


class SpanStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING = "waiting"
    OK = "ok"
    ERROR = "error"
    # Cut off, so nobody knows whether it took effect.
    INTERRUPTED = "interrupted"
    CANCELLED = "cancelled"
    # The outcomes of an approval that did not allow the action.
    REJECTED = "rejected"
    EXPIRED = "expired"


_RUN_STATUS = {
    RunStatus.QUEUED: SpanStatus.QUEUED,
    RunStatus.RUNNING: SpanStatus.RUNNING,
    RunStatus.WAITING_APPROVAL: SpanStatus.WAITING,
    RunStatus.SUCCEEDED: SpanStatus.OK,
    RunStatus.FAILED: SpanStatus.ERROR,
    RunStatus.CANCELLED: SpanStatus.CANCELLED,
}
_NODE_STATUS = {
    NodeStatus.RUNNING: SpanStatus.RUNNING,
    NodeStatus.WAITING: SpanStatus.WAITING,
    NodeStatus.SUCCEEDED: SpanStatus.OK,
    NodeStatus.FAILED: SpanStatus.ERROR,
    NodeStatus.INTERRUPTED: SpanStatus.INTERRUPTED,
}
_APPROVAL_STATUS = {
    ApprovalStatus.PENDING: SpanStatus.WAITING,
    ApprovalStatus.APPROVED: SpanStatus.OK,
    ApprovalStatus.REJECTED: SpanStatus.REJECTED,
    ApprovalStatus.EXPIRED: SpanStatus.EXPIRED,
    ApprovalStatus.CANCELLED: SpanStatus.CANCELLED,
}
# The names that OpenTelemetry's conventions for generative AI give to providers.
_PROVIDER_NAMES = {ProviderKind.GEMINI: "gcp.gemini"}


@dataclass(frozen=True)
class TraceSpan:
    # The record that this span stands for, and the one it is nested in.
    record_id: UUID
    parent_id: UUID | None
    kind: SpanKind
    name: str
    status: SpanStatus
    started_at: datetime
    ended_at: datetime | None
    error_code: str | None = None
    # It can quote what the run read or produced.
    error_message: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: Decimal | None = None
    # True when it cost something, but nobody knows how much.
    cost_unknown: bool = False
    # Named after OpenTelemetry's conventions where there is one. Never input or output.
    attributes: dict[str, Any] = field(default_factory=dict)
    agent_run_id: UUID | None = None
    approval_id: UUID | None = None
    depth: int = 0

    @property
    def id(self) -> str:
        return span_id(self.record_id)


@dataclass(frozen=True)
class Trace:
    # Depth first, in the order the operations started. The first one is the root.
    spans: list[TraceSpan]
    # True when the run has more records than a trace can show.
    truncated: bool


@dataclass(frozen=True)
class _Scope:
    """Conditions that select the records of one trace."""

    step_ids: Select[UUID] | None
    run_ids: Select[UUID]

    @classmethod
    def of(cls, root: Root) -> "_Scope":
        if isinstance(root, AgentRun):
            return cls(None, select(AgentRun.id).where(AgentRun.id == root.id))
        steps = select(NodeExecution.id).where(NodeExecution.run_id == root.id)
        return cls(steps, select(AgentRun.id).where(AgentRun.node_execution_id.in_(steps)))

    def includes(self, model: Caller) -> ColumnElement[bool]:
        by_run = model.run_id.in_(self.run_ids)
        if self.step_ids is None:
            return by_run
        return or_(by_run, model.node_execution_id.in_(self.step_ids))


def _after(started_at: datetime, milliseconds: int) -> datetime:
    return started_at + timedelta(milliseconds=milliseconds)


def _known(attributes: dict[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in attributes.items() if value is not None}


def _workflow_span(run: WorkflowRun, name: str, version: int) -> TraceSpan:
    return TraceSpan(
        run.id,
        None,
        SpanKind.WORKFLOW,
        name,
        _RUN_STATUS[run.status],
        run.started_at or run.created_at,
        run.finished_at,
        run.error_code,
        run.error_message,
        attributes=_known(
            {
                "gen_ai.operation.name": "invoke_workflow",
                "gen_ai.workflow.name": name,
                "agentforge.workflow.id": str(run.workflow_id),
                "agentforge.workflow.version": version,
                "agentforge.run.active_ms": run.active_ms,
                "agentforge.run.mock": run.is_mock,
            }
        ),
    )


def _agent_span(run: AgentRun, name: str, version: int) -> TraceSpan:
    waiting = run.started_at - run.created_at if run.started_at else None
    return TraceSpan(
        run.id,
        run.node_execution_id,
        SpanKind.AGENT,
        name,
        _RUN_STATUS[run.status],
        run.started_at or run.created_at,
        run.finished_at,
        run.error_code,
        run.error_message,
        attributes=_known(
            {
                "gen_ai.operation.name": "invoke_agent",
                "gen_ai.agent.id": str(run.agent_id),
                "gen_ai.agent.name": name,
                "gen_ai.agent.version": str(version),
                "gen_ai.conversation.id": str(run.thread_id) if run.thread_id else None,
                "agentforge.run.queued_ms": (
                    max(0, round(waiting.total_seconds() * 1000)) if waiting is not None else None
                ),
                "agentforge.run.mock": run.is_mock,
            }
        ),
        agent_run_id=run.id,
    )


def _step_span(step: NodeExecution) -> TraceSpan:
    return TraceSpan(
        step.id,
        step.run_id,
        SpanKind.STEP,
        step.node_name,
        _NODE_STATUS[step.status],
        step.started_at,
        step.finished_at,
        step.error_code,
        step.error_message,
        attributes=_known(
            {
                "agentforge.step.id": step.node_id,
                "agentforge.step.type": step.node_type,
                "agentforge.step.visit": step.visit,
                "agentforge.attempt": step.attempt,
            }
        ),
    )


def _model_span(call: ModelInvocation) -> TraceSpan:
    failed = call.status is CallStatus.FAILED
    return TraceSpan(
        call.id,
        call.run_id or call.node_execution_id,
        SpanKind.MODEL,
        call.model,
        SpanStatus.ERROR if failed else SpanStatus.OK,
        call.started_at,
        _after(call.started_at, call.latency_ms),
        call.error_code,
        call.error_message,
        call.input_tokens,
        call.output_tokens,
        call.cost_usd,
        call.cost_usd is None and (not failed or call.input_tokens + call.output_tokens > 0),
        _known(
            {
                "gen_ai.operation.name": "chat",
                "gen_ai.provider.name": _PROVIDER_NAMES.get(call.provider_kind, call.provider_kind),
                "gen_ai.request.model": call.model,
                "gen_ai.usage.input_tokens": call.input_tokens,
                "gen_ai.usage.output_tokens": call.output_tokens,
                "gen_ai.usage.cache_read.input_tokens": call.cached_input_tokens,
                "gen_ai.response.finish_reasons": [call.stop_reason] if call.stop_reason else None,
                "agentforge.iteration": call.iteration,
                "agentforge.attempt": call.attempt,
            }
        ),
    )


def _embedding_span(call: EmbeddingInvocation) -> TraceSpan:
    failed = call.status is CallStatus.FAILED
    started_at = call.started_at or _after(call.created_at, -call.latency_ms)
    return TraceSpan(
        call.id,
        call.parent_id or call.run_id or call.node_execution_id,
        SpanKind.EMBEDDING,
        call.model,
        SpanStatus.ERROR if failed else SpanStatus.OK,
        started_at,
        _after(started_at, call.latency_ms),
        call.error_code,
        call.error_message,
        call.input_tokens,
        None,
        call.cost_usd,
        call.cost_usd is None and not failed,
        _known(
            {
                "gen_ai.operation.name": "embeddings",
                "gen_ai.provider.name": _PROVIDER_NAMES.get(call.provider_kind, call.provider_kind),
                "gen_ai.request.model": call.model,
                "gen_ai.usage.input_tokens": call.input_tokens,
            }
        ),
    )


def _tool_span(call: ToolExecution) -> TraceSpan:
    failed = call.status is CallStatus.FAILED
    return TraceSpan(
        call.id,
        call.run_id,
        SpanKind.TOOL,
        call.tool_name,
        SpanStatus.ERROR if failed else SpanStatus.OK,
        call.started_at,
        _after(call.started_at, call.latency_ms),
        "tool_failed" if failed else None,
        attributes=_known(
            {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": call.tool_name,
                "gen_ai.tool.call.id": call.call_id,
                "agentforge.iteration": call.iteration,
            }
        ),
    )


def _retrieval_span(search: RetrievalLog, found: int) -> TraceSpan:
    started_at = search.started_at or _after(search.created_at, -search.latency_ms)
    return TraceSpan(
        search.id,
        search.parent_id or search.run_id or search.node_execution_id,
        SpanKind.RETRIEVAL,
        "Search documents",
        SpanStatus.OK,
        started_at,
        _after(started_at, search.latency_ms),
        attributes=_known(
            {
                "gen_ai.operation.name": "retrieval",
                "agentforge.retrieval.mode": search.settings.get("mode"),
                "agentforge.retrieval.results": found,
            }
        ),
    )


def _approval_span(approval: Approval) -> TraceSpan:
    status, ended_at = _APPROVAL_STATUS[approval.status], approval.decided_at
    if status is SpanStatus.WAITING and approval.expires_at <= datetime.now(UTC):
        status, ended_at = SpanStatus.EXPIRED, approval.expires_at
    return TraceSpan(
        approval.id,
        approval.agent_run_id or approval.node_execution_id or approval.workflow_run_id,
        SpanKind.APPROVAL,
        "Wait for approval",
        status,
        approval.created_at,
        ended_at,
        attributes={"agentforge.approval.kind": approval.kind.value},
        approval_id=approval.id,
    )


def _other_span(span: Span) -> TraceSpan:
    status = SpanStatus.OK
    if span.error_code:
        interrupted = span.error_code == "interrupted"
        status = SpanStatus.INTERRUPTED if interrupted else SpanStatus.ERROR
    return TraceSpan(
        span.id,
        span.parent_id or span.run_id or span.node_execution_id,
        span.kind,
        span.name,
        status,
        span.started_at,
        _after(span.started_at, span.latency_ms),
        span.error_code,
        attributes=span.attributes,
    )


def _nested(root: TraceSpan, spans: Iterable[TraceSpan]) -> Iterator[TraceSpan]:
    """Order spans depth first. One whose parent is missing goes directly below the root."""
    known = {span.record_id: span for span in spans}
    known.pop(root.record_id, None)
    children: dict[UUID, list[TraceSpan]] = defaultdict(list)
    for span in sorted(known.values(), key=lambda s: s.started_at):
        parent = span.parent_id if span.parent_id in known else root.record_id
        children[parent].append(replace(span, parent_id=parent))
    waiting = [root]
    while waiting:
        span = waiting.pop()
        yield span
        below = children.pop(span.record_id, [])
        waiting += [replace(child, depth=span.depth + 1) for child in reversed(below)]


async def load_trace(session: AsyncSession, root: Root) -> Trace:
    """Read every span of a trace, without input and output."""
    scope = _Scope.of(root)
    truncated = False

    async def read[*Ts](query: Select[*Ts]) -> list[Any]:
        nonlocal truncated
        rows = list(await session.execute(query.limit(_MAX_RECORDS + 1)))
        truncated = truncated or len(rows) > _MAX_RECORDS
        return rows[:_MAX_RECORDS]

    found: list[TraceSpan] = []
    if isinstance(root, WorkflowRun):
        name, version = (
            await session.execute(
                select(Workflow.name, WorkflowVersion.number)
                .join(WorkflowVersion, WorkflowVersion.workflow_id == Workflow.id)
                .where(WorkflowVersion.id == root.workflow_version_id)
            )
        ).one()
        first = _workflow_span(root, name, version)
        steps = (
            select(NodeExecution)
            .options(defer(NodeExecution.input), defer(NodeExecution.output))
            .where(NodeExecution.run_id == root.id)
            .order_by(NodeExecution.started_at)
        )
        found += [_step_span(row[0]) for row in await read(steps)]
    agents = (
        select(AgentRun, Agent.name, AgentVersion.number)
        .options(defer(AgentRun.input), defer(AgentRun.output))
        .join(Agent, Agent.id == AgentRun.agent_id)
        .join(AgentVersion, AgentVersion.id == AgentRun.agent_version_id)
        .where(AgentRun.id.in_(scope.run_ids))
        .order_by(AgentRun.created_at)
    )
    found += [_agent_span(*row) for row in await read(agents)]
    if isinstance(root, AgentRun):
        first = found[0]

    models = select(ModelInvocation).where(scope.includes(ModelInvocation))
    found += [
        _model_span(row[0]) for row in await read(models.order_by(ModelInvocation.started_at))
    ]
    tools = (
        select(ToolExecution)
        .options(defer(ToolExecution.arguments), defer(ToolExecution.output))
        .where(ToolExecution.run_id.in_(scope.run_ids))
        .order_by(ToolExecution.started_at)
    )
    found += [_tool_span(row[0]) for row in await read(tools)]
    searches = (
        select(RetrievalLog, func.jsonb_array_length(RetrievalLog.results))
        .options(defer(RetrievalLog.query), defer(RetrievalLog.results))
        .where(scope.includes(RetrievalLog))
        .order_by(RetrievalLog.created_at)
    )
    found += [_retrieval_span(*row) for row in await read(searches)]
    embeddings = select(EmbeddingInvocation).where(scope.includes(EmbeddingInvocation))
    found += [
        _embedding_span(row[0])
        for row in await read(embeddings.order_by(EmbeddingInvocation.created_at))
    ]
    asked: ColumnElement[bool] = Approval.agent_run_id.in_(scope.run_ids)
    if isinstance(root, WorkflowRun):
        asked = or_(asked, Approval.workflow_run_id == root.id)
    approvals = select(Approval).options(defer(Approval.action)).where(asked)
    found += [_approval_span(row[0]) for row in await read(approvals.order_by(Approval.created_at))]
    others = select(Span).where(scope.includes(Span)).order_by(Span.started_at)
    found += [_other_span(row[0]) for row in await read(others)]
    return Trace(list(_nested(first, found)), truncated)


@dataclass(frozen=True)
class Payload:
    input: Any = None
    output: Any = None


async def load_payload(
    session: AsyncSession, org_id: UUID, viewer_id: UUID, span: TraceSpan
) -> Payload:
    """What went into an operation and what came out, redacted, for somebody who may see the run.

    Model calls have none of their own: a call repeats the conversation so far, which the run and
    its tool calls already show.
    """
    record_id = span.record_id
    if span.kind is SpanKind.WORKFLOW:
        run = await session.get_one(WorkflowRun, record_id, populate_existing=True)
        return Payload(redact(run.input), redact(run.output))
    if span.kind is SpanKind.AGENT:
        agent_run = await session.get_one(AgentRun, record_id, populate_existing=True)
        return Payload(redact(agent_run.input), redact(agent_run.output))
    if span.kind is SpanKind.STEP:
        step = await session.get_one(NodeExecution, record_id, populate_existing=True)
        return Payload(step.input, step.output)
    if span.kind is SpanKind.TOOL:
        # A call that was cut off has no record of its own.
        call = await session.get(ToolExecution, record_id, populate_existing=True)
        return Payload(call.arguments, call.output) if call else Payload()
    if span.kind is SpanKind.APPROVAL:
        approval = await session.get_one(Approval, record_id, populate_existing=True)
        return Payload(approval.action, {"comment": approval.comment} if approval.comment else None)
    if span.kind is SpanKind.RETRIEVAL:
        search = await session.get(RetrievalLog, record_id, populate_existing=True)
        if search is None:
            return Payload()
        names = {
            str(document_id): name
            for document_id, name in await session.execute(
                select(Document.id, Document.name).where(
                    Document.id.in_(search.document_ids), document_visible(org_id, viewer_id)
                )
            )
        }
        found = [
            {
                "number": result["number"],
                # The person who ran it may have lost access to the document since.
                "document": names.get(result["document_id"], "A document you cannot read"),
                "score": result["score"],
            }
            | (
                {"page": result["page"], "section": result["section"]}
                if result["document_id"] in names
                else {}
            )
            for result in search.results
        ]
        return Payload(redact(search.query), found)
    return Payload()
