"""Encrypt every stored secret again with the first key in CREDENTIAL_ENCRYPTION_KEY.

1. Put the new key in front of the old one: CREDENTIAL_ENCRYPTION_KEY=new,old
2. Restart the API and the worker, so both can read values written with either key.
3. Run `uv run python scripts/rotate_credentials.py`.
4. Remove the old key and restart again.
"""

import asyncio

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from agentforge.core.config import get_settings
from agentforge.core.security import rotate_secret
from agentforge.models import Base


async def rotate() -> dict[str, int]:
    """Uses the owner role, because it works across organizations. All or nothing."""
    engine = create_async_engine(get_settings().owner_dsn, poolclass=NullPool)
    counts: dict[str, int] = {}
    async with engine.begin() as connection:
        for table in Base.metadata.sorted_tables:
            for column in table.columns:
                if not column.info.get("encrypted"):
                    continue
                rows = await connection.execute(
                    select(table.c.id, column).where(column.is_not(None)).with_for_update()
                )
                pending = rows.all()
                for row_id, value in pending:
                    await connection.execute(
                        update(table)
                        .where(table.c.id == row_id)
                        .values({column.name: rotate_secret(value)})
                    )
                counts[f"{table.name}.{column.name}"] = len(pending)
    await engine.dispose()
    return counts


if __name__ == "__main__":
    for name, count in asyncio.run(rotate()).items():
        print(f"{name}: {count} rotated")
