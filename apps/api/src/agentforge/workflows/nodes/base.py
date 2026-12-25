"""What every node type implements."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, ClassVar
from uuid import UUID

from agentforge.execution.actions import Action
from agentforge.gateway.types import ModelProvider
from agentforge.models import Approval, ApprovalKind
from agentforge.workflows.definition import BaseNode, NodeType
from agentforge.workflows.expressions import Scope


class NodeFailed(Exception):
    """An expected failure with a code and a message that is safe to show to the user."""

    def __init__(
        self, code: str, message: str, *, retryable: bool = False, retry_after: float | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.retry_after = retry_after


class NodeWaiting(Exception):
    """The node needs a decision by a person before it can go on. It is then run again."""


@dataclass(frozen=True)
class NodeResult:
    output: dict[str, Any]
    # The outcome that decides which connection the run follows.
    branch: str | None = None
    # The digest of the action a person approved for the next node.
    approved_digest: str | None = None


Decision = Callable[[ApprovalKind, Action, timedelta], Awaitable[Approval]]


@dataclass(frozen=True)
class RunContext:
    org_id: UUID
    project_id: UUID
    run_id: UUID
    # The person the run acts for. None once that account has been deleted.
    user_id: UUID | None


@dataclass(frozen=True)
class NodeContext:
    run: RunContext
    execution_id: UUID
    provider_factory: Callable[..., ModelProvider]
    # Outcomes that may not repeat any more, because their loop reached its limit.
    exhausted: frozenset[str]
    # Set when a person approved exactly the action this node is about to take.
    approved_digest: str | None
    # The action the node after this one will take on an outcome, if it has side effects.
    next_action: Callable[[str], Awaitable[Action | None]]
    # Returns the settled approval of this node. Raises NodeWaiting while there is none.
    decision: Decision


class NodeHandler[N: BaseNode]:
    type: ClassVar[NodeType]
    # Whether the node acts outside of the workflow, so that a reviewer needs to see the action.
    acts: ClassVar[bool] = False

    def resolve(self, node: N, scope: Scope) -> dict[str, Any]:
        """Fill in the templates. The result is recorded and passed to `run`."""
        return {}

    async def action(self, run: RunContext, node: N, inputs: dict[str, Any]) -> Action:
        """The exact action a reviewer sees. Only for nodes that act."""
        raise NotImplementedError

    async def repeatable(self, run: RunContext, node: N) -> bool:
        """Whether running the node again after an interruption cannot do harm."""
        return True

    async def run(self, ctx: NodeContext, node: N, inputs: dict[str, Any]) -> NodeResult:
        raise NotImplementedError
