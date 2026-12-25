"""Executes one stretch of a workflow run: until it ends, or until it waits for a person."""

import asyncio
import time
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime
from typing import Any
from uuid import UUID

import structlog

from agentforge.core.db import session_scope
from agentforge.core.logging import redact
from agentforge.execution import events
from agentforge.execution.graph import RunFailed
from agentforge.gateway.factory import build_provider
from agentforge.gateway.types import ModelProvider
from agentforge.models import RunStatus
from agentforge.workflows import runs
from agentforge.workflows.checkpoints import open_saver
from agentforge.workflows.compiler import compile_workflow, initial_state, step_limit
from agentforge.workflows.definition import EndNode
from agentforge.workflows.engine import NodeRunner

log = structlog.get_logger()

_POLL_SECONDS = 0.5
_RENEW_SECONDS = 20


class _Cancelled(Exception):
    pass


class _LeaseLost(Exception):
    """Another worker took the run over, so this one must not touch it any more."""


class _Paused(Exception):
    """The run was set aside until a person decides."""


class WorkflowExecutor:
    def __init__(
        self,
        org_id: UUID,
        run_id: UUID,
        provider_factory: Callable[..., ModelProvider] = build_provider,
    ) -> None:
        self.org_id = org_id
        self.run_id = run_id
        self._factory = provider_factory
        self._run: runs.Claimed
        self._lease: datetime | None = None
        # Renewing the lease and setting the run aside happen in different tasks. Both replace it.
        self._lease_lock = asyncio.Lock()
        self._clock = time.perf_counter()

    async def execute(self) -> None:
        async with session_scope(org_id=self.org_id) as session:
            claimed = await runs.claim(session, self.run_id)
        if claimed is None:
            return
        self._run, self._lease = claimed, claimed.lease
        await events.publish(self.run_id, "run.resumed" if claimed.continued else "run.started")
        try:
            output = await self._run_with_limits()
        except _Paused:
            await self._paused()
        except _LeaseLost:
            log.warning("workflow_lease_lost", run_id=str(self.run_id))
        except _Cancelled:
            await self._finish(RunStatus.CANCELLED)
        except TimeoutError:
            seconds = claimed.definition.limits.timeout_seconds
            await self._finish(
                RunStatus.FAILED,
                error=("timeout", f"The run exceeded its {seconds} second time limit."),
            )
        except RunFailed as exc:
            await self._finish(RunStatus.FAILED, error=(exc.code, redact(exc.message)))
        except asyncio.CancelledError:
            # The worker is shutting down. The queue delivers the job to another one, which
            # continues from the last checkpoint.
            await asyncio.shield(self._release())
            raise
        except Exception:
            log.exception("workflow_crashed", run_id=str(self.run_id))
            await self._finish(
                RunStatus.FAILED, error=("internal_error", "The run failed unexpectedly.")
            )
        else:
            await self._finish(RunStatus.SUCCEEDED, output=output)

    def _active_ms(self) -> int:
        """Time spent executing. Waiting for an approval does not count."""
        return self._run.active_ms + round((time.perf_counter() - self._clock) * 1000)

    async def _run_with_limits(self) -> Any:
        remaining = self._run.definition.limits.timeout_seconds - self._run.active_ms / 1000
        renew_at = time.monotonic() + _RENEW_SECONDS
        task = asyncio.create_task(self._run_graph())
        try:
            async with asyncio.timeout(max(remaining, 0)):
                while not task.done():
                    if await events.cancel_requested(self.run_id):
                        raise _Cancelled
                    if time.monotonic() >= renew_at:
                        await self._renew()
                        renew_at = time.monotonic() + _RENEW_SECONDS
                    await asyncio.wait({task}, timeout=_POLL_SECONDS)
            return task.result()
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task

    async def _renew(self) -> None:
        async with self._lease_lock:
            if self._lease is None:
                return
            async with session_scope(org_id=self.org_id) as session:
                self._lease = await runs.renew(session, self.run_id, self._lease)
            if self._lease is None:
                raise _LeaseLost

    async def _set_aside(self) -> bool:
        """Give the run back until a person decides. False if there is already something to do."""
        async with self._lease_lock:
            if self._lease is None:
                raise _LeaseLost
            async with session_scope(org_id=self.org_id) as session:
                paused = await runs.pause(session, self.run_id, self._lease, self._active_ms())
            if paused is None:
                raise _LeaseLost
            if paused:
                self._lease = None
            return paused

    async def _run_graph(self) -> Any:
        definition, context = self._run.definition, self._run.context
        async with session_scope(org_id=self.org_id) as session:
            unsafe = await runs.unsafe_to_repeat(session, context, definition)
        if unsafe:
            names = ", ".join(node.name for node in unsafe)
            raise RunFailed(
                "node_interrupted",
                f"The run stopped while {names} was running, so its action may already have "
                "happened. Check that before you resume the run.",
            )
        config = {
            "configurable": {"thread_id": str(self.run_id)},
            "recursion_limit": step_limit(definition),
        }
        runner = NodeRunner(context, definition, self._factory)
        async with open_saver(self.org_id) as saver:
            graph = compile_workflow(definition, runner, saver)
            # Without new input, LangGraph continues after the last completed step.
            started = await saver.aget_tuple(config) is not None  # type: ignore[arg-type]
            state = None if started else initial_state(self._run.input)
            while True:
                result = await graph.ainvoke(state, config, durability="sync")
                if "__interrupt__" not in result:
                    break
                if await self._set_aside():
                    raise _Paused
                state = None
        ends = [node.id for node in definition.nodes if isinstance(node, EndNode)]
        return next(result["outputs"][end]["output"] for end in ends if end in result["outputs"])

    async def _paused(self) -> None:
        await events.publish(self.run_id, events.WORKFLOW_WAITING)
        # A request to cancel that arrived while the run was pausing.
        if await events.cancel_requested(self.run_id):
            async with session_scope(org_id=self.org_id) as session:
                await runs.cancel_idle(session, self.run_id)

    async def _release(self) -> None:
        if self._lease is None:
            return
        async with session_scope(org_id=self.org_id) as session:
            await runs.release(session, self.run_id, self._lease, self._active_ms())

    async def _finish(
        self, status: RunStatus, *, output: Any = None, error: tuple[str, str] | None = None
    ) -> None:
        if self._lease is None:
            return
        output = redact(output)
        async with session_scope(org_id=self.org_id) as session:
            held = await runs.finish(
                session,
                self.run_id,
                self._lease,
                status,
                active_ms=self._active_ms(),
                output=output,
                error=error,
            )
        if not held:
            return
        code, message = error or (None, None)
        await events.publish(
            self.run_id, f"run.{status}", output=output, error_code=code, error_message=message
        )
        log.info("workflow_finished", run_id=str(self.run_id), status=status, error_code=code)
