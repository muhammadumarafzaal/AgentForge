from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi import APIRouter, Request, Response
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.api.deps import ACCESS_COOKIE, REFRESH_COOKIE, SessionDep, UserDep
from agentforge.api.schemas import (
    LoginIn,
    MembershipOut,
    PasswordChangeIn,
    ProfileIn,
    RegisterIn,
    SessionOut,
    UserOut,
)
from agentforge.core.config import get_settings
from agentforge.core.db import set_context
from agentforge.core.errors import Conflict, Unauthenticated
from agentforge.core.permissions import ROLE_PERMISSIONS
from agentforge.core.redis import enforce_rate_limit
from agentforge.core.security import (
    create_access_token,
    hash_password,
    hash_token,
    new_token,
    verify_password,
)
from agentforge.models import AuthSession, Organization, OrganizationMember, User
from agentforge.services.identity import create_organization

router = APIRouter(prefix="/auth", tags=["auth"])

REFRESH_PATH = "/api/v1/auth"
# Two tabs can refresh at once. The loser presents a token that was replaced moments ago.
ROTATION_GRACE = timedelta(seconds=30)


def _set_cookie(response: Response, name: str, value: str, *, path: str, max_age: int) -> None:
    response.set_cookie(
        name,
        value,
        path=path,
        max_age=max_age,
        httponly=True,
        secure=get_settings().cookie_secure,
        samesite="lax",
    )


def _set_access(response: Response, auth: AuthSession) -> None:
    _set_cookie(
        response,
        ACCESS_COOKIE,
        create_access_token(auth.user_id, auth.id),
        path="/",
        max_age=get_settings().access_token_minutes * 60,
    )


def _set_refresh(response: Response, token: str) -> None:
    _set_cookie(
        response,
        REFRESH_COOKIE,
        token,
        path=REFRESH_PATH,
        max_age=get_settings().session_days * 86400,
    )


def _clear_cookies(response: Response) -> None:
    response.delete_cookie(ACCESS_COOKIE, path="/")
    response.delete_cookie(REFRESH_COOKIE, path=REFRESH_PATH)


def _start_session(session: AsyncSession, response: Response, user: User) -> None:
    token = new_token()
    auth = AuthSession(
        id=uuid4(),
        user_id=user.id,
        refresh_token_hash=hash_token(token),
        expires_at=datetime.now(UTC) + timedelta(days=get_settings().session_days),
    )
    session.add(auth)
    _set_access(response, auth)
    _set_refresh(response, token)


async def _session_out(session: AsyncSession, user: User) -> SessionOut:
    rows = await session.execute(
        select(Organization, OrganizationMember.role)
        .join(OrganizationMember, OrganizationMember.organization_id == Organization.id)
        .where(OrganizationMember.user_id == user.id)
        .order_by(OrganizationMember.created_at)
    )
    return SessionOut(
        user=UserOut.model_validate(user),
        memberships=[
            MembershipOut(
                organization_id=org.id,
                organization_name=org.name,
                role=role,
                permissions=sorted(ROLE_PERMISSIONS[role]),
            )
            for org, role in rows
        ],
    )


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.post("/register", status_code=201)
async def register(
    body: RegisterIn, request: Request, response: Response, session: SessionDep
) -> SessionOut:
    await enforce_rate_limit("register", _client_ip(request), limit=20, window_seconds=3600)
    user = User(
        id=uuid4(), email=body.email, name=body.name, password_hash=hash_password(body.password)
    )
    session.add(user)
    try:
        await session.flush()
    except IntegrityError:
        raise Conflict("An account with this email already exists.", code="email_taken") from None
    await create_organization(
        session, user_id=user.id, name=body.organization_name or f"{body.name}'s organization"
    )
    _start_session(session, response, user)
    await session.commit()
    await session.refresh(user)
    return await _session_out(session, user)


@router.post("/login")
async def login(
    body: LoginIn, request: Request, response: Response, session: SessionDep
) -> SessionOut:
    await enforce_rate_limit("login-ip", _client_ip(request), limit=60, window_seconds=300)
    await enforce_rate_limit("login", hash_token(body.email), limit=10, window_seconds=300)
    user = await session.scalar(select(User).where(User.email == body.email))
    if not verify_password(body.password, user.password_hash if user else None):
        raise Unauthenticated("Incorrect email or password.", code="invalid_credentials")
    assert user is not None  # noqa: S101 - verify_password is False for an unknown user
    if not user.is_active:
        raise Unauthenticated("Incorrect email or password.", code="invalid_credentials")
    _start_session(session, response, user)
    await session.commit()
    await set_context(session, user_id=user.id)
    return await _session_out(session, user)


@router.post("/refresh", status_code=204)
async def refresh(request: Request, response: Response, session: SessionDep) -> None:
    token = request.cookies.get(REFRESH_COOKIE)
    if not token:
        raise Unauthenticated("Sign in to continue.")
    now = datetime.now(UTC)
    token_hash = hash_token(token)
    auth = await session.scalar(
        select(AuthSession)
        .where(
            or_(
                AuthSession.refresh_token_hash == token_hash,
                AuthSession.previous_token_hash == token_hash,
            )
        )
        .with_for_update()
    )
    if auth is None or auth.revoked_at is not None or auth.expires_at <= now:
        raise Unauthenticated("Your session has ended. Sign in again.")

    if auth.refresh_token_hash != token_hash:
        if auth.rotated_at is None or now - auth.rotated_at > ROTATION_GRACE:
            # An old token came back after it was replaced: assume it was stolen.
            auth.revoked_at = now
            await session.commit()
            raise Unauthenticated("Your session has ended. Sign in again.")
        _set_access(response, auth)
        return

    replacement = new_token()
    auth.previous_token_hash = token_hash
    auth.refresh_token_hash = hash_token(replacement)
    auth.rotated_at = now
    await session.commit()
    _set_access(response, auth)
    _set_refresh(response, replacement)


@router.post("/logout", status_code=204)
async def logout(response: Response, session: SessionDep, current: UserDep) -> None:
    await session.execute(
        update(AuthSession)
        .where(AuthSession.id == current.session_id)
        .values(revoked_at=datetime.now(UTC))
    )
    await session.commit()
    _clear_cookies(response)


@router.get("/me")
async def me(session: SessionDep, current: UserDep) -> SessionOut:
    return await _session_out(session, current.user)


@router.patch("/me")
async def update_profile(body: ProfileIn, session: SessionDep, current: UserDep) -> UserOut:
    current.user.name = body.name
    await session.commit()
    return UserOut.model_validate(current.user)


@router.post("/password", status_code=204)
async def change_password(body: PasswordChangeIn, session: SessionDep, current: UserDep) -> None:
    await enforce_rate_limit("password", str(current.user.id), limit=10, window_seconds=300)
    if not verify_password(body.current_password, current.user.password_hash):
        raise Unauthenticated("Current password is incorrect.", code="invalid_credentials")
    current.user.password_hash = hash_password(body.new_password)
    # Changing a password signs out every other device.
    await session.execute(
        update(AuthSession)
        .where(
            AuthSession.user_id == current.user.id,
            AuthSession.id != current.session_id,
            AuthSession.revoked_at.is_(None),
        )
        .values(revoked_at=datetime.now(UTC))
    )
    await session.commit()
