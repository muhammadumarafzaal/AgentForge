"""Records every attempt to execute a node, for people to read and for a run to resume safely."""

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import undefer

from agentforge.core.db import session_scope
from agentforge.core.logging import redact
from agentforge.core.security import seal, unseal
from agentforge.execution import events
from agentforge.models import NodeExecution, NodeStatus
from agentforge.workflows.definition import BaseNode
from agentforge.workflows.nodes.base import NodeFailed, NodeResult

_MAX_STORED = 20_000


def _printable(value: Any) -> Any:
    """Drop the characters PostgreSQL cannot store in JSON."""
    if isinstance(value, str):
        return value.replace("\0", "").encode("utf-8", "replace").decode()
    if isinstance(value, dict):
        return {_printable(key): _printable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_printable(item) for item in value]
    return value


def for_display(value: Any) -> Any:
    """Redact a payload, and cut it when it is too long to store with every attempt."""
    stored = _printable(redact(value))
    text = json.dumps(stored, ensure_ascii=False, default=str)
    return stored if len(text) <= _MAX_STORED else {"truncated": text[:_MAX_STORED]}


def _seal_result(result: NodeResult) -> bytes:
    fields = [result.output, result.branch, result.approved_digest]
    return seal(json.dumps(fields).encode())


def unseal_result(data: bytes) -> NodeResult:
    return NodeResult(*json.loads(unseal(data)))


class Journal:
    def __init__(self, org_id: UUID, run_id: UUID) -> None:
        self._org_id = org_id
        self._run_id = run_id

    async def latest(self, node_id: str, visit: int) -> NodeExecution | None:
        async with session_scope(org_id=self._org_id) as session:
            return await session.scalar(
                select(NodeExecution)
                .options(undefer(NodeExecution.sealed_result))
                .where(
                    NodeExecution.run_id == self._run_id,
                    NodeExecution.node_id == node_id,
                    NodeExecution.visit == visit,
                )
                .order_by(NodeExecution.attempt.desc())
                .limit(1)
            )

    async def begin(self, node: BaseNode, visit: int, attempt: int, inputs: Any) -> UUID:
        execution_id = uuid4()
        async with session_scope(org_id=self._org_id) as session:
            session.add(
                NodeExecution(
                    id=execution_id,
                    organization_id=self._org_id,
                    run_id=self._run_id,
                    node_id=node.id,
                    node_type=node.type,
                    node_name=node.name,
                    visit=visit,
                    attempt=attempt,
                    status=NodeStatus.RUNNING,
                    input=for_display(inputs),
                    started_at=datetime.now(UTC),
                )
            )
            await session.commit()
        await self._publish(node, NodeStatus.RUNNING, visit=visit, attempt=attempt)
        return execution_id

    async def move(
        self, node: BaseNode, execution_id: UUID, source: NodeStatus, target: NodeStatus
    ) -> None:
        """Switch an unfinished attempt between running and waiting."""
        async with session_scope(org_id=self._org_id) as session:
            await session.execute(
                update(NodeExecution)
                .where(NodeExecution.id == execution_id, NodeExecution.status == source)
                .values(status=target)
            )
            await session.commit()
        await self._publish(node, target)

    async def succeed(self, node: BaseNode, execution_id: UUID, result: NodeResult) -> None:
        await self._end(
            node,
            execution_id,
            NodeStatus.SUCCEEDED,
            output=for_display(result.output),
            sealed_result=_seal_result(result),
        )

    async def fail(
        self, node: BaseNode, execution_id: UUID, status: NodeStatus, error: NodeFailed
    ) -> None:
        await self._end(
            node,
            execution_id,
            status,
            error_code=error.code,
            error_message=_printable(redact(error.message))[:1000],
        )

    async def _end(
        self, node: BaseNode, execution_id: UUID, status: NodeStatus, **values: Any
    ) -> None:
        async with session_scope(org_id=self._org_id) as session:
            execution = await session.get_one(NodeExecution, execution_id)
            now = datetime.now(UTC)
            latency_ms = round((now - execution.started_at).total_seconds() * 1000)
            await session.execute(
                update(NodeExecution)
                .where(NodeExecution.id == execution_id, NodeExecution.status == NodeStatus.RUNNING)
                .values(status=status, finished_at=now, latency_ms=latency_ms, **values)
            )
            await session.commit()
        await self._publish(node, status, latency_ms=latency_ms, error=values.get("error_message"))

    async def _publish(self, node: BaseNode, status: NodeStatus, **data: Any) -> None:
        await events.publish(self._run_id, f"node.{status}", node_id=node.id, **data)
