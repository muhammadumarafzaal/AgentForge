from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from agentforge.api.schemas import Input, Output
from agentforge.gateway.types import ProviderKind
from agentforge.models import RunStatus, SpanKind
from agentforge.services.traces import SpanStatus


class TraceSummaryOut(BaseModel):
    trace_id: str
    kind: Literal["agent", "workflow"]
    run_id: UUID
    project_id: UUID
    # The agent or the workflow that ran.
    resource_id: UUID
    name: str
    version_id: UUID
    version: int
    status: RunStatus
    is_mock: bool
    input_preview: str
    error_code: str | None
    # Null when the run is hidden from the viewer. It can quote what the run read.
    error_message: str | None
    # True when what the run produced is hidden from the viewer.
    output_hidden: bool
    # The experiment that started this run.
    experiment_id: UUID | None
    # Without the time spent waiting for people. Null until the run has ended.
    duration_ms: int | None
    input_tokens: int
    output_tokens: int
    # Null when it is not known, or not yet.
    cost_usd: Decimal | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class TracePageOut(BaseModel):
    items: list[TraceSummaryOut]
    # Pass it as `cursor` to get the next page. Null on the last one.
    next_cursor: str | None


class SpanOut(BaseModel):
    id: str
    parent_id: str | None
    depth: int
    kind: SpanKind
    name: str
    status: SpanStatus
    started_at: datetime
    ended_at: datetime | None
    error_code: str | None
    error_message: str | None
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: Decimal | None
    # True when the call cost something, but the model has no known price.
    cost_unknown: bool
    attributes: dict[str, Any]
    agent_run_id: UUID | None
    approval_id: UUID | None


class TraceOut(TraceSummaryOut):
    # Depth first. The first one is the run itself.
    spans: list[SpanOut]
    # True when the run has more records than one trace can show.
    truncated: bool


class SpanDetailOut(SpanOut):
    # Redacted. Null when there is none, or when it is hidden from the viewer.
    input: Any
    output: Any
    content_hidden: bool


class LatencyOut(Output):
    p50_ms: float | None
    p95_ms: float | None
    p99_ms: float | None


class SpendOut(Output):
    input_tokens: int
    output_tokens: int
    # The sum of the known costs.
    cost_usd: Decimal
    # Calls, or runs for agents and workflows, whose cost is not known.
    unpriced: int


class AnalyticsDayOut(Output):
    day: date
    succeeded: int
    failed: int
    other: int
    latency: LatencyOut
    spend: SpendOut


class AnalyticsTotalsOut(Output):
    succeeded: int
    failed: int
    # Cancelled runs, and those that have not ended.
    other: int
    latency: LatencyOut
    spend: SpendOut
    # Operations that could not be recorded, so some traces are incomplete.
    lost_spans: int


class AnalyticsGroupOut(Output):
    # Null for models and tools.
    id: UUID | None
    name: str
    provider: ProviderKind | None
    count: int
    succeeded: int
    failed: int
    latency: LatencyOut
    # Null for tools.
    spend: SpendOut | None


class AnalyticsOut(BaseModel):
    totals: AnalyticsTotalsOut
    daily: list[AnalyticsDayOut]
    # Every run of an agent, also inside workflows. The others are counted once, as in `totals`.
    agents: list[AnalyticsGroupOut]
    workflows: list[AnalyticsGroupOut]
    models: list[AnalyticsGroupOut]
    tools: list[AnalyticsGroupOut]


class ErrorGroupOut(Output):
    source: Literal["run", "model", "tool"]
    code: str | None
    # Names, numbers and ids are replaced. Null for runs that are hidden from the viewer.
    message: str | None
    count: int
    last_seen_at: datetime
    trace_id: str


class TraceNamesOut(BaseModel):
    """What was used in the last 90 days, to choose from in a filter."""

    models: list[str]
    tools: list[str]


class RetentionOut(BaseModel):
    # Finished runs are deleted after this many days. Null keeps them.
    days: int | None


class RetentionIn(Input):
    days: Annotated[int | None, Field(ge=1, le=3650)]
