"""Database engine and tenant-scoped sessions.

Row-level security policies read `app.org_id` and `app.user_id`. Both are set with
transaction scope at the start of every transaction, so a pooled connection can never carry one
tenant's identity into another request.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import lru_cache
from uuid import UUID

from sqlalchemy import Connection, event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session, SessionTransaction

from agentforge.core.config import get_settings

_SET_CONTEXT = text(
    "SELECT set_config('app.org_id', :org_id, true), set_config('app.user_id', :user_id, true)"
)


class TenantSession(Session):
    """Sync session class behind every AsyncSession, so the hook applies to all of them."""


def _context_params(info: dict) -> dict[str, str]:
    return {
        "org_id": str(info.get("org_id") or ""),
        "user_id": str(info.get("user_id") or ""),
    }


@event.listens_for(TenantSession, "after_begin")
def _apply_context(
    session: Session, _transaction: SessionTransaction, connection: Connection
) -> None:
    connection.execute(_SET_CONTEXT, _context_params(session.info))


@lru_cache
def get_engine() -> AsyncEngine:
    settings = get_settings()
    return create_async_engine(
        settings.app_dsn, pool_size=settings.database_pool_size, pool_pre_ping=True
    )


@lru_cache
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(
        get_engine(), sync_session_class=TenantSession, expire_on_commit=False
    )


async def set_context(
    session: AsyncSession, *, org_id: UUID | None = None, user_id: UUID | None = None
) -> None:
    """Change the tenant identity of a session, including any transaction already open."""
    session.info["org_id"] = org_id
    session.info["user_id"] = user_id
    if session.in_transaction():
        await session.execute(_SET_CONTEXT, _context_params(session.info))


@asynccontextmanager
async def session_scope(
    *, org_id: UUID | None = None, user_id: UUID | None = None
) -> AsyncIterator[AsyncSession]:
    async with get_sessionmaker()(info={"org_id": org_id, "user_id": user_id}) as session:
        yield session
