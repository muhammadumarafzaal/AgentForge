"""Executes one queued agent run from start to a terminal state."""

import asyncio
import time
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import structlog
from sqlalchemy import update

from agentforge.core.db import session_scope
from agentforge.core.logging import redact
from agentforge.execution import events
from agentforge.execution.config import AgentConfig
from agentforge.execution.graph import AgentState, RunFailed, build_agent_graph
from agentforge.execution.memory import load_history, recall
from agentforge.execution.router import Attempt, ModelRouter, load_candidates
from agentforge.execution.toolbox import BoundTool, ToolContext, load_tools
from agentforge.execution.tools import ToolError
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
    CallStatus,
    ModelInvocation,
    RunStatus,
    ToolExecution,
)

log = structlog.get_logger()

_CANCEL_POLL_SECONDS = 0.5
_MAX_TOOL_OUTPUT = 20_000


class _Cancelled(Exception):
    pass


class RunExecutor:
    def __init__(
        self,
        org_id: UUID,
        run_id: UUID,
        provider_factory: Callable[..., ModelProvider] = build_provider,
    ) -> None:
        self.org_id = org_id
        self.run_id = run_id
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
        config, user_input, context = claimed
        await events.publish(self.run_id, "run.started")
        try:
            output = await self._run_with_limits(config, user_input, context)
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

    async def _claim(self) -> tuple[AgentConfig, str, ToolContext] | None:
        """Move the run from queued to running. Exactly one worker can succeed."""
        async with session_scope(org_id=self.org_id) as session:
            row = (
                await session.execute(
                    update(AgentRun)
                    .where(AgentRun.id == self.run_id, AgentRun.status == RunStatus.QUEUED)
                    .values(status=RunStatus.RUNNING, started_at=datetime.now(UTC))
                    .returning(
                        AgentRun.agent_version_id,
                        AgentRun.input,
                        AgentRun.project_id,
                        AgentRun.created_by,
                        AgentRun.agent_id,
                        AgentRun.thread_id,
                    )
                )
            ).one_or_none()
            if row is None:
                run = await session.get(AgentRun, self.run_id)
                if run is not None and run.status is RunStatus.RUNNING:
                    # The queue delivers a job again only after its first worker disappeared.
                    # Tools may already have run, so the run is failed rather than repeated.
                    await self._finish(
                        RunStatus.FAILED,
                        error=("worker_lost", "The worker stopped before the run finished."),
                    )
                return None
            version = await session.get_one(AgentVersion, row.agent_version_id)
            await session.commit()
        context = ToolContext(
            self.org_id, row.project_id, self.run_id, row.created_by, row.agent_id, row.thread_id
        )
        return AgentConfig.model_validate(version.config), row.input, context

    async def _run_with_limits(
        self, config: AgentConfig, user_input: str, context: ToolContext
    ) -> str:
        task = asyncio.create_task(self._run_graph(config, user_input, context))
        try:
            async with asyncio.timeout(config.limits.timeout_seconds):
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

    async def _run_graph(self, config: AgentConfig, user_input: str, context: ToolContext) -> str:
        async with session_scope(org_id=self.org_id, user_id=context.user_id) as session:
            candidates = await load_candidates(session, self.org_id, config)
            self._tools = await load_tools(session, context, config)
            history = await load_history(
                session, self.run_id, context.thread_id, config.memory.history_tokens
            )
            memories = await recall(session, context, config)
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
        state: AgentState = {
            "messages": [*memories, *history, Message("user", user_input)],
            "iterations": 0,
            "total_tokens": 0,
            "stop_reason": None,
        }
        try:
            # Two graph steps per iteration, plus room for the iteration check to fail cleanly.
            result = await graph.ainvoke(
                state, {"recursion_limit": config.limits.max_iterations * 2 + 5}
            )
        finally:
            await router.aclose()
        return result["messages"][-1].content

    async def _on_text(self, text: str) -> None:
        await events.publish(self.run_id, "text.delta", text=text)

    async def _on_attempt(self, attempt: Attempt) -> None:
        candidate, usage, error = attempt.candidate, attempt.usage, attempt.error
        self._input_tokens += usage.input_tokens
        self._output_tokens += usage.output_tokens
        used_tokens = bool(usage.input_tokens or usage.output_tokens)
        if attempt.cost is None and (used_tokens or error is None):
            self._cost = None
        elif self._cost is not None and attempt.cost is not None:
            self._cost += attempt.cost
        self._is_mock = self._is_mock or candidate.kind is ProviderKind.MOCK
        if error is None:
            self._iteration += 1
        iteration = self._iteration + (error is not None)
        async with session_scope(org_id=self.org_id) as session:
            session.add(
                ModelInvocation(
                    organization_id=self.org_id,
                    run_id=self.run_id,
                    provider_id=candidate.ref.provider_id,
                    provider_kind=candidate.kind,
                    model=candidate.ref.model,
                    iteration=iteration,
                    attempt=attempt.number,
                    status=CallStatus.FAILED if error else CallStatus.SUCCEEDED,
                    stop_reason=attempt.stop_reason,
                    error_code=error.kind if error else None,
                    error_message=error.message[:1000] if error else None,
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                    cached_input_tokens=usage.cached_input_tokens,
                    cost_usd=attempt.cost,
                    latency_ms=attempt.latency_ms,
                    started_at=attempt.started_at,
                )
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

    async def _tool(self, call: ToolCall, iteration: int) -> Message:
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
            if tool.requires_approval:
                raise ToolError(f"The tool {call.name!r} needs an approval, which was not given.")
            output = (await tool(call.arguments))[:_MAX_TOOL_OUTPUT]
        except ToolError as exc:
            status, output = CallStatus.FAILED, str(exc)
        latency_ms = round((time.perf_counter() - clock) * 1000)
        stored = redact(output)
        async with session_scope(org_id=self.org_id) as session:
            session.add(
                ToolExecution(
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

    async def _finish(
        self,
        status: RunStatus,
        *,
        output: str | None = None,
        error: tuple[str, str] | None = None,
    ) -> None:
        code, message = error or (None, None)
        async with session_scope(org_id=self.org_id) as session:
            search_cost, mock_search = await embedding_usage(session, self.run_id)
            total = None
            if self._cost is not None and search_cost is not None:
                total = self._cost + search_cost
            await session.execute(
                update(AgentRun)
                .where(AgentRun.id == self.run_id, AgentRun.status == RunStatus.RUNNING)
                .values(
                    status=status,
                    output=output,
                    error_code=code,
                    error_message=message[:1000] if message else None,
                    is_mock=self._is_mock or mock_search,
                    iterations=self._iteration,
                    input_tokens=self._input_tokens,
                    output_tokens=self._output_tokens,
                    cost_usd=total,
                    finished_at=datetime.now(UTC),
                )
            )
            await session.commit()
        await events.publish(
            self.run_id, f"run.{status}", output=output, error_code=code, error_message=message
        )
        log.info("run_finished", run_id=str(self.run_id), status=status, error_code=code)
