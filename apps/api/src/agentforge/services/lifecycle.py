"""Removes what was scheduled for removal: old exports, and organizations their owners deleted."""

from datetime import timedelta
from uuid import UUID

import structlog
from sqlalchemy import delete, select, text

from agentforge.core.db import session_scope
from agentforge.knowledge.storage import get_store
from agentforge.models import DataExport, Document

log = structlog.get_logger()

# Until then an owner can change their mind.
DELETION_DELAY = timedelta(days=7)


async def remove_expired_exports() -> None:
    async with session_scope() as session:
        rows = (
            await session.execute(text("SELECT organization_id, export_id FROM expired_exports()"))
        ).all()
    for org_id, export_id in rows:
        async with session_scope(org_id=org_id) as session:
            export = await session.get(DataExport, export_id)
            if export is None:
                continue
            if export.storage_key:
                await get_store().delete(export.storage_key)
            await session.execute(delete(DataExport).where(DataExport.id == export_id))
            await session.commit()


async def _delete_organization(org_id: UUID) -> None:
    """Files go first. If that fails, the next attempt still finds the rows that name them."""
    async with session_scope(org_id=org_id) as session:
        keys = [
            *await session.scalars(
                select(Document.storage_key).where(Document.organization_id == org_id)
            ),
            *await session.scalars(
                select(DataExport.storage_key).where(
                    DataExport.organization_id == org_id, DataExport.storage_key.is_not(None)
                )
            ),
        ]
    for key in keys:
        await get_store().delete(key)
    async with session_scope() as session:
        deleted = await session.scalar(text("SELECT delete_organization(:id)"), {"id": org_id})
        await session.commit()
    if deleted:
        log.info("organization_deleted", organization_id=str(org_id), files=len(keys))


async def delete_due_organizations() -> None:
    async with session_scope() as session:
        due = list(await session.scalars(text("SELECT * FROM organizations_to_delete()")))
    for org_id in due:
        try:
            await _delete_organization(org_id)
        except Exception:
            # One organization must not keep the others from being deleted.
            log.exception("organization_not_deleted", organization_id=str(org_id))
