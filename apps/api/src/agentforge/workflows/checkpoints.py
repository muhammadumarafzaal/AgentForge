"""LangGraph checkpoints in PostgreSQL, kept inside the tenant they belong to.

Three things keep them safe:

- The connection carries the organization id of its run for its whole life and is never pooled, so
  row-level security applies to every statement of the saver. See `_CheckpointMixin`.
- A thread id is a run id with a foreign key to the run, so no thread exists without one.
- Everything is encrypted and authenticated, and read back with a serializer that builds only basic
  types. A changed or planted row is rejected before anything in it is interpreted.
"""

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg import Connection
from psycopg.rows import dict_row

from agentforge.core.config import get_settings
from agentforge.core.security import seal, unseal

_SEALED = "sealed"


class SealedSerializer:
    def __init__(self) -> None:
        # No allowlist means only the library's basic types; pickle is off.
        self._inner = JsonPlusSerializer(pickle_fallback=False, allowed_msgpack_modules=None)

    def dumps_typed(self, obj: Any) -> tuple[str, bytes]:
        kind, data = self._inner.dumps_typed(obj)
        return _SEALED, seal(kind.encode() + b"\0" + data)

    def loads_typed(self, data: tuple[str, bytes]) -> Any:
        kind, sealed = data
        if kind != _SEALED:
            raise ValueError(f"Refusing to read a checkpoint value of type {kind!r}")
        inner_kind, _, content = unseal(bytes(sealed)).partition(b"\0")
        return self._inner.loads_typed((inner_kind.decode(), content))


class ThreadedPostgresSaver(PostgresSaver):
    """Runs the synchronous saver in threads.

    The asynchronous one needs an event loop that psycopg supports, which the default loop on
    Windows is not.
    """

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return await asyncio.to_thread(self.get_tuple, config)

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        return await asyncio.to_thread(self.put, config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)

    def close(self) -> None:
        # A cancelled run can leave a thread that still uses the connection.
        with self.lock:
            self.conn.close()


def _connect(org_id: UUID) -> Connection[dict[str, Any]]:
    settings = get_settings()
    return Connection.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        dbname=settings.postgres_db,
        user=settings.postgres_app_user,
        password=settings.postgres_app_password.get_secret_value(),
        options=f"-c app.org_id={org_id}",
        autocommit=True,
        prepare_threshold=0,
        row_factory=dict_row,
    )


@asynccontextmanager
async def open_saver(org_id: UUID) -> AsyncIterator[ThreadedPostgresSaver]:
    saver = ThreadedPostgresSaver(
        await asyncio.to_thread(_connect, org_id), serde=SealedSerializer()
    )
    try:
        yield saver
    finally:
        await asyncio.to_thread(saver.close)
