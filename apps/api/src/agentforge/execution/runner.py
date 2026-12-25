"""Executes one queued agent run from start to a terminal state."""

import asyncio
import json
import time
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import structlog
from pydantic import TypeAdapter
from sqlalchemy import select, update
from sqlalchemy.orm import undefer

from agentforge.core.db import session_scope
from agentforge.core.logging import redact
from agentforge.core.security import seal, unseal
from agentforge.execution import events, spans
from agentforge.execution.actions import tool_action
from agentforge.execution.config import AgentConfig
from agentforge.execution.graph import (
    AgentState,
    ApprovalRequired,
    Paused,
    RunFailed,
    build_agent_graph,
)
from agentforge.execution.memory import load_history, recall
from agentforge.execution.router import Attempt, ModelRouter, load_candidates, record_attempt
from agentforge.execution.toolbox import BoundTool, ToolContext, load_tools
from agentforge.execution.tools import ToolError, validate_arguments
from agentforge.gateway.factory import build_provider
from agentforge.gateway.types import (
    Message,
    ModelProvider,
    ProviderError,
    ProviderKind,
    ToolCall,
)
from agentforge.knowledge.embedding import embedding_usage
from agentforge.models import (
    AgentRun,
    AgentVersion,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    CallStatus,
    EmbeddingInvocation,
    RunStatus,
    SpanKind,
    ToolExecution,
)
from agentforge.services.approvals import (
    add_approval,
    announce,
    cancel_idle_agent_run,
    latest_approval,
)
from agentforge.services.webhooks import add_run_event, send_soon

log = structlog.get_logger()

_CANCEL_POLL_SECONDS = 0.5
_MAX_TOOL_OUTPUT = 20_000


_MESSAGES = TypeAdapter(list[Message])


class _Cancelled(Exception):
    pass


def _refusal(approval: Approval, digest: str) -> str | None:
    """Why the approval does not allow the action, or None when it does."""
    if approval.status is ApprovalStatus.APPROVED:
        if approval.digest == digest:
            return None
        return "The tool changed after its use was approved, so it was not run."
    if approval.status is ApprovalStatus.REJECTED:
        reason = f" Reason: {approval.comment}" if approval.comment else ""
        return f"A person rejected this action.{reason}"
    return "Nobody approved this action in time."


class RunExecutor:
    def __init__(
        self,
        org_id: UUID,
        run_id: UUID,
        provider_factory: Callable[..., ModelProvider] = build_provider,
        *,
        approval_id: UUID | None = None,
    ) -> None:
        """`approval_id` is the settled approval that a paused run continues after."""
        self.org_id = org_id
        self.run_id = run_id
        self._approval_id = approval_id
        self._approval: Approval | None = None
        self._active_before_ms = 0
        self._clock = time.perf_counter()
        self._factory = provider_factory
        self._iteration = 0
        self._input_tokens = 0
        self._output_tokens = 0
        self._cost: Decimal | None = Decimal(0)
        self._is_mock = False
        self._tools: dict[str, BoundTool] = {}

    async def execute(self) -> None:
        claimed = await self._claim()
        if claimed is None:
            return
        config, state, context = claimed
        await events.publish(self.run_id, "run.resumed" if self._approval_id else "run.started")
        try:
            output = await self._run_with_limits(config, state, context)
        except Paused as pause:
            await self._pause(pause, context)
        except _Cancelled:
            await self._finish(RunStatus.CANCELLED)
        except TimeoutError:
            seconds = config.limits.timeout_seconds
            await self._finish(
                RunStatus.FAILED,
                error=("timeout", f"The run exceeded its {seconds} second time limit."),
            )
        except RunFailed as exc:
            await self._finish(RunStatus.FAILED, error=(exc.code, exc.message))
        except ProviderError as exc:
            await self._finish(RunStatus.FAILED, error=(exc.kind, exc.message))
        except asyncio.CancelledError:
            # The worker is shutting down. Record the outcome, then let the shutdown proceed.
            await asyncio.shield(
                self._finish(
                    RunStatus.FAILED,
                    error=("worker_stopped", "The worker stopped before the run finished."),
                )
            )
            raise
        except Exception:
            log.exception("run_crashed", run_id=str(self.run_id))
            await self._finish(
                RunStatus.FAILED, error=("internal_error", "The run failed unexpectedly.")
            )
        else:
            await self._finish(RunStatus.SUCCEEDED, output=output)

    async def _claim(self) -> tuple[AgentConfig, AgentState, ToolContext] | None:
        """Move the run from queued or waiting to running. Exactly one worker can succeed."""
        async with session_scope(org_id=self.org_id) as session:
            run = await session.scalar(
                select(AgentRun)
                .options(undefer(AgentRun.paused_state))
                .where(AgentRun.id == self.run_id)
                .with_for_update()
            )
            approval = await latest_approval(session, self.run_id)
            # A job belongs to one stretch of the run: from its start, or from one approval.
            if run is None or (approval.id if approval else None) != self._approval_id:
                return None
            await spans.bind_trace(session, run)
            if approval:
                self._approval = approval
                self._iteration, self._cost = run.iterations, run.cost_usd
                self._input_tokens, self._output_tokens = run.input_tokens, run.output_tokens
                self._is_mock = run.is_mock
            if run.status is RunStatus.RUNNING:
                await session.rollback()
                # The queue delivers a job again only after its first worker disappeared.
                # Tools may already have run, so the run is failed rather than repeated.
                await self._finish(
                    RunStatus.FAILED,
                    error=("worker_lost", "The worker stopped before the run finished."),
                )
                return None
            if approval is None:
                ready = run.status is RunStatus.QUEUED
            else:
                settled = approval.status is not ApprovalStatus.PENDING
                ready = run.status is RunStatus.WAITING_APPROVAL and settled
            if not ready:
                return None
            state: AgentState = {
                "messages": [Message("user", run.input)],
                "iterations": 0,
                "total_tokens": 0,
                "stop_reason": None,
            }
            if run.paused_state:
                saved = json.loads(unseal(run.paused_state))
                self._active_before_ms = saved["active_ms"]
                state["messages"] = _MESSAGES.validate_python(saved["messages"])
                state["iterations"] = saved["iterations"]
                state["total_tokens"] = saved["total_tokens"]
            run.status = RunStatus.RUNNING
            run.started_at = run.started_at or datetime.now(UTC)
            run.paused_state = None
            version = await session.get_one(AgentVersion, run.agent_version_id)
            context = ToolContext(
                self.org_id,
                run.project_id,
                self.run_id,
                run.created_by,
                run.agent_id,
                run.thread_id,
            )
            await session.commit()
        return AgentConfig.model_validate(version.config), state, context

    async def _pause(self, pause: Paused, context: ToolContext) -> None:
        """Save the run and its approval together, then give the worker back."""
        call, action, state = pause.needed.call, pause.needed.action, pause.state
        saved = {
            "messages": _MESSAGES.dump_python(state["messages"], mode="json"),
            "iterations": state["iterations"],
            "total_tokens": state["total_tokens"],
            "active_ms": self._active_ms(),
        }
        async with session_scope(org_id=self.org_id) as session:
            await session.execute(
                update(AgentRun)
                .where(AgentRun.id == self.run_id, AgentRun.status == RunStatus.RUNNING)
                .values(
                    status=RunStatus.WAITING_APPROVAL,
                    paused_state=seal(json.dumps(saved).encode()),
                    **self._totals(),
                )
            )
            approval = await add_approval(
                session,
                org_id=self.org_id,
                project_id=context.project_id,
                requested_by=context.user_id,
                kind=ApprovalKind.TOOL_CALL,
                action=action,
                agent_run_id=self.run_id,
            )
            await session.commit()
        await announce(self.run_id, approval, call_id=call.id, name=call.name)
        log.info("run_paused", run_id=str(self.run_id), approval_id=str(approval.id))
        # A request to cancel that arrived while the run was pausing.
        if await events.cancel_requested(self.run_id):
            async with session_scope(org_id=self.org_id) as session:
                cancelled = await cancel_idle_agent_run(session, self.run_id)
                await session.commit()
            if cancelled:
                await events.publish(self.run_id, "run.cancelled")

    def _active_ms(self) -> int:
        """Time spent executing. Waiting for an approval does not count."""
        return self._active_before_ms + round((time.perf_counter() - self._clock) * 1000)

    async def _run_with_limits(
        self, config: AgentConfig, state: AgentState, context: ToolContext
    ) -> str:
        self._clock = time.perf_counter()
        remaining = config.limits.timeout_seconds - self._active_before_ms / 1000
        task = asyncio.create_task(self._run_graph(config, state, context))
        try:
            async with asyncio.timeout(max(remaining, 0)):
                while not task.done():
                    if await events.cancel_requested(self.run_id):
                        raise _Cancelled
                    await asyncio.wait({task}, timeout=_CANCEL_POLL_SECONDS)
            return task.result()
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task

    async def _run_graph(self, config: AgentConfig, state: AgentState, context: ToolContext) -> str:
        spans.enter_run(self.org_id, self.run_id)
        async with session_scope(org_id=self.org_id, user_id=context.user_id) as session:
            candidates = await load_candidates(session, self.org_id, config)
            self._tools = await load_tools(session, context, config)
            # A run that continues after an approval already has these among its messages.
            if self._approval_id is None:
                history = await load_history(
                    session, self.run_id, context.thread_id, config.memory.history_tokens
                )
                memories = await recall(session, context, config)
                state["messages"] = [*memories, *history, *state["messages"]]
        router = ModelRouter(
            config,
            candidates,
            on_text=self._on_text,
            on_attempt=self._on_attempt,
            provider_factory=self._factory,
        )
        graph = build_agent_graph(
            config, [tool.spec for tool in self._tools.values()], router.complete, self._tool
        )
        try:
            # Two graph steps per iteration, plus room for the iteration check to fail cleanly.
            result = await graph.ainvoke(
                state, {"recursion_limit": config.limits.max_iterations * 2 + 5}
            )
        finally:
            try:
                await context.resources.aclose()
            finally:
                await router.aclose()
        return result["messages"][-1].content

    async def _on_text(self, text: str) -> None:
        await events.publish(self.run_id, "text.delta", text=text)

    async def _on_attempt(self, attempt: Attempt) -> None:
        candidate, usage, error = attempt.candidate, attempt.usage, attempt.error
        self._input_tokens += usage.input_tokens
        self._output_tokens += usage.output_tokens
        if attempt.unpriced:
            self._cost = None
        elif self._cost is not None and attempt.cost is not None:
            self._cost += attempt.cost
        self._is_mock = self._is_mock or candidate.kind is ProviderKind.MOCK
        if error is None:
            self._iteration += 1
        iteration = self._iteration + (error is not None)
        async with session_scope(org_id=self.org_id) as session:
            await record_attempt(
                session, attempt, org_id=self.org_id, iteration=iteration, run_id=self.run_id
            )
            await session.commit()
        await events.publish(
            self.run_id,
            "model.failed" if error else "model.completed",
            model=candidate.ref.model,
            provider=candidate.kind,
            iteration=iteration,
            attempt=attempt.number,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            latency_ms=attempt.latency_ms,
            error=error.message if error else None,
        )

    def _check_approval(self, call: ToolCall) -> str | None:
        """Return why the call must not run. Raises ApprovalRequired when nobody decided yet."""
        # A decision covers the one call the run was paused at, which is the first one now.
        decided, self._approval = self._approval, None
        tool = self._tools.get(call.name)
        if tool is None or not tool.requires_approval:
            return None
        try:
            action = tool_action(tool.spec, validate_arguments(tool.spec, call.arguments))
        except ToolError as exc:
            return str(exc)
        if decided is None:
            raise ApprovalRequired(call, action)
        return _refusal(decided, action.digest)

    async def _tool(self, call: ToolCall, iteration: int) -> Message:
        refusal = self._check_approval(call)
        execution_id = uuid4()
        started_at, clock = datetime.now(UTC), time.perf_counter()
        arguments = redact(call.arguments)
        await events.publish(
            self.run_id, "tool.started", call_id=call.id, name=call.name, arguments=arguments
        )
        status = CallStatus.SUCCEEDED
        try:
            # The model chooses a name; only the attached tools decide whether it may run.
            tool = self._tools.get(call.name)
            if tool is None:
                raise ToolError(f"The tool {call.name!r} is not available to this agent.")
            if refusal:
                raise ToolError(refusal)
            with spans.covers(execution_id, SpanKind.TOOL, call.name, expected=(ToolError,)):
                output = (await tool(call.arguments))[:_MAX_TOOL_OUTPUT]
        except ToolError as exc:
            status, output = CallStatus.FAILED, str(exc)
        latency_ms = round((time.perf_counter() - clock) * 1000)
        stored = redact(output)
        async with session_scope(org_id=self.org_id) as session:
            session.add(
                ToolExecution(
                    id=execution_id,
                    organization_id=self.org_id,
                    run_id=self.run_id,
                    iteration=iteration,
                    call_id=call.id[:200],
                    tool_name=call.name[:200],
                    arguments=arguments,
                    output=stored,
                    status=status,
                    latency_ms=latency_ms,
                    started_at=started_at,
                )
            )
            await session.commit()
        await events.publish(
            self.run_id,
            "tool.completed",
            call_id=call.id,
            name=call.name,
            status=status,
            output=stored[:2000],
            latency_ms=latency_ms,
        )
        return Message(
            "tool",
            output,
            tool_call_id=call.id,
            tool_name=call.name,
            is_error=status is CallStatus.FAILED,
        )

    def _totals(self) -> dict[str, Any]:
        return {
            "is_mock": self._is_mock,
            "iterations": self._iteration,
            "input_tokens": self._input_tokens,
            "output_tokens": self._output_tokens,
            "cost_usd": self._cost,
        }

    async def _finish(
        self,
        status: RunStatus,
        *,
        output: str | None = None,
        error: tuple[str, str] | None = None,
    ) -> None:
        code, message = error or (None, None)
        async with session_scope(org_id=self.org_id) as session:
            search_cost, mock_search = await embedding_usage(
                session, EmbeddingInvocation.run_id == self.run_id
            )
            values = self._totals()
            values["is_mock"] = self._is_mock or mock_search
            if self._cost is not None:
                values["cost_usd"] = None if search_cost is None else self._cost + search_cost
            run = await session.scalar(
                update(AgentRun)
                .where(AgentRun.id == self.run_id, AgentRun.status == RunStatus.RUNNING)
                .values(
                    status=status,
                    output=output,
                    error_code=code,
                    error_message=message[:1000] if message else None,
                    finished_at=datetime.now(UTC),
                    **values,
                )
                .returning(AgentRun)
            )
            deliveries = await add_run_event(session, run) if run else []
            await session.commit()
        await events.publish(
            self.run_id, f"run.{status}", output=output, error_code=code, error_message=message
        )
        await send_soon(self.org_id, deliveries)
        log.info("run_finished", run_id=str(self.run_id), status=status, error_code=code)
