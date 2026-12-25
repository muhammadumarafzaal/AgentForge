"""Which model answers for the assistants. The organization chooses it, and the mock never does."""

from enum import StrEnum
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from agentforge.api.deps import OrgContext
from agentforge.core.errors import Unprocessable
from agentforge.execution.config import AgentConfig, ModelRef, ModelSettings
from agentforge.execution.graph import RunFailed
from agentforge.gateway.types import ProviderKind
from agentforge.models import AssistantSettings, ModelProviderConfig
from agentforge.services.audit import record_audit
from agentforge.services.models import check_models


class Availability(StrEnum):
    READY = "ready"
    # There is no provider, or only the mock provider, which calls no model.
    NO_REAL_PROVIDER = "no_real_provider"
    # There is one, but nobody has chosen a model for the assistants.
    NO_MODEL = "no_model"
    PROVIDER_DISABLED = "provider_disabled"


UNAVAILABLE = {
    Availability.NO_REAL_PROVIDER: "The assistants need a real model provider. The mock provider "
    "calls no model.",
    Availability.NO_MODEL: "An administrator has to choose a model for the assistants first.",
    Availability.PROVIDER_DISABLED: "The model provider of the assistants is disabled.",
}


async def availability(ctx: OrgContext) -> tuple[Availability, ModelRef | None]:
    row = (
        await ctx.session.execute(
            select(AssistantSettings, ModelProviderConfig)
            .join(ModelProviderConfig, ModelProviderConfig.id == AssistantSettings.provider_id)
            .where(AssistantSettings.organization_id == ctx.org_id)
        )
    ).one_or_none()
    if row is not None and row[1].kind is not ProviderKind.MOCK:
        settings, provider = row
        ref = ModelRef(provider_id=provider.id, model=settings.model)
        return (Availability.READY if provider.enabled else Availability.PROVIDER_DISABLED), ref
    real = await ctx.session.scalar(
        select(ModelProviderConfig.id)
        .where(
            ModelProviderConfig.organization_id == ctx.org_id,
            ModelProviderConfig.kind != ProviderKind.MOCK,
        )
        .limit(1)
    )
    return (Availability.NO_MODEL if real else Availability.NO_REAL_PROVIDER), None


async def chosen_model(ctx: OrgContext) -> ModelRef:
    state, ref = await availability(ctx)
    if ref is None or state is not Availability.READY:
        raise RunFailed("assistant_unavailable", UNAVAILABLE[state])
    return ref


async def choose_model(ctx: OrgContext, ref: ModelRef) -> None:
    await check_models(ctx.session, ctx.org_id, AgentConfig(model=ModelSettings(primary=ref)))
    provider = await ctx.session.get_one(ModelProviderConfig, ref.provider_id)
    if provider.kind is ProviderKind.MOCK:
        raise Unprocessable(
            "Choose a model of a real provider. The mock provider calls no model, so it cannot "
            "answer for an assistant.",
            code="mock_model",
        )
    values = {"provider_id": ref.provider_id, "model": ref.model, "updated_by": ctx.user.id}
    await ctx.session.execute(
        insert(AssistantSettings)
        .values(id=uuid4(), organization_id=ctx.org_id, **values)
        .on_conflict_do_update(
            index_elements=[AssistantSettings.organization_id],
            set_=values | {"updated_at": func.now()},
        )
    )
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action="assistant.model_chosen",
        resource_type="organization",
        resource_id=ctx.org_id,
        provider=provider.name,
        model=ref.model,
    )
    await ctx.session.commit()
