from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.core.logging import redact
from agentforge.models import AuditLog


def record_audit(
    session: AsyncSession,
    *,
    org_id: UUID,
    actor_id: UUID | None,
    action: str,
    resource_type: str,
    resource_id: UUID | None = None,
    **details: object,
) -> None:
    """Add an audit entry to the current transaction, so it commits with the change itself."""
    session.add(
        AuditLog(
            organization_id=org_id,
            actor_id=actor_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            details=redact(details),
        )
    )
