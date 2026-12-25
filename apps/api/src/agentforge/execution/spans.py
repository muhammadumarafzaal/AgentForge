"""Records the operations of a run that no other table does, without ever holding the run up.

A trace is put together from the records that execution writes anyway (services/traces.py). What is
missing there goes through this module: `measure` for operations without a record of their own, and
`covers` for those whose record is only written once they end, which a cancelled call never does.

Recording appends to a bounded buffer in memory. A background task writes the buffer. When the
database is unavailable it tries again, and when the buffer is full, further spans are counted and
their number is stored in the trace instead.
"""

import asyncio
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import Context, ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import structlog
from sqlalchemy import insert, select
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.core.db import session_scope
from agentforge.core.metrics import count
from agentforge.execution.tools import ToolError
from agentforge.gateway.types import ProviderError
from agentforge.models import AgentRun, NodeExecution, Span, SpanKind, WorkflowRun

log = structlog.get_logger()

_MAX_WAITING = 5000
# Runs for which a number of lost spans is remembered while the database is unavailable.
_MAX_LOST_CALLERS = 1000
_WRITE_DELAY_SECONDS = 0.5
_MAX_RETRY_SECONDS = 30.0


@dataclass(frozen=True)
class _Caller:
    """The agent run or the workflow step that spans belong to."""

    org_id: UUID
    run_id: UUID | None
    node_execution_id: UUID | None


@dataclass(frozen=True)
class _Position:
    caller: _Caller
    # The record of the operation that is going on. None for the caller itself.
    parent_id: UUID | None = None


@dataclass
class Draft:
    attributes: dict[str, Any]
    # Set when the operation reported a failure without raising.
    error_code: str | None = None
    id: UUID = field(default_factory=uuid4)
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))


_position: ContextVar[_Position | None] = ContextVar("span_position", default=None)


def span_id(record_id: UUID) -> str:
    """The id of a record in OpenTelemetry's format: 8 bytes."""
    return record_id.hex[:16]


async def bind_trace(session: AsyncSession, run: AgentRun | WorkflowRun) -> None:
    """Put the trace id on every log line from here on. An agent inside a workflow shares its."""
    trace_id = run.trace_id
    if isinstance(run, AgentRun) and run.node_execution_id is not None:
        trace_id = (
            await session.scalars(
                select(WorkflowRun.trace_id)
                .join(NodeExecution, NodeExecution.run_id == WorkflowRun.id)
                .where(NodeExecution.id == run.node_execution_id)
            )
        ).one()
    structlog.contextvars.bind_contextvars(trace_id=trace_id, span_id=span_id(run.id))


def enter_run(org_id: UUID, run_id: UUID) -> None:
    """Make an agent run the caller of everything this task does from now on."""
    _enter(_Caller(org_id, run_id, None), run_id)


def enter_step(org_id: UUID, node_execution_id: UUID) -> None:
    """The same for a workflow step."""
    _enter(_Caller(org_id, None, node_execution_id), node_execution_id)


def _enter(caller: _Caller, record_id: UUID) -> None:
    _position.set(_Position(caller))
    structlog.contextvars.bind_contextvars(span_id=span_id(record_id))


def current_parent() -> UUID | None:
    """The operation in progress, for a record that keeps its own link to it."""
    position = _position.get()
    return position.parent_id if position else None


def _error_code(error: BaseException) -> str:
    if isinstance(error, asyncio.CancelledError):
        return "interrupted"
    if isinstance(error, ProviderError):
        return error.kind
    return "tool_failed" if isinstance(error, ToolError) else "internal_error"


@contextmanager
def _inside(record_id: UUID) -> Iterator[None]:
    position = _position.get()
    if position is None:
        yield
        return
    token = _position.set(replace(position, parent_id=record_id))
    try:
        with structlog.contextvars.bound_contextvars(span_id=span_id(record_id)):
            yield
    finally:
        _position.reset(token)


@contextmanager
def measure(kind: SpanKind, name: str, attributes: dict[str, Any] | None = None) -> Iterator[Draft]:
    """Record an operation, however it ends. Attributes may be added until then."""
    draft = Draft(attributes or {})
    try:
        with _inside(draft.id):
            yield draft
    except (Exception, asyncio.CancelledError) as error:
        draft.error_code = _error_code(error)
        _record(draft, kind, name)
        raise
    _record(draft, kind, name)


@contextmanager
def covers(
    record_id: UUID,
    kind: SpanKind,
    name: str,
    attributes: dict[str, Any] | None = None,
    *,
    expected: tuple[type[Exception], ...] = (),
) -> Iterator[None]:
    """Make a record the parent of what happens inside, before that record is written.

    The caller writes it when the operation ends normally or with an `expected` exception. After any
    other one it does not, and a span takes its place.
    """
    draft = Draft(attributes or {}, id=record_id)
    try:
        with _inside(record_id):
            yield
    except expected:
        raise
    except (Exception, asyncio.CancelledError) as error:
        draft.error_code = _error_code(error)
        _record(draft, kind, name)
        raise


def _record(draft: Draft, kind: SpanKind, name: str) -> None:
    position = _position.get()
    # Outside of a run, for example when a person tries a tool by hand.
    if position is None:
        return
    elapsed = datetime.now(UTC) - draft.started_at
    _buffer.add(
        position.caller,
        {
            "id": draft.id,
            "parent_id": position.parent_id,
            "kind": kind,
            # A model can ask for a tool under any name.
            "name": name.replace("\0", "")[:200],
            "error_code": draft.error_code,
            "attributes": draft.attributes,
            "started_at": draft.started_at,
            "latency_ms": round(elapsed.total_seconds() * 1000),
        },
    )


class _Buffer:
    def __init__(self) -> None:
        self._waiting: dict[_Caller, list[dict[str, Any]]] = {}
        self._size = 0
        self._lost: Counter[_Caller] = Counter()
        self._writer: asyncio.Task[None] | None = None
        self._writing = asyncio.Lock()

    def add(self, caller: _Caller, span: dict[str, Any]) -> None:
        if self._size < _MAX_WAITING:
            self._waiting.setdefault(caller, []).append(span)
            self._size += 1
        elif caller in self._lost or len(self._lost) < _MAX_LOST_CALLERS:
            self._lost[caller] += 1
        if self._writer is None or self._writer.done():
            # An empty context, so that its log lines do not name the run that started it.
            self._writer = asyncio.create_task(self._write(), context=Context())

    async def _write(self) -> None:
        delay = _WRITE_DELAY_SECONDS
        while self._waiting or self._lost:
            await asyncio.sleep(delay)
            stored = await self.flush()
            delay = _WRITE_DELAY_SECONDS if stored else min(delay * 2, _MAX_RETRY_SECONDS)

    async def flush(self) -> bool:
        """Store what is waiting. Returns False when the database did not accept it."""
        # What another call has already taken is stored too once this one returns.
        async with self._writing:
            return await self._flush()

    async def _flush(self) -> bool:
        for caller in [*self._waiting, *(c for c in self._lost if c not in self._waiting)]:
            spans, lost = self._waiting.pop(caller, []), self._lost.pop(caller, 0)
            self._size -= len(spans)
            try:
                await self._store(caller, spans, lost)
            except (IntegrityError, DataError) as error:
                # Usually because the run was deleted. Trying again would not help.
                log.warning("spans_refused", count=len(spans), error=type(error).__name__)
            except Exception as error:
                log.warning("spans_not_stored", count=len(spans), error=type(error).__name__)
                # Added again at the end, so spans that keep failing do not hold up the others.
                self._waiting[caller] = [*spans, *self._waiting.get(caller, [])]
                self._size += len(spans)
                if lost:
                    self._lost[caller] += lost
                return False
        return True

    async def _store(self, caller: _Caller, spans: list[dict[str, Any]], lost: int) -> None:
        if lost:
            marker = {
                "id": uuid4(),
                "parent_id": None,
                "kind": SpanKind.LOST,
                "name": "Spans that were not recorded",
                "error_code": None,
                "attributes": {"count": lost},
                "started_at": datetime.now(UTC),
                "latency_ms": 0,
            }
            spans = [*spans, marker]
        owner = {
            "organization_id": caller.org_id,
            "run_id": caller.run_id,
            "node_execution_id": caller.node_execution_id,
        }
        async with session_scope(org_id=caller.org_id) as session:
            await session.execute(insert(Span), [span | owner for span in spans])
            await session.commit()
        if lost:
            log.warning("spans_lost", count=lost)
            await count("spans_lost", lost)


_buffer = _Buffer()


async def flush() -> bool:
    """Store everything that is waiting, for example before the worker stops."""
    return await _buffer.flush()
