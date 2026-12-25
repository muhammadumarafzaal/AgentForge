from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Request, Response
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.api.deps import ACCESS_COOKIE, REFRESH_COOKIE, SessionDep, UserDep
from agentforge.api.schemas import (
    AuthOptionsOut,
    DeviceOut,
    LoginIn,
    MembershipOut,
    PasswordChangeIn,
    PasswordForgotIn,
    PasswordResetIn,
    ProfileIn,
    RegisterIn,
    SessionOut,
    UserOut,
)
from agentforge.core.config import get_settings
from agentforge.core.db import set_context
from agentforge.core.errors import Conflict, NotFound, Unauthenticated
from agentforge.core.permissions import ROLE_PERMISSIONS
from agentforge.core.redis import enforce_rate_limit
from agentforge.core.security import (
    create_access_token,
    hash_password,
    hash_token,
    matches_fingerprint,
    new_token,
    read_reset_token,
    verify_password,
)
from agentforge.execution.queue import get_queue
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


def _start_session(session: AsyncSession, request: Request, response: Response, user: User) -> None:
    token = new_token()
    auth = AuthSession(
        id=uuid4(),
        user_id=user.id,
        refresh_token_hash=hash_token(token),
        expires_at=datetime.now(UTC) + timedelta(days=get_settings().session_days),
        user_agent=request.headers.get("user-agent", "")[:300] or None,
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
                deletion_at=org.deletion_at,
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
    _start_session(session, request, response, user)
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
    _start_session(session, request, response, user)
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


@router.get("/options")
async def options() -> AuthOptionsOut:
    return AuthOptionsOut(password_recovery=get_settings().email_enabled)


@router.post("/password/forgot", status_code=202)
async def forgot_password(body: PasswordForgotIn, request: Request) -> None:
    """Always answers the same way. The worker finds out whether the account exists."""
    if not get_settings().email_enabled:
        raise NotFound(
            "Password recovery needs an email server, which is not configured.",
            code="email_unavailable",
        )
    await enforce_rate_limit("forgot-ip", _client_ip(request), limit=20, window_seconds=3600)
    await enforce_rate_limit("forgot", hash_token(body.email), limit=3, window_seconds=3600)
    await get_queue().enqueue_job("send_password_reset", body.email)


@router.post("/password/reset", status_code=204)
async def reset_password(body: PasswordResetIn, request: Request, session: SessionDep) -> None:
    await enforce_rate_limit("reset-ip", _client_ip(request), limit=20, window_seconds=300)
    invalid = Unauthenticated(
        "This link is invalid or has expired. Request a new one.", code="invalid_reset_link"
    )
    claims = read_reset_token(body.token)
    if claims is None:
        raise invalid
    user_id, fingerprint = claims
    # The lock makes two simultaneous uses of one link take turns, so only the first succeeds.
    user = await session.scalar(select(User).where(User.id == user_id).with_for_update())
    if (
        user is None
        or not user.is_active
        or not matches_fingerprint(user.password_hash, fingerprint)
    ):
        raise invalid
    user.password_hash = hash_password(body.new_password)
    await session.execute(
        update(AuthSession)
        .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
    await session.commit()


@router.get("/sessions")
async def list_sessions(session: SessionDep, current: UserDep) -> list[DeviceOut]:
    rows = await session.scalars(
        select(AuthSession)
        .where(
            AuthSession.user_id == current.user.id,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > datetime.now(UTC),
        )
        .order_by(AuthSession.created_at.desc())
    )
    return [
        DeviceOut(
            id=row.id,
            user_agent=row.user_agent,
            created_at=row.created_at,
            last_used_at=row.rotated_at or row.created_at,
            current=row.id == current.session_id,
        )
        for row in rows
    ]


@router.delete("/sessions/{session_id}", status_code=204)
async def revoke_session(session_id: UUID, session: SessionDep, current: UserDep) -> None:
    revoked = await session.scalar(
        update(AuthSession)
        .where(
            AuthSession.id == session_id,
            AuthSession.user_id == current.user.id,
            AuthSession.revoked_at.is_(None),
        )
        .values(revoked_at=datetime.now(UTC))
        .returning(AuthSession.id)
    )
    if revoked is None:
        raise NotFound("Session not found.")
    await session.commit()
