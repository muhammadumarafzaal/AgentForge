from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from agentforge.api.deps import OrgContext, require
from agentforge.api.schemas import (
    ModelIn,
    ModelOut,
    ModelPriceIn,
    ProviderIn,
    ProviderKindOut,
    ProviderOut,
    ProviderPatch,
)
from agentforge.core.errors import Conflict, NotFound, Unprocessable
from agentforge.core.logging import redact
from agentforge.core.permissions import Permission
from agentforge.core.redis import enforce_rate_limit
from agentforge.core.security import decrypt_secret, encrypt_secret
from agentforge.gateway.factory import build_provider, check_base_url
from agentforge.gateway.mock import MOCK_MODEL
from agentforge.gateway.pricing import default_price
from agentforge.gateway.types import CAPABILITIES, ModelInfo, ProviderError, ProviderKind
from agentforge.models import CatalogModel, HealthStatus, ModelProviderConfig, ProviderCredential
from agentforge.services.audit import record_audit

router = APIRouter(tags=["providers"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]
ManageCtx = Annotated[OrgContext, Depends(require(Permission.PROVIDERS_MANAGE))]


def _audit(ctx: OrgContext, action: str, provider_id: UUID, **details: object) -> None:
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action=action,
        resource_type="provider",
        resource_id=provider_id,
        **details,
    )


async def _get(ctx: OrgContext, provider_id: UUID) -> ModelProviderConfig:
    provider = await ctx.session.scalar(
        select(ModelProviderConfig).where(
            ModelProviderConfig.id == provider_id, ModelProviderConfig.organization_id == ctx.org_id
        )
    )
    if provider is None:
        raise NotFound("Provider not found.")
    return provider


async def _credential(ctx: OrgContext, provider_id: UUID) -> ProviderCredential | None:
    return await ctx.session.scalar(
        select(ProviderCredential).where(
            ProviderCredential.provider_id == provider_id,
            ProviderCredential.organization_id == ctx.org_id,
        )
    )


def _checked_url(kind: ProviderKind, base_url: str | None) -> str | None:
    if not CAPABILITIES[kind].custom_base_url:
        if base_url:
            raise Unprocessable("This provider does not accept a custom address.")
        return None
    try:
        return check_base_url(base_url or "")
    except ValueError as exc:
        raise Unprocessable(str(exc), code="base_url_not_allowed") from None


async def _list(ctx: OrgContext, provider_id: UUID | None = None) -> list[ProviderOut]:
    count = (
        select(func.count())
        .where(CatalogModel.provider_id == ModelProviderConfig.id)
        .scalar_subquery()
    )
    query = (
        select(ModelProviderConfig, ProviderCredential.last_four, count)
        .outerjoin(ProviderCredential, ProviderCredential.provider_id == ModelProviderConfig.id)
        .where(ModelProviderConfig.organization_id == ctx.org_id)
        .order_by(ModelProviderConfig.created_at)
    )
    if provider_id:
        query = query.where(ModelProviderConfig.id == provider_id)
    return [
        ProviderOut(
            id=p.id,
            name=p.name,
            kind=p.kind,
            base_url=p.base_url,
            enabled=p.enabled,
            key_last_four=last_four,
            health=p.health,
            health_message=p.health_message,
            health_checked_at=p.health_checked_at,
            model_count=models,
            created_at=p.created_at,
        )
        for p, last_four, models in await ctx.session.execute(query)
    ]


async def _add_models(
    ctx: OrgContext, provider: ModelProviderConfig, models: list[ModelInfo]
) -> None:
    """Add models the catalog does not have yet. Existing rows keep their edited prices."""
    rows: list[dict[str, Any]] = []
    for model in models:
        price = model.price or default_price(provider.kind, model.id)
        rows.append(
            {
                "id": uuid4(),
                "organization_id": ctx.org_id,
                "provider_id": provider.id,
                "model": model.id[:200],
                "display_name": model.display_name[:200],
                "context_window": model.context_window,
                "input_price": price.input if price else None,
                "output_price": price.output if price else None,
                "cached_input_price": price.cached_input if price else None,
            }
        )
    if rows:
        await ctx.session.execute(
            insert(CatalogModel)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["provider_id", "model"])
        )


@router.get("/providers/kinds")
async def list_kinds(_: ReadCtx) -> list[ProviderKindOut]:
    return [
        ProviderKindOut(
            kind=kind,
            temperature=c.temperature,
            effort=c.effort,
            requires_key=c.requires_key,
            custom_base_url=c.custom_base_url,
            embeddings=c.embeddings,
        )
        for kind, c in CAPABILITIES.items()
    ]


@router.get("/providers")
async def list_providers(ctx: ReadCtx) -> list[ProviderOut]:
    return await _list(ctx)


@router.post("/providers", status_code=201)
async def create_provider(body: ProviderIn, ctx: ManageCtx) -> ProviderOut:
    needs_key = CAPABILITIES[body.kind].requires_key
    if needs_key and body.api_key is None:
        raise Unprocessable("This provider needs an API key.", code="api_key_required")
    if not needs_key and body.api_key is not None:
        raise Unprocessable("This provider does not use an API key.")
    provider = ModelProviderConfig(
        id=uuid4(),
        organization_id=ctx.org_id,
        name=body.name,
        kind=body.kind,
        base_url=_checked_url(body.kind, body.base_url),
    )
    ctx.session.add(provider)
    try:
        await ctx.session.flush()
    except IntegrityError:
        raise Conflict("A provider with this name already exists.", code="name_taken") from None
    if body.api_key is not None:
        _store_key(ctx, provider.id, body.api_key.get_secret_value(), None)
    if body.kind is ProviderKind.MOCK:
        provider.health = HealthStatus.HEALTHY
        await _add_models(ctx, provider, [ModelInfo(MOCK_MODEL, "Mock (no model is called)")])
    _audit(ctx, "provider.created", provider.id, name=body.name, kind=body.kind)
    await ctx.session.commit()
    return (await _list(ctx, provider.id))[0]


def _store_key(
    ctx: OrgContext, provider_id: UUID, key: str, existing: ProviderCredential | None
) -> None:
    if existing is None:
        existing = ProviderCredential(organization_id=ctx.org_id, provider_id=provider_id)
        ctx.session.add(existing)
    existing.encrypted_value = encrypt_secret(key)
    existing.last_four = key[-4:]
    existing.created_by = ctx.user.id


@router.patch("/providers/{provider_id}")
async def update_provider(provider_id: UUID, body: ProviderPatch, ctx: ManageCtx) -> ProviderOut:
    provider = await _get(ctx, provider_id)
    if body.name is not None:
        provider.name = body.name
    if body.enabled is not None:
        provider.enabled = body.enabled
    if body.base_url is not None:
        provider.base_url = _checked_url(provider.kind, body.base_url)
    if body.api_key is not None:
        if not CAPABILITIES[provider.kind].requires_key:
            raise Unprocessable("This provider does not use an API key.")
        _store_key(
            ctx, provider.id, body.api_key.get_secret_value(), await _credential(ctx, provider.id)
        )
    if body.api_key is not None or body.base_url is not None:
        provider.health = HealthStatus.UNKNOWN
        provider.health_message = None
    _audit(
        ctx,
        "provider.updated",
        provider.id,
        fields=sorted(body.model_dump(exclude_none=True)),
    )
    try:
        await ctx.session.commit()
    except IntegrityError:
        raise Conflict("A provider with this name already exists.", code="name_taken") from None
    return (await _list(ctx, provider.id))[0]


@router.delete("/providers/{provider_id}", status_code=204)
async def delete_provider(provider_id: UUID, ctx: ManageCtx) -> None:
    provider = await _get(ctx, provider_id)
    _audit(ctx, "provider.deleted", provider.id, name=provider.name)
    await ctx.session.delete(provider)
    await ctx.session.commit()


@router.post("/providers/{provider_id}/check")
async def check_provider(provider_id: UUID, ctx: ManageCtx) -> ProviderOut:
    """Verify the credential by listing models, and add any new ones to the catalog."""
    await enforce_rate_limit("provider-check", str(ctx.org_id), limit=20, window_seconds=60)
    provider = await _get(ctx, provider_id)
    credential = await _credential(ctx, provider_id)
    key = decrypt_secret(credential.encrypted_value) if credential else None
    # End the transaction so no connection is held during the outbound call.
    await ctx.session.commit()
    models: list[ModelInfo] = []
    error: str | None = None
    try:
        client = build_provider(provider.kind, api_key=key, base_url=provider.base_url)
        try:
            models = await client.list_models()
        finally:
            await client.aclose()
    except ProviderError as exc:
        error = redact(exc.message)[:500]
    provider.health = HealthStatus.UNHEALTHY if error else HealthStatus.HEALTHY
    provider.health_message = error
    provider.health_checked_at = datetime.now(UTC)
    await _add_models(ctx, provider, models)
    await ctx.session.commit()
    return (await _list(ctx, provider.id))[0]


@router.get("/models")
async def list_models(ctx: ReadCtx, provider_id: UUID | None = None) -> list[ModelOut]:
    query = select(CatalogModel).where(CatalogModel.organization_id == ctx.org_id)
    if provider_id:
        query = query.where(CatalogModel.provider_id == provider_id)
    rows = await ctx.session.scalars(query.order_by(CatalogModel.model))
    return [ModelOut.model_validate(row) for row in rows]


@router.post("/models", status_code=201)
async def add_model(body: ModelIn, ctx: ManageCtx) -> ModelOut:
    await _get(ctx, body.provider_id)
    model = CatalogModel(
        id=uuid4(), organization_id=ctx.org_id, display_name=body.model, **body.model_dump()
    )
    ctx.session.add(model)
    try:
        await ctx.session.commit()
    except IntegrityError:
        raise Conflict("This model is already in the catalog.", code="name_taken") from None
    return ModelOut.model_validate(model)


@router.patch("/models/{model_id}")
async def set_price(model_id: UUID, body: ModelPriceIn, ctx: ManageCtx) -> ModelOut:
    model = await ctx.session.scalar(
        select(CatalogModel).where(
            CatalogModel.id == model_id, CatalogModel.organization_id == ctx.org_id
        )
    )
    if model is None:
        raise NotFound("Model not found.")
    model.input_price = body.input_price
    model.output_price = body.output_price
    model.cached_input_price = body.cached_input_price
    _audit(ctx, "model.price_changed", model.provider_id, model=model.model)
    await ctx.session.commit()
    return ModelOut.model_validate(model)
