from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.core.errors import Unprocessable
from agentforge.execution.config import AgentConfig
from agentforge.gateway.types import CAPABILITIES
from agentforge.models import CatalogModel, ModelProviderConfig


async def check_models(session: AsyncSession, org_id: UUID, config: AgentConfig) -> None:
    """Checks that need the database: the models exist here and accept the chosen settings."""
    settings = config.model
    for index, ref in enumerate(settings.candidates):
        kind = await session.scalar(
            select(ModelProviderConfig.kind)
            .join(CatalogModel, CatalogModel.provider_id == ModelProviderConfig.id)
            .where(
                ModelProviderConfig.id == ref.provider_id,
                ModelProviderConfig.organization_id == org_id,
                CatalogModel.model == ref.model,
            )
        )
        if kind is None:
            raise Unprocessable(
                f"The model {ref.model} is not in your catalog.", code="unknown_model"
            )
        # Fallbacks may support less; the router leaves out what they do not accept.
        if index == 0:
            supports = CAPABILITIES[kind]
            if settings.temperature is not None and not supports.temperature:
                raise Unprocessable(
                    f"{kind} models do not accept a temperature.", code="unsupported_setting"
                )
            if settings.effort is not None and not supports.effort:
                raise Unprocessable(
                    f"{kind} models do not accept an effort level.", code="unsupported_setting"
                )
