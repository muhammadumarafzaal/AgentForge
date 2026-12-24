from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.core.db import set_context
from agentforge.core.permissions import Role
from agentforge.models import Organization, OrganizationMember, Workspace
from agentforge.services.audit import record_audit


async def create_organization(session: AsyncSession, *, user_id: UUID, name: str) -> Organization:
    """Create an organization with its owner and a default workspace.

    Leaves the session bound to the new organization, because RLS only accepts rows for the
    current one.
    """
    org = Organization(id=uuid4(), name=name)
    await set_context(session, org_id=org.id, user_id=user_id)
    session.add(org)
    await session.flush()
    session.add(OrganizationMember(organization_id=org.id, user_id=user_id, role=Role.OWNER))
    session.add(Workspace(organization_id=org.id, name="Default"))
    record_audit(
        session,
        org_id=org.id,
        actor_id=user_id,
        action="organization.created",
        resource_type="organization",
        resource_id=org.id,
        name=name,
    )
    await session.flush()
    return org
