"""Sends finished traces to an OpenTelemetry collector, when the operator has set its address.

A periodic job reads the runs that ended since the last one, so nothing here can slow a run down or
fail it. The traces are the ones the application shows (services/traces.py), in OTLP over HTTP with
JSON. The installed SDK has no OTLP exporter, and it could not send spans that ended earlier in
another process.

A span carries names, ids, times, tokens, cost and error codes. It never carries input, output or
error messages, because those can repeat documents, personal memory or anything else a run read.
"""

import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import structlog
from sqlalchemy import text

from agentforge.core.config import get_settings
from agentforge.core.db import session_scope
from agentforge.core.metrics import count
from agentforge.core.redis import get_redis
from agentforge.execution.spans import span_id
from agentforge.models import AgentRun, SpanKind, WorkflowRun
from agentforge.services.traces import SpanStatus, Trace, TraceSpan, load_trace

log = structlog.get_logger()

_CURSOR_KEY = "otlp:cursor"
_BATCH = 50
# Leaves time for spans that are written in the background, and for commits still in progress.
_SETTLE = timedelta(seconds=10)
# Runs that ended longer ago are given up when the collector was unavailable.
_BACKLOG = timedelta(hours=24)
_BUDGET_SECONDS = 25
_TIMEOUT_SECONDS = 10
# The collector cannot accept this trace. Any other failure may pass.
_REFUSED = {400, 413, 415, 422}
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

_FINISHED = text("SELECT * FROM finished_runs(:after, :after_id, :before, :max_count)")


@dataclass(frozen=True)
class _Cursor:
    finished_at: datetime
    run_id: UUID

    async def save(self) -> None:
        await get_redis().set(_CURSOR_KEY, f"{self.finished_at.isoformat()}|{self.run_id}")

    @classmethod
    async def load(cls) -> "_Cursor | None":
        saved = await get_redis().get(_CURSOR_KEY)
        if saved is None:
            return None
        finished_at, _, run_id = saved.partition("|")
        return cls(datetime.fromisoformat(finished_at), UUID(run_id))


def _headers() -> dict[str, str]:
    """Read "name=value,name=value", the format of OTEL_EXPORTER_OTLP_HEADERS."""
    configured = get_settings().otlp_headers
    pairs = configured.get_secret_value().split(",") if configured else []
    return {
        name.strip(): value.strip() for name, _, value in (p.partition("=") for p in pairs) if value
    }


def _value(value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, list):
        return {"arrayValue": {"values": [_value(item) for item in value]}}
    return {"stringValue": str(value)}


def _nanoseconds(moment: datetime) -> str:
    return str((moment - _EPOCH) // timedelta(microseconds=1) * 1000)


def _attributes(values: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"key": k, "value": _value(v)} for k, v in values.items() if v is not None]


def _otlp_span(trace_id: str, span: TraceSpan, extra: dict[str, Any]) -> dict[str, Any]:
    operation = span.attributes.get("gen_ai.operation.name")
    attributes = {
        **span.attributes,
        "agentforge.span.kind": span.kind.value,
        "agentforge.span.status": span.status.value,
        "agentforge.cost_usd": None if span.cost_usd is None else float(span.cost_usd),
        "error.type": span.error_code,
        **extra,
    }
    remote = span.kind in (SpanKind.MODEL, SpanKind.EMBEDDING, SpanKind.MCP)
    result = {
        "traceId": trace_id,
        "spanId": span.id,
        "name": f"{operation} {span.name}" if operation else span.name,
        # CLIENT for calls to another service, otherwise INTERNAL.
        "kind": 3 if remote else 1,
        "startTimeUnixNano": _nanoseconds(span.started_at),
        "endTimeUnixNano": _nanoseconds(span.ended_at or span.started_at),
        "attributes": _attributes(attributes),
        "status": {"code": 2} if span.status in (SpanStatus.ERROR, SpanStatus.INTERRUPTED) else {},
    }
    if span.depth and span.parent_id:
        result["parentSpanId"] = span_id(span.parent_id)
    return result


def to_otlp(run: AgentRun | WorkflowRun, trace: Trace) -> dict[str, Any]:
    owner = {
        "agentforge.organization.id": str(run.organization_id),
        "agentforge.project.id": str(run.project_id),
        "agentforge.experiment.id": (
            str(run.experiment_id) if isinstance(run, AgentRun) and run.experiment_id else None
        ),
    }
    spans = [
        _otlp_span(run.trace_id, span, owner if span.depth == 0 else {}) for span in trace.spans
    ]
    return {
        "resourceSpans": [
            {
                "resource": {"attributes": _attributes({"service.name": "agentforge"})},
                "scopeSpans": [{"scope": {"name": "agentforge"}, "spans": spans}],
            }
        ]
    }


async def _load(org_id: UUID, run_id: UUID, is_workflow: bool) -> dict[str, Any] | None:
    async with session_scope(org_id=org_id) as session:
        run: AgentRun | WorkflowRun | None = await session.get(
            WorkflowRun if is_workflow else AgentRun, run_id
        )
        # Deleted, or a failed workflow run that somebody has resumed since.
        if run is None or run.finished_at is None:
            return None
        return to_otlp(run, await load_trace(session, run))


async def _send(client: httpx.AsyncClient, url: str, body: dict[str, Any]) -> bool:
    """Returns False when the trace should be sent again later."""
    try:
        response = await client.post(url, json=body)
    except httpx.HTTPError as error:
        log.warning("trace_export_failed", error=type(error).__name__)
        await count("trace_export_failures")
        return False
    if response.is_success:
        await count("traces_exported")
        return True
    log.warning("trace_export_failed", status=response.status_code)
    if response.status_code in _REFUSED:
        await count("traces_refused")
        return True
    await count("trace_export_failures")
    return False


async def export_finished_traces() -> int:
    """Send what has ended since the last job. After a failure, the next job starts there again."""
    settings = get_settings()
    if not settings.otlp_traces_endpoint:
        return 0
    now = datetime.now(UTC)
    cursor = await _Cursor.load()
    if cursor is None:
        # Export starts when it is turned on. Earlier runs stay where they are.
        await _Cursor(now, UUID(int=0)).save()
        return 0
    if cursor.finished_at < now - _BACKLOG:
        log.warning("traces_not_exported", since=cursor.finished_at.isoformat())
        cursor = _Cursor(now - _BACKLOG, UUID(int=0))
    handled, deadline = 0, time.monotonic() + _BUDGET_SECONDS
    async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS, headers=_headers()) as client:
        while True:
            async with session_scope() as session:
                rows = list(
                    await session.execute(
                        _FINISHED,
                        {
                            "after": cursor.finished_at,
                            "after_id": cursor.run_id,
                            "before": now - _SETTLE,
                            "max_count": _BATCH,
                        },
                    )
                )
            for org_id, run_id, is_workflow, finished_at in rows:
                if time.monotonic() > deadline:
                    return handled
                body = await _load(org_id, run_id, is_workflow)
                if body and not await _send(client, str(settings.otlp_traces_endpoint), body):
                    return handled
                cursor = _Cursor(finished_at, run_id)
                await cursor.save()
                handled += 1
            if len(rows) < _BATCH:
                return handled
