"""Calls models with retries, fallback and cost-aware ordering, and records every attempt."""

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.core.logging import redact
from agentforge.core.security import decrypt_secret
from agentforge.execution import spans
from agentforge.execution.config import AgentConfig, ModelRef
from agentforge.execution.output_schema import output_problem
from agentforge.gateway.factory import build_provider
from agentforge.gateway.pricing import Price, estimate_cost
from agentforge.gateway.types import (
    CAPABILITIES,
    Completed,
    ErrorKind,
    Message,
    ModelProvider,
    ModelRequest,
    ProviderError,
    ProviderKind,
    StopReason,
    TextDelta,
    ToolSpec,
    Usage,
)
from agentforge.models import (
    CallStatus,
    CatalogModel,
    ModelInvocation,
    ModelProviderConfig,
    ProviderCredential,
    SpanKind,
)
from agentforge.services.usage import record_model_usage

_MAX_BACKOFF_SECONDS = 60.0


@dataclass(frozen=True)
class Candidate:
    ref: ModelRef
    kind: ProviderKind
    price: Price | None
    # Kept out of repr so a credential cannot reach a traceback or log line.
    api_key: str | None = field(default=None, repr=False)
    base_url: str | None = None


@dataclass(frozen=True)
class Attempt:
    candidate: Candidate
    number: int
    started_at: datetime
    latency_ms: int
    usage: Usage
    cost: Decimal | None
    stop_reason: str | None = None
    error: ProviderError | None = None
    id: UUID = field(default_factory=uuid4)

    @property
    def unpriced(self) -> bool:
        """Whether the call may have cost something, but nobody knows how much."""
        used_tokens = bool(self.usage.input_tokens or self.usage.output_tokens)
        return self.cost is None and (used_tokens or self.error is None)


async def record_attempt(
    session: AsyncSession,
    attempt: Attempt,
    *,
    org_id: UUID,
    iteration: int,
    run_id: UUID | None = None,
    node_execution_id: UUID | None = None,
    experiment_result_id: UUID | None = None,
    assistant_run_id: UUID | None = None,
) -> None:
    """Store an attempt of an agent run, a workflow node, a judge or an assistant, and meter it."""
    candidate, usage, error = attempt.candidate, attempt.usage, attempt.error
    record = ModelInvocation(
        id=attempt.id,
        organization_id=org_id,
        run_id=run_id,
        node_execution_id=node_execution_id,
        experiment_result_id=experiment_result_id,
        assistant_run_id=assistant_run_id,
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
    session.add(record)
    await record_model_usage(
        session,
        org_id,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cost=attempt.cost,
        unpriced=attempt.unpriced,
    )


def _sort_key(candidate: Candidate) -> tuple[bool, Decimal]:
    price = candidate.price
    return price is None, price.input + price.output if price else Decimal(0)


async def load_candidates(
    session: AsyncSession, org_id: UUID, config: AgentConfig
) -> list[Candidate]:
    """Resolve the configured models. Disabled or deleted providers are skipped."""
    candidates = []
    for ref in config.model.candidates:
        row = (
            await session.execute(
                select(ModelProviderConfig, ProviderCredential.encrypted_value, CatalogModel)
                .outerjoin(
                    ProviderCredential, ProviderCredential.provider_id == ModelProviderConfig.id
                )
                .outerjoin(
                    CatalogModel,
                    (CatalogModel.provider_id == ModelProviderConfig.id)
                    & (CatalogModel.model == ref.model),
                )
                .where(
                    ModelProviderConfig.id == ref.provider_id,
                    ModelProviderConfig.organization_id == org_id,
                    ModelProviderConfig.enabled,
                )
            )
        ).one_or_none()
        if row is None:
            continue
        provider, encrypted, catalog = row
        price = None
        if catalog and catalog.input_price is not None and catalog.output_price is not None:
            price = Price(catalog.input_price, catalog.output_price, catalog.cached_input_price)
        candidates.append(
            Candidate(
                ref,
                provider.kind,
                price,
                decrypt_secret(encrypted) if encrypted else None,
                provider.base_url,
            )
        )
    if config.model.routing == "lowest_cost":
        candidates.sort(key=_sort_key)
    return candidates


class ModelRouter:
    def __init__(
        self,
        config: AgentConfig,
        candidates: list[Candidate],
        *,
        on_text: Callable[[str], Awaitable[None]],
        on_attempt: Callable[[Attempt], Awaitable[None]],
        provider_factory: Callable[..., ModelProvider] = build_provider,
    ) -> None:
        self._config = config
        self._candidates = candidates
        self._on_text = on_text
        self._on_attempt = on_attempt
        self._factory = provider_factory
        self._clients: dict[UUID, ModelProvider] = {}

    async def aclose(self) -> None:
        for client in self._clients.values():
            await client.aclose()

    def _client(self, candidate: Candidate) -> ModelProvider:
        key = candidate.ref.provider_id
        if key not in self._clients:
            self._clients[key] = self._factory(
                candidate.kind, api_key=candidate.api_key, base_url=candidate.base_url
            )
        return self._clients[key]

    def _request(
        self, candidate: Candidate, messages: list[Message], tools: list[ToolSpec]
    ) -> ModelRequest:
        settings = self._config.model
        supports = CAPABILITIES[candidate.kind]
        # A fallback on another provider may not accept a setting the primary does.
        return ModelRequest(
            model=candidate.ref.model,
            messages=messages,
            system=self._config.system_prompt,
            tools=tools,
            max_output_tokens=settings.max_output_tokens,
            temperature=settings.temperature if supports.temperature else None,
            effort=settings.effort if supports.effort else None,
            output_schema=self._config.output_schema,
        )

    async def complete(self, messages: list[Message], tools: list[ToolSpec]) -> Completed:
        if not self._candidates:
            raise ProviderError(
                ErrorKind.INVALID_REQUEST, "No enabled model provider is available for this agent."
            )
        retry = self._config.retry
        last_error: ProviderError | None = None
        for candidate in self._candidates:
            for number in range(1, retry.max_attempts + 1):
                try:
                    return await self._attempt(candidate, number, messages, tools)
                except _Interrupted as exc:
                    # Text already reached the user, so repeating the call would duplicate it.
                    raise exc.error from None
                except ProviderError as error:
                    last_error = error
                    if error.kind is ErrorKind.REFUSED:
                        raise
                    if not error.retryable:
                        break
                    if number < retry.max_attempts:
                        await asyncio.sleep(self._delay(number, error))
        assert last_error is not None  # noqa: S101 - every candidate ended with an error
        raise last_error

    def _delay(self, attempt: int, error: ProviderError) -> float:
        backoff = self._config.retry.backoff_seconds * 2 ** (attempt - 1)
        jittered = backoff * random.uniform(0.5, 1)  # noqa: S311 - not security sensitive
        return min(max(jittered, error.retry_after or 0), _MAX_BACKOFF_SECONDS)

    async def _attempt(
        self, candidate: Candidate, number: int, messages: list[Message], tools: list[ToolSpec]
    ) -> Completed:
        attempt_id = uuid4()
        started_at, clock = datetime.now(UTC), time.perf_counter()
        streamed = False
        schema = self._config.output_schema

        async def record(usage: Usage, **outcome: object) -> None:
            await self._on_attempt(
                Attempt(
                    candidate,
                    number,
                    started_at,
                    round((time.perf_counter() - clock) * 1000),
                    usage,
                    estimate_cost(candidate.price, usage),
                    id=attempt_id,
                    **outcome,  # type: ignore[arg-type]
                )
            )

        try:
            completed: Completed | None = None
            model = candidate.ref.model
            about = {"agentforge.provider": candidate.kind, "agentforge.attempt": number}
            with spans.covers(attempt_id, SpanKind.MODEL, model, about, expected=(ProviderError,)):
                async for event in self._client(candidate).stream(
                    self._request(candidate, messages, tools)
                ):
                    if not isinstance(event, TextDelta):
                        completed = event
                    elif schema is None:
                        streamed = True
                        await self._on_text(event.text)
            if completed is None:
                raise ProviderError(ErrorKind.BAD_OUTPUT, "The provider returned no response.")
            if (
                schema is not None
                and completed.stop_reason is StopReason.END
                and (problem := output_problem(schema, completed.message.content))
            ):
                raise ProviderError(ErrorKind.BAD_OUTPUT, problem, usage=completed.usage)
        except ProviderError as error:
            error.message = redact(error.message)
            await record(error.usage, error=error)
            if streamed:
                raise _Interrupted(error) from None
            raise
        await record(completed.usage, stop_reason=completed.stop_reason)
        if schema is not None and completed.message.content:
            # Held back until now, so an answer that fails validation is retried unseen.
            await self._on_text(completed.message.content)
        return completed


class _Interrupted(Exception):
    def __init__(self, error: ProviderError) -> None:
        super().__init__(error.message)
        self.error = error
