from typing import Any

from agentforge.core.db import session_scope
from agentforge.execution.config import AgentConfig, RetryPolicy
from agentforge.execution.router import Attempt, ModelRouter, load_candidates, record_attempt
from agentforge.gateway.types import Message, ProviderError, StopReason
from agentforge.workflows.definition import LlmNode, NodeType
from agentforge.workflows.expressions import Scope, render
from agentforge.workflows.nodes.base import NodeContext, NodeFailed, NodeHandler, NodeResult

_MAX_SYSTEM_PROMPT = 50_000


async def _ignore_text(_: str) -> None:
    """The node's result is used as a whole, so there is no use for partial text."""


class LlmHandler(NodeHandler[LlmNode]):
    """One model call through the same router as agents, without tools."""

    type = NodeType.LLM

    def resolve(self, node: LlmNode, scope: Scope) -> dict[str, Any]:
        return {
            "system_prompt": render(node.config.system_prompt, scope),
            "prompt": render(node.config.prompt, scope),
        }

    async def run(self, ctx: NodeContext, node: LlmNode, inputs: dict[str, Any]) -> NodeResult:
        if len(inputs["system_prompt"]) > _MAX_SYSTEM_PROMPT:
            raise NodeFailed("prompt_too_long", "The system prompt is too long.")
        # The node's own retry policy applies, so the router tries each model once.
        config = AgentConfig(
            system_prompt=inputs["system_prompt"],
            model=node.config.model,
            retry=RetryPolicy(max_attempts=1),
        )
        org_id = ctx.run.org_id

        async def record(attempt: Attempt) -> None:
            async with session_scope(org_id=org_id) as session:
                await record_attempt(
                    session,
                    attempt,
                    org_id=org_id,
                    iteration=1,
                    node_execution_id=ctx.execution_id,
                )
                await session.commit()

        async with session_scope(org_id=org_id) as session:
            candidates = await load_candidates(session, org_id, config)
        router = ModelRouter(
            config,
            candidates,
            on_text=_ignore_text,
            on_attempt=record,
            provider_factory=ctx.provider_factory,
        )
        try:
            completed = await router.complete([Message("user", inputs["prompt"])], [])
        except ProviderError as error:
            raise NodeFailed(
                error.kind, error.message, retryable=error.retryable, retry_after=error.retry_after
            ) from None
        finally:
            await router.aclose()
        if completed.stop_reason is StopReason.MAX_TOKENS:
            raise NodeFailed(
                "output_limit", "The model reached its output token limit before finishing."
            )
        return NodeResult({"text": completed.message.content})
