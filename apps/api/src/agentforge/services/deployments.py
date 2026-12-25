from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.models import Deployment, DeploymentRevision, DeploymentStatus


def live_revisions() -> Select[UUID]:
    """The ids of the revisions that answer calls: the latest one of each deployment."""
    newest = (
        select(func.max(DeploymentRevision.number))
        .where(DeploymentRevision.deployment_id == Deployment.id)
        .correlate(Deployment)
        .scalar_subquery()
    )
    return select(DeploymentRevision.id).join(
        Deployment,
        (Deployment.id == DeploymentRevision.deployment_id) & (DeploymentRevision.number == newest),
    )


async def live_revision(session: AsyncSession, deployment_id: UUID) -> DeploymentRevision:
    revision = await session.scalar(
        select(DeploymentRevision)
        .where(DeploymentRevision.deployment_id == deployment_id)
        .order_by(DeploymentRevision.number.desc())
        .limit(1)
    )
    if revision is None:
        raise RuntimeError("A deployment is created together with its first revision")
    return revision


async def has_active_deployment(session: AsyncSession, agent_id: UUID) -> bool:
    found = await session.scalar(
        select(Deployment.id)
        .where(Deployment.agent_id == agent_id, Deployment.status == DeploymentStatus.ACTIVE)
        .limit(1)
    )
    return found is not None
