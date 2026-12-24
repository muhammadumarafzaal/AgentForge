from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.core.db import session_scope, set_context
from agentforge.core.errors import Forbidden, Unauthenticated
from agentforge.core.permissions import ROLE_PERMISSIONS, Permission, Role
from agentforge.core.security import decode_access_token
from agentforge.models import AuthSession, OrganizationMember, User

ACCESS_COOKIE = "af_access"
REFRESH_COOKIE = "af_refresh"


async def get_session() -> AsyncIterator[AsyncSession]:
    async with session_scope() as session:
        yield session


SessionDep = Annotated[AsyncSession, Depends(get_session)]


@dataclass(frozen=True)
class CurrentUser:
    user: User
    session_id: UUID


async def get_current_user(request: Request, session: SessionDep) -> CurrentUser:
    scheme, _, bearer = request.headers.get("authorization", "").partition(" ")
    token = bearer if scheme.lower() == "bearer" else request.cookies.get(ACCESS_COOKIE)
    identity = decode_access_token(token) if token else None
    if identity is None:
        raise Unauthenticated("Sign in to continue.")
    user_id, session_id = identity
    # Checking the session row makes logout effective immediately, not at token expiry.
    user = await session.scalar(
        select(User)
        .join(AuthSession, AuthSession.user_id == User.id)
        .where(
            User.id == user_id,
            User.is_active,
            AuthSession.id == session_id,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > datetime.now(UTC),
        )
    )
    if user is None:
        raise Unauthenticated("Your session has ended. Sign in again.")
    await set_context(session, user_id=user.id)
    return CurrentUser(user, session_id)


UserDep = Annotated[CurrentUser, Depends(get_current_user)]


@dataclass(frozen=True)
class OrgContext:
    session: AsyncSession
    user: User
    org_id: UUID
    role: Role

    def can(self, permission: Permission) -> bool:
        return permission in ROLE_PERMISSIONS[self.role]


async def get_org_context(
    session: SessionDep, current: UserDep, x_organization_id: Annotated[UUID, Header()]
) -> OrgContext:
    role = await session.scalar(
        select(OrganizationMember.role).where(
            OrganizationMember.organization_id == x_organization_id,
            OrganizationMember.user_id == current.user.id,
        )
    )
    if role is None:
        raise Forbidden("You are not a member of this organization.")
    await set_context(session, org_id=x_organization_id, user_id=current.user.id)
    return OrgContext(session, current.user, x_organization_id, role)


def require(permission: Permission) -> Callable:
    async def dependency(ctx: Annotated[OrgContext, Depends(get_org_context)]) -> OrgContext:
        if not ctx.can(permission):
            raise Forbidden(f"Your role ({ctx.role}) does not allow this action.")
        return ctx

    return dependency


@dataclass(frozen=True)
class PageParams:
    limit: int
    offset: int


def page_params(
    limit: Annotated[int, Query(ge=1, le=100)] = 25, offset: Annotated[int, Query(ge=0)] = 0
) -> PageParams:
    return PageParams(limit, offset)


PageDep = Annotated[PageParams, Depends(page_params)]
