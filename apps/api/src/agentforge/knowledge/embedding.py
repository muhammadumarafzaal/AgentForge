"""Embeds texts for a knowledge base, with retries, and records what every call used."""

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.core.db import session_scope
from agentforge.core.logging import redact
from agentforge.core.security import decrypt_secret
from agentforge.execution import spans
from agentforge.gateway.embeddings import (
    EmbeddingProvider,
    EmbeddingRequest,
    build_embedder,
    check_vectors,
)
from agentforge.gateway.pricing import default_price
from agentforge.gateway.types import ErrorKind, ProviderError, ProviderKind
from agentforge.models import (
    CallStatus,
    CatalogModel,
    EmbeddingInvocation,
    KnowledgeBase,
    ModelProviderConfig,
    ProviderCredential,
)
from agentforge.services.usage import record_model_usage

EmbedderFactory = Callable[..., EmbeddingProvider]
_MAX_ATTEMPTS = 3
_MAX_BACKOFF_SECONDS = 30.0


@dataclass(frozen=True)
class EmbeddingTarget:
    """An embedding model with everything needed to call it."""

    org_id: UUID
    # None when the texts belong to no knowledge base.
    knowledge_base_id: UUID | None
    provider_id: UUID
    kind: ProviderKind
    model: str
    dimensions: int
    # US dollars per million tokens, or None when unknown.
    price: Decimal | None
    api_key: str | None = field(default=None, repr=False)
    base_url: str | None = None


async def load_target(session: AsyncSession, base: KnowledgeBase) -> EmbeddingTarget:
    """The model a knowledge base is pinned to."""
    return await load_embedding_model(
        session,
        base.organization_id,
        base.embedding_provider_id,
        base.embedding_model,
        base.dimensions,
        knowledge_base_id=base.id,
    )


async def load_embedding_model(
    session: AsyncSession,
    org_id: UUID,
    provider_id: UUID,
    model: str,
    dimensions: int,
    *,
    knowledge_base_id: UUID | None = None,
) -> EmbeddingTarget:
    row = (
        await session.execute(
            select(ModelProviderConfig, ProviderCredential.encrypted_value, CatalogModel)
            .outerjoin(ProviderCredential, ProviderCredential.provider_id == ModelProviderConfig.id)
            .outerjoin(
                CatalogModel,
                (CatalogModel.provider_id == ModelProviderConfig.id)
                & (CatalogModel.model == model),
            )
            .where(
                ModelProviderConfig.id == provider_id,
                ModelProviderConfig.organization_id == org_id,
                ModelProviderConfig.enabled,
            )
        )
    ).one_or_none()
    if row is None:
        raise ProviderError(
            ErrorKind.INVALID_REQUEST,
            "The embedding provider was removed or disabled.",
        )
    provider, encrypted, catalog = row
    default = default_price(provider.kind, model)
    return EmbeddingTarget(
        org_id=org_id,
        knowledge_base_id=knowledge_base_id,
        provider_id=provider.id,
        kind=provider.kind,
        model=model,
        dimensions=dimensions,
        price=catalog.input_price if catalog else default.input if default else None,
        api_key=decrypt_secret(encrypted) if encrypted else None,
        base_url=provider.base_url,
    )


async def embedding_usage(
    session: AsyncSession, of_run: ColumnElement[bool]
) -> tuple[Decimal | None, bool]:
    """What the searches of a run cost, None when unknown, and whether they used the mock."""
    calls, priced, cost, is_mock = (
        await session.execute(
            select(
                func.count(),
                func.count(EmbeddingInvocation.cost_usd),
                func.coalesce(func.sum(EmbeddingInvocation.cost_usd), 0),
                func.coalesce(
                    func.bool_or(EmbeddingInvocation.provider_kind == ProviderKind.MOCK), False
                ),
            ).where(
                of_run,
                EmbeddingInvocation.status == CallStatus.SUCCEEDED,
            )
        )
    ).one()
    return (cost if priced == calls else None), is_mock


class Embedder:
    """Use as an async context manager, which closes the connection to the provider."""

    def __init__(
        self,
        target: EmbeddingTarget,
        *,
        document_id: UUID | None = None,
        run_id: UUID | None = None,
        node_execution_id: UUID | None = None,
        experiment_result_id: UUID | None = None,
        factory: EmbedderFactory = build_embedder,
    ) -> None:
        self._target = target
        self._document_id = document_id
        self._run_id = run_id
        self._node_execution_id = node_execution_id
        self._experiment_result_id = experiment_result_id
        self._client = factory(target.kind, api_key=target.api_key, base_url=target.base_url)

    async def __aenter__(self) -> "Embedder":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._client.aclose()

    async def embed(
        self, texts: list[str], purpose: Literal["document", "query"]
    ) -> list[list[float]]:
        request = EmbeddingRequest(self._target.model, texts, self._target.dimensions, purpose)
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            started_at, clock = datetime.now(UTC), time.perf_counter()
            tokens: int | None = None
            try:
                result = await self._client.embed(request)
                tokens = result.input_tokens
                check_vectors(request, result.vectors)
            except ProviderError as error:
                error.message = redact(error.message)
                await self._record(request, tokens, started_at, clock, error)
                if not error.retryable or attempt == _MAX_ATTEMPTS:
                    raise
                delay = max(2.0 ** (attempt - 1), error.retry_after or 0)
                await asyncio.sleep(min(delay, _MAX_BACKOFF_SECONDS))
            else:
                await self._record(request, tokens, started_at, clock, None)
                return result.vectors
        raise AssertionError("unreachable")

    async def _record(
        self,
        request: EmbeddingRequest,
        tokens: int | None,
        started_at: datetime,
        clock: float,
        error: ProviderError | None,
    ) -> None:
        target = self._target
        cost = None
        if tokens is not None and target.price is not None:
            cost = tokens * target.price / Decimal(1_000_000)
        async with session_scope(org_id=target.org_id) as session:
            session.add(
                EmbeddingInvocation(
                    organization_id=target.org_id,
                    knowledge_base_id=target.knowledge_base_id,
                    document_id=self._document_id,
                    run_id=self._run_id,
                    node_execution_id=self._node_execution_id,
                    parent_id=spans.current_parent(),
                    started_at=started_at,
                    experiment_result_id=self._experiment_result_id,
                    provider_id=target.provider_id,
                    provider_kind=target.kind,
                    model=target.model,
                    purpose=request.purpose,
                    text_count=len(request.texts),
                    status=CallStatus.FAILED if error else CallStatus.SUCCEEDED,
                    error_code=error.kind if error else None,
                    error_message=error.message[:1000] if error else None,
                    input_tokens=tokens,
                    cost_usd=cost,
                    latency_ms=round((time.perf_counter() - clock) * 1000),
                )
            )
            await record_model_usage(
                session,
                target.org_id,
                input_tokens=tokens or 0,
                output_tokens=0,
                cost=cost,
                unpriced=cost is None and error is None,
            )
            await session.commit()
