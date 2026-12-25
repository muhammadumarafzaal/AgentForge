import csv
import io
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Response
from pydantic import AwareDatetime
from sqlalchemy import Select, func, or_, select

from agentforge.api.deps import OrgContext, PageDep, SessionDep, UserDep, require
from agentforge.api.schemas import (
    AuditLogOut,
    InvitationAcceptIn,
    InvitationCreatedOut,
    InvitationIn,
    InvitationOut,
    MemberOut,
    OrganizationIn,
    OrganizationOut,
    Page,
    RoleIn,
)
from agentforge.core.config import get_settings
from agentforge.core.db import set_context
from agentforge.core.errors import Conflict, Forbidden, NotFound, Unprocessable
from agentforge.core.permissions import Permission, Role, can_assign
from agentforge.core.redis import enforce_rate_limit
from agentforge.core.security import hash_token, new_token
from agentforge.models import AuditLog, Invitation, Organization, OrganizationMember, User
from agentforge.services.audit import record_audit
from agentforge.services.email import enqueue_email
from agentforge.services.identity import create_organization

router = APIRouter(prefix="/organizations", tags=["organizations"])

INVITATION_TTL = timedelta(days=7)
MAX_EXPORT = 10_000

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]
ManageCtx = Annotated[OrgContext, Depends(require(Permission.ORG_MANAGE))]
MembersCtx = Annotated[OrgContext, Depends(require(Permission.MEMBERS_MANAGE))]
AuditCtx = Annotated[OrgContext, Depends(require(Permission.AUDIT_READ))]


@router.post("", status_code=201)
async def create(body: OrganizationIn, session: SessionDep, current: UserDep) -> OrganizationOut:
    org = await create_organization(session, user_id=current.user.id, name=body.name)
    await session.commit()
    await session.refresh(org)
    return OrganizationOut.model_validate(org)


@router.patch("/current")
async def rename(body: OrganizationIn, ctx: ManageCtx) -> OrganizationOut:
    org = await ctx.session.get_one(Organization, ctx.org_id)
    org.name = body.name
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action="organization.renamed",
        resource_type="organization",
        resource_id=org.id,
        name=body.name,
    )
    await ctx.session.commit()
    return OrganizationOut.model_validate(org)


@router.get("/current/members")
async def list_members(ctx: ReadCtx) -> list[MemberOut]:
    rows = await ctx.session.execute(
        select(OrganizationMember, User)
        .join(User, User.id == OrganizationMember.user_id)
        .where(OrganizationMember.organization_id == ctx.org_id)
        .order_by(OrganizationMember.created_at)
    )
    return [
        MemberOut(
            user_id=user.id,
            email=user.email,
            name=user.name,
            role=member.role,
            joined_at=member.created_at,
        )
        for member, user in rows
    ]


async def _editable_member(ctx: OrgContext, user_id: UUID) -> OrganizationMember:
    member = await ctx.session.scalar(
        select(OrganizationMember).where(
            OrganizationMember.organization_id == ctx.org_id,
            OrganizationMember.user_id == user_id,
        )
    )
    if member is None:
        raise NotFound("Member not found.")
    if not can_assign(ctx.role, member.role):
        raise Forbidden("You cannot change a member with a higher role.")
    return member


async def _ensure_other_owner(ctx: OrgContext, member: OrganizationMember) -> None:
    """Lock the owner rows so two concurrent changes cannot remove the last owner."""
    if member.role is not Role.OWNER:
        return
    owners = await ctx.session.scalars(
        select(OrganizationMember.user_id)
        .where(
            OrganizationMember.organization_id == ctx.org_id,
            OrganizationMember.role == Role.OWNER,
        )
        .order_by(OrganizationMember.id)
        .with_for_update()
    )
    if not set(owners) - {member.user_id}:
        raise Conflict("An organization needs at least one owner.", code="last_owner")


@router.patch("/current/members/{user_id}", status_code=204)
async def change_role(user_id: UUID, body: RoleIn, ctx: MembersCtx) -> None:
    member = await _editable_member(ctx, user_id)
    if not can_assign(ctx.role, body.role):
        raise Forbidden("You cannot grant a role higher than your own.")
    if body.role is not Role.OWNER:
        await _ensure_other_owner(ctx, member)
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action="member.role_changed",
        resource_type="user",
        resource_id=user_id,
        previous=member.role,
        role=body.role,
    )
    member.role = body.role
    await ctx.session.commit()


@router.delete("/current/members/{user_id}", status_code=204)
async def remove_member(user_id: UUID, ctx: ReadCtx) -> None:
    # Anyone may leave; removing someone else needs the members permission.
    if user_id != ctx.user.id and not ctx.can(Permission.MEMBERS_MANAGE):
        raise Forbidden(f"Your role ({ctx.role}) does not allow this action.")
    member = await _editable_member(ctx, user_id)
    await _ensure_other_owner(ctx, member)
    await ctx.session.delete(member)
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action="member.removed",
        resource_type="user",
        resource_id=user_id,
    )
    await ctx.session.commit()


@router.get("/current/invitations")
async def list_invitations(ctx: MembersCtx) -> list[InvitationOut]:
    rows = await ctx.session.scalars(
        select(Invitation)
        .where(
            Invitation.organization_id == ctx.org_id,
            Invitation.accepted_at.is_(None),
            Invitation.revoked_at.is_(None),
            Invitation.expires_at > datetime.now(UTC),
        )
        .order_by(Invitation.created_at.desc())
    )
    return [InvitationOut.model_validate(row) for row in rows]


@router.post("/current/invitations", status_code=201)
async def invite(body: InvitationIn, ctx: MembersCtx) -> InvitationCreatedOut:
    if not can_assign(ctx.role, body.role):
        raise Forbidden("You cannot grant a role higher than your own.")
    # Each invitation may send an email to an address of the sender's choice.
    await enforce_rate_limit("invite", str(ctx.org_id), limit=50, window_seconds=3600)
    already = await ctx.session.scalar(
        select(OrganizationMember.id)
        .join(User, User.id == OrganizationMember.user_id)
        .where(OrganizationMember.organization_id == ctx.org_id, User.email == body.email)
    )
    if already:
        raise Conflict("This person is already a member.", code="already_member")
    # The organization id lets the accept endpoint set the tenant before it reads the row.
    token = f"{ctx.org_id.hex}.{new_token()}"
    invitation = Invitation(
        id=uuid4(),
        organization_id=ctx.org_id,
        email=body.email,
        role=body.role,
        token_hash=hash_token(token),
        invited_by=ctx.user.id,
        expires_at=datetime.now(UTC) + INVITATION_TTL,
    )
    ctx.session.add(invitation)
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action="invitation.created",
        resource_type="invitation",
        resource_id=invitation.id,
        email=body.email,
        role=body.role,
    )
    await ctx.session.commit()
    await ctx.session.refresh(invitation)
    settings = get_settings()
    accept_url = f"{settings.web_origin}/invite#{token}"
    if settings.email_enabled:
        organization = await ctx.session.get_one(Organization, ctx.org_id)
        await enqueue_email(
            body.email,
            f"Join {organization.name} on AgentForge",
            f"{ctx.user.name} invited you to join {organization.name} on AgentForge.\n\n"
            f"To accept, open this link within {INVITATION_TTL.days} days and sign in with this "
            f"email address:\n\n{accept_url}\n",
        )
    return InvitationCreatedOut(
        **InvitationOut.model_validate(invitation).model_dump(),
        accept_url=accept_url,
        emailed=settings.email_enabled,
    )


@router.delete("/current/invitations/{invitation_id}", status_code=204)
async def revoke_invitation(invitation_id: UUID, ctx: MembersCtx) -> None:
    invitation = await ctx.session.scalar(
        select(Invitation).where(
            Invitation.id == invitation_id, Invitation.organization_id == ctx.org_id
        )
    )
    if invitation is None or invitation.accepted_at is not None:
        raise NotFound("Invitation not found.")
    invitation.revoked_at = datetime.now(UTC)
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action="invitation.revoked",
        resource_type="invitation",
        resource_id=invitation.id,
    )
    await ctx.session.commit()


@router.post("/invitations/accept")
async def accept_invitation(
    body: InvitationAcceptIn, session: SessionDep, current: UserDep
) -> OrganizationOut:
    await enforce_rate_limit("invite-accept", str(current.user.id), limit=20, window_seconds=300)
    invalid = NotFound("This invitation is invalid or has expired.", code="invalid_invitation")
    try:
        org_id = UUID(body.token.partition(".")[0])
    except ValueError:
        raise invalid from None
    await set_context(session, org_id=org_id, user_id=current.user.id)
    invitation = await session.scalar(
        select(Invitation)
        .where(
            Invitation.organization_id == org_id,
            Invitation.token_hash == hash_token(body.token),
            Invitation.accepted_at.is_(None),
            Invitation.revoked_at.is_(None),
            Invitation.expires_at > datetime.now(UTC),
        )
        .with_for_update()
    )
    if invitation is None:
        raise invalid
    if invitation.email != current.user.email:
        raise Forbidden("This invitation was sent to a different email address.")
    existing = await session.scalar(
        select(OrganizationMember.id).where(
            OrganizationMember.organization_id == org_id,
            OrganizationMember.user_id == current.user.id,
        )
    )
    if existing is None:
        session.add(
            OrganizationMember(
                organization_id=org_id, user_id=current.user.id, role=invitation.role
            )
        )
    invitation.accepted_at = datetime.now(UTC)
    record_audit(
        session,
        org_id=org_id,
        actor_id=current.user.id,
        action="invitation.accepted",
        resource_type="invitation",
        resource_id=invitation.id,
    )
    await session.commit()
    return OrganizationOut.model_validate(await session.get_one(Organization, org_id))


@dataclass(frozen=True)
class AuditFilter:
    # A whole action such as "agent.created", or the part before the dot.
    action: Annotated[str | None, Query(max_length=80)] = None
    actor_id: UUID | None = None
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None


FilterDep = Annotated[AuditFilter, Depends()]


def _audit_entries(ctx: OrgContext, wanted: AuditFilter) -> Select[AuditLog, str | None]:
    query = (
        select(AuditLog, User.name)
        .outerjoin(User, User.id == AuditLog.actor_id)
        .where(AuditLog.organization_id == ctx.org_id)
        .order_by(AuditLog.created_at.desc(), AuditLog.id)
    )
    if wanted.action:
        query = query.where(
            or_(
                AuditLog.action == wanted.action,
                AuditLog.action.startswith(f"{wanted.action}.", autoescape=True),
            )
        )
    if wanted.actor_id:
        query = query.where(AuditLog.actor_id == wanted.actor_id)
    if wanted.since:
        query = query.where(AuditLog.created_at >= wanted.since)
    if wanted.until:
        query = query.where(AuditLog.created_at < wanted.until)
    return query


@router.get("/current/audit-logs")
async def list_audit_logs(ctx: AuditCtx, page: PageDep, wanted: FilterDep) -> Page[AuditLogOut]:
    query = _audit_entries(ctx, wanted)
    total = await ctx.session.scalar(
        select(func.count()).select_from(query.with_only_columns(AuditLog.id).subquery())
    )
    rows = await ctx.session.execute(query.limit(page.limit).offset(page.offset))
    return Page(
        items=[
            AuditLogOut(
                id=entry.id,
                action=entry.action,
                resource_type=entry.resource_type,
                resource_id=entry.resource_id,
                actor_name=actor,
                details=entry.details,
                created_at=entry.created_at,
            )
            for entry, actor in rows
        ],
        total=total or 0,
        limit=page.limit,
        offset=page.offset,
    )


def _csv_cell(value: object) -> str:
    """Spreadsheets run a cell that looks like a formula, and people choose some of the values."""
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


@router.get("/current/audit-logs/export", response_class=Response)
async def export_audit_logs(ctx: AuditCtx, wanted: FilterDep) -> Response:
    """The filtered entries as CSV, newest first."""
    await enforce_rate_limit("audit-export", str(ctx.org_id), limit=10, window_seconds=60)
    query = _audit_entries(ctx, wanted).limit(MAX_EXPORT + 1)
    entries = (await ctx.session.execute(query)).all()
    if len(entries) > MAX_EXPORT:
        raise Unprocessable(
            f"An export holds at most {MAX_EXPORT:,} entries. Choose a shorter period.",
            code="export_too_large",
        )
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action="audit_log.exported",
        resource_type="organization",
        resource_id=ctx.org_id,
        entries=len(entries),
    )
    await ctx.session.commit()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["time", "action", "actor", "resource_type", "resource_id", "details"])
    for entry, actor in entries:
        cells = (
            entry.created_at.isoformat(),
            entry.action,
            actor,
            entry.resource_type,
            entry.resource_id,
            json.dumps(entry.details, ensure_ascii=False),
        )
        writer.writerow([_csv_cell(cell) for cell in cells])
    return Response(
        buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="audit-log.csv"'},
    )
