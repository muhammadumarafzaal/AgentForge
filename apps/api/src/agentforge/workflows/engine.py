"""Executes single nodes: attempts, retries, time limits and approvals."""

import asyncio
import json
from collections.abc import Callable
from datetime import timedelta
from uuid import UUID

import structlog
from langgraph.types import interrupt
from sqlalchemy import select

from agentforge.core.db import session_scope
from agentforge.execution import spans
from agentforge.execution.actions import Action
from agentforge.execution.graph import RunFailed
from agentforge.gateway.types import ModelProvider
from agentforge.models import Approval, ApprovalKind, ApprovalStatus, NodeStatus
from agentforge.services.approvals import add_approval, announce
from agentforge.workflows.compiler import Visit
from agentforge.workflows.definition import BaseNode, WorkflowDefinition
from agentforge.workflows.expressions import ExpressionError
from agentforge.workflows.journal import Journal, unseal_result
from agentforge.workflows.nodes import HANDLERS
from agentforge.workflows.nodes.base import (
    Decision,
    NodeContext,
    NodeFailed,
    NodeResult,
    NodeWaiting,
    RunContext,
)
from agentforge.workflows.validation import Graph

log = structlog.get_logger()

_MAX_BACKOFF_SECONDS = 60.0
_MAX_OUTPUT = 1_000_000


class NodeRunner:
    def __init__(
        self,
        run: RunContext,
        definition: WorkflowDefinition,
        provider_factory: Callable[..., ModelProvider],
    ) -> None:
        self._run = run
        self._graph = Graph.of(definition)
        self._factory = provider_factory
        self._journal = Journal(run.org_id, run.run_id)

    async def __call__(self, visit: Visit) -> NodeResult:
        """Run a node until it succeeds, has to wait, or has used up its attempts."""
        node = visit.node
        latest = await self._journal.latest(node.id, visit.number)
        if latest and latest.status is NodeStatus.SUCCEEDED and latest.sealed_result:
            # The worker stopped between this result and the next checkpoint.
            return unseal_result(latest.sealed_result)
        waiting = latest if latest and latest.status is NodeStatus.WAITING else None
        first = waiting.attempt if waiting else (latest.attempt + 1 if latest else 1)
        last = first + node.retry.max_attempts - 1
        for attempt in range(first, last + 1):
            try:
                return await self._attempt(visit, attempt, waiting.id if waiting else None)
            except NodeFailed as error:
                if not error.retryable or attempt == last:
                    raise RunFailed(error.code, f"{node.name}: {error.message}") from None
                backoff = node.retry.backoff_seconds * 2 ** (attempt - first)
                await asyncio.sleep(min(max(backoff, error.retry_after or 0), _MAX_BACKOFF_SECONDS))
            waiting = None
        raise AssertionError("unreachable")

    async def _attempt(self, visit: Visit, attempt: int, waiting: UUID | None) -> NodeResult:
        node, journal = visit.node, self._journal
        handler = HANDLERS[node.type]
        unresolved = None
        try:
            inputs = handler.resolve(node, visit.scope)
        except ExpressionError as error:
            inputs, unresolved = {}, NodeFailed("expression_error", str(error))
        if waiting:
            execution_id = waiting
            await journal.move(node, execution_id, NodeStatus.WAITING, NodeStatus.RUNNING)
        else:
            execution_id = await journal.begin(node, visit.number, attempt, inputs)
        spans.enter_step(self._run.org_id, execution_id)
        context = NodeContext(
            run=self._run,
            execution_id=execution_id,
            provider_factory=self._factory,
            exhausted=visit.exhausted,
            approved_digest=visit.approved_digest,
            next_action=lambda branch: self._next_action(visit, branch),
            decision=self._decision(node, execution_id),
        )
        status = NodeStatus.FAILED
        try:
            if unresolved:
                raise unresolved
            approved = visit.approved_digest
            if approved:
                action = await handler.action(self._run, node, inputs)
                if action.digest != approved:
                    raise NodeFailed(
                        "approval_mismatch", "The action differs from the approved one."
                    )
            async with asyncio.timeout(node.timeout_seconds):
                result = await handler.run(context, node, inputs)
            if len(json.dumps(result.output)) > _MAX_OUTPUT:
                raise NodeFailed("output_too_large", "The output of this node is too large.")
        except NodeWaiting:
            await journal.move(node, execution_id, NodeStatus.RUNNING, NodeStatus.WAITING)
            interrupt({"node_id": node.id})
            raise AssertionError("interrupt() returned without a resume value") from None
        except asyncio.CancelledError:
            stopped = NodeFailed("interrupted", "The node was stopped before it finished.")
            await asyncio.shield(journal.fail(node, execution_id, NodeStatus.INTERRUPTED, stopped))
            raise
        except TimeoutError:
            # Something with side effects may have happened, so only a person can repeat it.
            repeatable = await handler.repeatable(self._run, node)
            status = NodeStatus.FAILED if repeatable else NodeStatus.INTERRUPTED
            failure = NodeFailed(
                "node_timeout",
                f"It exceeded its {node.timeout_seconds} second time limit.",
                retryable=repeatable,
            )
        except ExpressionError as error:
            failure = NodeFailed("expression_error", str(error))
        except NodeFailed as error:
            failure = error
        except Exception:
            log.exception("node_crashed", run_id=str(self._run.run_id), node_id=node.id)
            failure = NodeFailed("internal_error", "The node failed unexpectedly.")
        else:
            await journal.succeed(node, execution_id, result)
            return result
        await journal.fail(node, execution_id, status, failure)
        raise failure

    async def _next_action(self, visit: Visit, branch: str) -> Action | None:
        """What the node behind an outcome will do, given everything that is known now."""
        for edge in self._graph.outgoing(visit.node.id):
            if edge.branch == branch:
                target = self._graph.nodes[edge.target]
                handler = HANDLERS[target.type]
                if handler.acts:
                    return await handler.action(
                        self._run, target, handler.resolve(target, visit.scope)
                    )
        return None

    def _decision(self, node: BaseNode, execution_id: UUID) -> Decision:
        async def decision(kind: ApprovalKind, action: Action, expires_in: timedelta) -> Approval:
            async with session_scope(org_id=self._run.org_id) as session:
                approval = await session.scalar(
                    select(Approval).where(Approval.node_execution_id == execution_id)
                )
                if approval is None:
                    approval = await add_approval(
                        session,
                        org_id=self._run.org_id,
                        project_id=self._run.project_id,
                        requested_by=self._run.user_id,
                        kind=kind,
                        action=action,
                        workflow_run_id=self._run.run_id,
                        node_execution_id=execution_id,
                        expires_in=expires_in,
                    )
                    await session.commit()
                    await announce(self._run.run_id, approval, node_id=node.id)
            if approval.status is ApprovalStatus.PENDING:
                raise NodeWaiting
            return approval

        return decision
