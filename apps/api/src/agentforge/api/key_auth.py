"""API keys. They open the deployment API and nothing else: the management API reads a session token
from the same header, and a key is not one."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.api.deps import SessionDep
from agentforge.core.db import set_context
from agentforge.core.errors import Forbidden, Unauthenticated
from agentforge.core.security import hash_token, new_token
from agentforge.models import ApiKey, ApiKeyScope

KEY_PREFIX = "af_live_"
_SHOWN_CHARACTERS = len(KEY_PREFIX) + 4
# The last use is shown to people, so it does not have to be exact.
_LAST_USED_PRECISION = timedelta(minutes=1)

_bearer = HTTPBearer(auto_error=False, scheme_name="API key", description="af_live_…")


def new_api_key() -> str:
    return KEY_PREFIX + new_token()


def shown_prefix(key: str) -> str:
    return key[:_SHOWN_CHARACTERS]


@dataclass(frozen=True)
class KeyContext:
    session: AsyncSession
    org_id: UUID
    key: ApiKey


def _refuse(message: str) -> Unauthenticated:
    return Unauthenticated(message, code="invalid_api_key", headers={"WWW-Authenticate": "Bearer"})


async def get_key_context(
    session: SessionDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> KeyContext:
    token = credentials.credentials if credentials else ""
    if not token.startswith(KEY_PREFIX):
        raise _refuse("Send an API key in the header Authorization: Bearer af_live_…")
    # The tenant is not known yet. This database function reveals only which organization owns a
    # hash; the key itself is then read under that organization's row-level security.
    key_hash = hash_token(token)
    org_id = await session.scalar(select(func.api_key_organization(key_hash)))
    if org_id is None:
        raise _refuse("This API key is not valid.")
    await set_context(session, org_id=org_id)
    key = await session.scalar(select(ApiKey).where(ApiKey.key_hash == key_hash))
    now = datetime.now(UTC)
    if key is None or key.revoked_at is not None:
        raise _refuse("This API key is not valid.")
    if key.expires_at is not None and key.expires_at <= now:
        raise _refuse("This API key has expired.")
    if key.last_used_at is None or now - key.last_used_at > _LAST_USED_PRECISION:
        key.last_used_at = now
        await session.commit()
    return KeyContext(session, org_id, key)


def require_scope(scope: ApiKeyScope) -> Callable:
    async def dependency(ctx: Annotated[KeyContext, Depends(get_key_context)]) -> KeyContext:
        if scope not in ctx.key.scopes:
            raise Forbidden(
                f"This API key does not have the scope {scope}.", code="insufficient_scope"
            )
        return ctx

    return dependency
