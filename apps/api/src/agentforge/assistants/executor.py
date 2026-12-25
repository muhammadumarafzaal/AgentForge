"""Answers one question in a conversation with the assistants.

It uses the same model loop, router, metering and event stream as an agent run. What differs is who
decides about tools: here every call is checked against the rights of the person who asked.
"""

import asyncio
import json
import time
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.assistants.definitions import (
    ASSISTANTS,
    HAND_OVER,
    HISTORY_TOKENS,
    LIMITS,
    MAX_HANDOVERS,
    MAX_OUTPUT_TOKENS,
    Assistant,
)
from agentforge.assistants.settings import chosen_model
from agentforge.assistants.toolkit import (
    AssistantTool,
    Found,
    Turn,
    acting_as,
    call_tool,
    for_model,
)
from agentforge.core.db import session_scope
from agentforge.core.logging import redact
from agentforge.core.permissions import ROLE_PERMISSIONS, Permission
from agentforge.core.security import seal, unseal
from agentforge.execution import events
from agentforge.execution.config import AgentConfig, ModelRef, ModelSettings
from agentforge.execution.graph import AgentState, RunFailed, build_agent_graph
from agentforge.execution.router import Attempt, ModelRouter, load_candidates, record_attempt
from agentforge.execution.tools import ToolError, validate_arguments
from agentforge.gateway.factory import build_provider
from agentforge.gateway.types import Message, ModelProvider, ProviderError, ToolCall
from agentforge.knowledge.chunking import estimate_tokens
from agentforge.models import (
    AssistantKey,
    AssistantProposal,
    AssistantRun,
    AssistantToolCall,
    CallStatus,
    RunStatus,
)

log = structlog.get_logger()

_CANCEL_POLL_SECONDS = 0.5
_MAX_HISTORY_TURNS = 50


class _Cancelled(Exception):
    pass


class _HandedOver(Exception):
    def __init__(self, assistant: Assistant) -> None:
        super().__init__(assistant.key)
        self.assistant = assistant


async def _load_history(session: AsyncSession, turn: Turn, question: str) -> list[Message]:
    """The latest answered turns that fit in the budget, oldest first, and then the question."""
    earlier = list(
        await session.scalars(
            select(AssistantRun)
            .where(
                AssistantRun.thread_id == turn.thread_id,
                AssistantRun.id != turn.run_id,
                AssistantRun.status == RunStatus.SUCCEEDED,
            )
            .order_by(AssistantRun.created_at.desc())
            .limit(_MAX_HISTORY_TURNS)
        )
    )
    drafted: dict[UUID, list[UUID]] = {}
    for run_id, proposal_id in await session.execute(
        select(AssistantProposal.run_id, AssistantProposal.id)
        .where(AssistantProposal.run_id.in_([run.id for run in earlier]))
        .order_by(AssistantProposal.created_at)
    ):
        drafted.setdefault(run_id, []).append(proposal_id)

    budget = HISTORY_TOKENS
    messages = [Message("user", question)]
    for run in earlier:
        asked, answer = unseal(run.question).decode(), unseal(run.answer or b"").decode()
        if proposals := drafted.get(run.id):
            # Without the ids, "make the prompt shorter" could not find the draft it means.
            answer += f"\n[Proposals made in this answer: {', '.join(map(str, proposals))}]"
        budget -= estimate_tokens(asked) + estimate_tokens(answer)
        if budget < 0:
            break
        messages += [Message("assistant", answer), Message("user", asked)]
    return messages[::-1]


class AssistantExecutor:
    def __init__(
        self,
        org_id: UUID,
        user_id: UUID,
        run_id: UUID,
        provider_factory: Callable[..., ModelProvider] = build_provider,
    ) -> None:
        self.org_id = org_id
        self.user_id = user_id
        self.run_id = run_id
        self._factory = provider_factory
        self._turn: Turn
        self._assistant: Assistant
        self._path: list[dict[str, Any]] = []
        self._messages: list[Message] = []
        self._tools: dict[str, AssistantTool] = {}
        self._iteration = 0
        self._input_tokens = 0
        self._output_tokens = 0
        self._cost: Decimal | None = Decimal(0)

    def _session(self) -> Any:
        # The policies show a conversation only to its owner, and that includes the worker.
        return session_scope(org_id=self.org_id, user_id=self.user_id)

    async def execute(self) -> None:
        if not await self._claim():
            return
        await events.publish(self.run_id, "run.started")
        try:
            answer = await self._run_with_limits()
        except _Cancelled:
            await self._finish(RunStatus.CANCELLED)
        except TimeoutError:
            message = f"The answer took longer than {LIMITS.timeout_seconds} seconds."
            await self._finish(RunStatus.FAILED, error=("timeout", message))
        except RunFailed as exc:
            await self._finish(RunStatus.FAILED, error=(exc.code, exc.message))
        except ProviderError as exc:
            await self._finish(RunStatus.FAILED, error=(exc.kind, exc.message))
        except asyncio.CancelledError:
            # The worker is shutting down. Record the outcome, then let the shutdown proceed.
            error = ("worker_stopped", "The worker stopped before the answer was finished.")
            await asyncio.shield(self._finish(RunStatus.FAILED, error=error))
            raise
        except Exception:
            log.exception("assistant_crashed", run_id=str(self.run_id))
            error = ("internal_error", "The answer failed unexpectedly.")
            await self._finish(RunStatus.FAILED, error=error)
        else:
            await self._finish(RunStatus.SUCCEEDED, answer=answer)

    async def _claim(self) -> bool:
        """Move the turn from queued to running. Exactly one worker can succeed."""
        async with self._session() as session:
            run = await session.scalar(
                select(AssistantRun).where(AssistantRun.id == self.run_id).with_for_update()
            )
            if run is None:
                return False
            if run.status is RunStatus.RUNNING:
                await session.rollback()
                # The queue delivers a job again only after its first worker disappeared.
                error = ("worker_lost", "The worker stopped before the answer was finished.")
                self._cost = None
                await self._finish(RunStatus.FAILED, error=error)
                return False
            if run.status is not RunStatus.QUEUED:
                return False
            run.status = RunStatus.RUNNING
            run.started_at = datetime.now(UTC)
            self._turn = Turn(self.org_id, self.user_id, self.run_id, run.thread_id)
            self._path = list(run.path)
            self._assistant = ASSISTANTS[AssistantKey(run.path[-1]["assistant"])]
            self._messages = await _load_history(session, self._turn, unseal(run.question).decode())
            await session.commit()
        return True

    async def _run_with_limits(self) -> str:
        task = asyncio.create_task(self._answer())
        try:
            async with asyncio.timeout(LIMITS.timeout_seconds):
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

    async def _answer(self) -> str:
        async with acting_as(self.org_id, self.user_id) as ctx:
            granted = ROLE_PERMISSIONS[ctx.role]
            model = await chosen_model(ctx)
        if Permission.AGENTS_RUN not in granted:
            raise RunFailed("access_lost", "Your role no longer allows you to ask assistants.")
        while True:
            self._tools = self._assistant.tools_for(granted)
            try:
                answer = await self._ask(self._assistant, model)
            except _HandedOver as handed_over:
                await self._select(handed_over.assistant)
                continue
            if not answer.strip():
                raise RunFailed("empty_answer", "The model returned no answer.")
            return answer

    async def _ask(self, assistant: Assistant, model: ModelRef) -> str:
        """Run the model loop of one assistant. The limits cover the whole turn."""
        config = AgentConfig(
            system_prompt=assistant.prompt,
            model=ModelSettings(primary=model, max_output_tokens=MAX_OUTPUT_TOKENS),
            limits=LIMITS,
        )
        async with self._session() as session:
            candidates = await load_candidates(session, self.org_id, config)
        router = ModelRouter(
            config,
            candidates,
            on_text=self._on_text,
            on_attempt=self._on_attempt,
            provider_factory=self._factory,
        )
        specs = [HAND_OVER, *(tool.spec for tool in self._tools.values())]
        graph = build_agent_graph(config, specs, router.complete, self._tool)
        state: AgentState = {
            "messages": self._messages,
            "iterations": self._iteration,
            "total_tokens": self._input_tokens + self._output_tokens,
            "stop_reason": None,
        }
        try:
            result = await graph.ainvoke(state, {"recursion_limit": LIMITS.max_iterations * 2 + 5})
        finally:
            await router.aclose()
        answer: str = result["messages"][-1].content
        return answer

    async def _select(self, assistant: Assistant) -> None:
        self._assistant = assistant
        self._path.append({"assistant": assistant.key, "version": assistant.version})
        async with self._session() as session:
            await session.execute(
                update(AssistantRun).where(AssistantRun.id == self.run_id).values(path=self._path)
            )
            await session.commit()
        await events.publish(self.run_id, "assistant.selected", assistant=assistant.key)

    async def _on_text(self, text: str) -> None:
        await events.publish(self.run_id, "text.delta", text=text)

    async def _on_attempt(self, attempt: Attempt) -> None:
        usage, error = attempt.usage, attempt.error
        self._input_tokens += usage.input_tokens
        self._output_tokens += usage.output_tokens
        if attempt.unpriced:
            self._cost = None
        elif self._cost is not None and attempt.cost is not None:
            self._cost += attempt.cost
        if error is None:
            self._iteration += 1
        async with self._session() as session:
            await record_attempt(
                session,
                attempt,
                org_id=self.org_id,
                iteration=self._iteration + (error is not None),
                assistant_run_id=self.run_id,
            )
            await session.commit()
        await events.publish(
            self.run_id,
            "model.failed" if error else "model.completed",
            model=attempt.candidate.ref.model,
            attempt=attempt.number,
            error=error.message if error else None,
        )

    def _next_assistant(self, call: ToolCall) -> Assistant:
        chosen = ASSISTANTS[validate_arguments(HAND_OVER, call.arguments)["assistant"]]
        if chosen is self._assistant:
            raise ToolError("You are this assistant. Answer the request yourself.")
        if len(self._path) > MAX_HANDOVERS:
            raise ToolError("This request was already handed over. Answer it as well as you can.")
        return chosen

    async def _tool(self, call: ToolCall, iteration: int) -> Message:
        started_at, clock = datetime.now(UTC), time.perf_counter()
        arguments = redact(call.arguments)
        chosen: Assistant | None = None
        found = Found(None)
        status = CallStatus.SUCCEEDED
        await events.publish(
            self.run_id, "tool.started", call_id=call.id, name=call.name, arguments=arguments
        )
        try:
            if call.name == HAND_OVER.name:
                chosen = self._next_assistant(call)
                output = f"Handed over to {chosen.name}."
            elif tool := self._tools.get(call.name):
                found = await call_tool(tool, self._turn, call.arguments)
                output = for_model(call.name, found)
            else:
                raise ToolError(f"There is no tool {call.name!r} that you can use here.")
        except ToolError as exc:
            status, output = CallStatus.FAILED, str(exc)
        latency_ms = round((time.perf_counter() - clock) * 1000)
        stored = redact(output)
        content = {"arguments": arguments, "output": stored, "citations": found.citations}
        async with self._session() as session:
            session.add(
                AssistantToolCall(
                    organization_id=self.org_id,
                    run_id=self.run_id,
                    user_id=self.user_id,
                    assistant=self._assistant.key,
                    iteration=iteration,
                    call_id=call.id[:200],
                    tool_name=call.name[:200],
                    status=status,
                    content=seal(json.dumps(content, default=str).encode()),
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
        if found.proposal_id:
            await events.publish(self.run_id, "proposal.created", proposal_id=found.proposal_id)
        if chosen is not None:
            raise _HandedOver(chosen)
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
        answer: str | None = None,
        error: tuple[str, str] | None = None,
    ) -> None:
        code, message = error or (None, None)
        async with self._session() as session:
            await session.execute(
                update(AssistantRun)
                .where(AssistantRun.id == self.run_id, AssistantRun.status == RunStatus.RUNNING)
                .values(
                    status=status,
                    answer=None if answer is None else seal(answer.encode()),
                    error_code=code,
                    error_message=message[:1000] if message else None,
                    iterations=self._iteration,
                    input_tokens=self._input_tokens,
                    output_tokens=self._output_tokens,
                    cost_usd=self._cost,
                    finished_at=datetime.now(UTC),
                )
            )
            await session.commit()
        await events.publish(
            self.run_id, f"run.{status}", output=answer, error_code=code, error_message=message
        )
        log.info("assistant_finished", run_id=str(self.run_id), status=status, error_code=code)
