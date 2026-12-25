"""Taking an organization's data along, and deleting it."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID, uuid4

import structlog
from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy import ColumnElement, select

from agentforge.api.deps import OrgContext, require
from agentforge.api.schemas import DataExportOut, OrganizationDeletionIn, OrganizationOut
from agentforge.core.config import get_settings
from agentforge.core.errors import AppError, Conflict, NotFound, Unauthenticated, Unprocessable
from agentforge.core.permissions import Permission, Role
from agentforge.core.redis import enforce_rate_limit
from agentforge.core.security import verify_password
from agentforge.execution.queue import enqueue_export
from agentforge.knowledge.storage import StorageError, get_store
from agentforge.models import DataExport, ExportStatus, Organization, OrganizationMember, User
from agentforge.services.audit import record_audit
from agentforge.services.email import enqueue_email
from agentforge.services.exports import EXPORT_TTL
from agentforge.services.lifecycle import DELETION_DELAY

log = structlog.get_logger()
router = APIRouter(prefix="/organizations/current", tags=["organizations"])

ManageCtx = Annotated[OrgContext, Depends(require(Permission.ORG_MANAGE))]

# Longer than the time limit of a job. After that, no worker is building the export any more.
_BUILD_TIMEOUT = timedelta(minutes=35)


def _audit(ctx: OrgContext, action: str, **details: object) -> None:
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action=action,
        resource_type="organization",
        resource_id=ctx.org_id,
        **details,
    )


def _out(export: DataExport) -> DataExportOut:
    lost = export.created_at < datetime.now(UTC) - _BUILD_TIMEOUT
    pending = export.status is ExportStatus.PENDING
    return DataExportOut(
        id=export.id,
        status=ExportStatus.FAILED if pending and lost else export.status,
        size_bytes=export.size_bytes,
        created_at=export.created_at,
        expires_at=export.expires_at,
    )


def _own_exports(ctx: OrgContext) -> list[ColumnElement[bool]]:
    return [
        DataExport.organization_id == ctx.org_id,
        DataExport.requested_by == ctx.user.id,
        DataExport.expires_at > datetime.now(UTC),
    ]


@router.get("/exports")
async def list_exports(ctx: ManageCtx) -> list[DataExportOut]:
    """Your own exports. They hold what you may see, so nobody else gets them."""
    exports = await ctx.session.scalars(
        select(DataExport).where(*_own_exports(ctx)).order_by(DataExport.created_at.desc())
    )
    return [_out(export) for export in exports]


@router.post("/exports", status_code=202)
async def request_export(ctx: ManageCtx) -> DataExportOut:
    await enforce_rate_limit("data-export", str(ctx.org_id), limit=5, window_seconds=3600)
    if any(export.status is ExportStatus.PENDING for export in await list_exports(ctx)):
        raise Conflict("An export is already being prepared.", code="export_pending")
    export = DataExport(
        id=uuid4(),
        organization_id=ctx.org_id,
        requested_by=ctx.user.id,
        status=ExportStatus.PENDING,
        expires_at=datetime.now(UTC) + EXPORT_TTL,
    )
    ctx.session.add(export)
    _audit(ctx, "data_export.requested", export_id=str(export.id))
    await ctx.session.commit()
    try:
        await enqueue_export(ctx.org_id, export.id)
    except Exception:
        log.exception("enqueue_failed", export_id=str(export.id))
        export.status = ExportStatus.FAILED
        await ctx.session.commit()
        error = AppError("The export could not be queued. Try again.", code="queue_unavailable")
        error.status_code = 503
        raise error from None
    await ctx.session.refresh(export)
    return _out(export)


@router.get("/exports/{export_id}/download", response_class=StreamingResponse)
async def download_export(export_id: UUID, ctx: ManageCtx) -> StreamingResponse:
    export = await ctx.session.scalar(
        select(DataExport).where(DataExport.id == export_id, *_own_exports(ctx))
    )
    if export is None or export.storage_key is None:
        raise NotFound("This export does not exist or has expired.")
    _audit(ctx, "data_export.downloaded", export_id=str(export.id))
    await ctx.session.commit()
    chunks = get_store().stream(export.storage_key)
    try:
        # An unreadable file has to become an error before the answer starts.
        first = await anext(chunks)
    except StorageError:
        log.exception("export_unreadable", export_id=str(export.id))
        raise AppError("The export could not be read. Create a new one.", code="storage") from None

    async def content() -> AsyncIterator[bytes]:
        yield first
        async for chunk in chunks:
            yield chunk

    return StreamingResponse(
        content(),
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="agentforge-export.zip"',
            "Content-Length": str(export.size_bytes),
            "Cache-Control": "no-store",
        },
    )


async def _tell_owners(ctx: OrgContext, subject: str, text: str) -> None:
    if not get_settings().email_enabled:
        return
    owners = await ctx.session.scalars(
        select(User.email)
        .join(OrganizationMember, OrganizationMember.user_id == User.id)
        .where(
            OrganizationMember.organization_id == ctx.org_id,
            OrganizationMember.role == Role.OWNER,
        )
    )
    for email in owners:
        try:
            await enqueue_email(email, subject, text)
        except Exception:
            log.exception("email_not_queued")


@router.post("/deletion")
async def schedule_deletion(body: OrganizationDeletionIn, ctx: ManageCtx) -> OrganizationOut:
    """Delete the organization with everything in it, after a delay in which it can be undone."""
    await enforce_rate_limit("password", str(ctx.user.id), limit=10, window_seconds=300)
    organization = await ctx.session.get_one(Organization, ctx.org_id, with_for_update=True)
    if body.name != organization.name:
        raise Unprocessable("This is not the name of the organization.", code="wrong_name")
    if not verify_password(body.password, ctx.user.password_hash):
        raise Unauthenticated("The password is incorrect.", code="invalid_credentials")
    if organization.deletion_at is None:
        organization.deletion_at = datetime.now(UTC) + DELETION_DELAY
        _audit(
            ctx, "organization.deletion_scheduled", deletion_at=organization.deletion_at.isoformat()
        )
        await ctx.session.commit()
        await _tell_owners(
            ctx,
            f"{organization.name} will be deleted",
            f"{ctx.user.name} deleted the AgentForge organization {organization.name}.\n\n"
            f"All of its data will be removed after {organization.deletion_at:%Y-%m-%d %H:%M} UTC. "
            "Until then, any owner can stop this under Settings, Organization:\n\n"
            f"{get_settings().web_origin}/settings\n",
        )
    return OrganizationOut.model_validate(organization)


@router.delete("/deletion")
async def cancel_deletion(ctx: ManageCtx) -> OrganizationOut:
    organization = await ctx.session.get_one(Organization, ctx.org_id, with_for_update=True)
    if organization.deletion_at is not None:
        organization.deletion_at = None
        _audit(ctx, "organization.deletion_cancelled")
        await ctx.session.commit()
        await _tell_owners(
            ctx,
            f"{organization.name} will not be deleted",
            f"{ctx.user.name} stopped the deletion of the AgentForge organization "
            f"{organization.name}.\n",
        )
    return OrganizationOut.model_validate(organization)
