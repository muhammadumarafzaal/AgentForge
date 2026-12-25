"""Deletes finished runs once they are older than their organization wants to keep them."""

import structlog
from sqlalchemy import func, select

from agentforge.core.db import session_scope

log = structlog.get_logger()

_BATCH = 100
# Whatever is left is deleted by the next job.
_MAX_BATCHES = 200


async def purge_expired_runs() -> int:
    """Delete in small transactions, so that no run in progress waits for a lock.

    The database function decides which runs may go. It covers all organizations, and nothing but
    their own settings can make a run old enough.
    """
    total = 0
    for _ in range(_MAX_BATCHES):
        async with session_scope() as session:
            deleted = await session.scalar(select(func.purge_expired_runs(_BATCH))) or 0
            await session.commit()
        total += deleted
        if deleted < _BATCH:
            break
    if total:
        log.info("runs_purged", count=total)
    return total
