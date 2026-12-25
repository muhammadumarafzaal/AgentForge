"""Builds the file with an organization's data.

It holds what the person who asked for it may see: row-level security and the rules for hidden
output apply as they do in the application. Secrets are never part of it.
"""

import asyncio
import json
import re
import tempfile
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile

import structlog
from sqlalchemy import Executable, LargeBinary, Table, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.core.db import session_scope
from agentforge.core.permissions import ROLE_PERMISSIONS, Permission
from agentforge.knowledge.storage import StorageError, get_store, new_key
from agentforge.models import (
    Agent,
    AgentRun,
    AgentVersion,
    ApiKey,
    AuditLog,
    Base,
    ConversationThread,
    DataExport,
    Dataset,
    DatasetExample,
    DatasetVersion,
    Deployment,
    DeploymentRevision,
    Document,
    Evaluator,
    EvaluatorVersion,
    Experiment,
    ExportStatus,
    KnowledgeBase,
    McpServer,
    McpTool,
    MemoryEntry,
    ModelProviderConfig,
    Organization,
    OrganizationMember,
    Project,
    UsageDay,
    User,
    WebhookEndpoint,
    Workflow,
    WorkflowRun,
    WorkflowVersion,
    Workspace,
)
from agentforge.services.document_access import document_visible
from agentforge.services.run_privacy import output_hidden, workflow_output_hidden

log = structlog.get_logger()

EXPORT_TTL = timedelta(hours=24)
# Original files beyond this total are named in the export, but not included.
MAX_FILES_BYTES = 2_000_000_000
_BATCH = 500

_TABLES: tuple[type[Base], ...] = (
    Workspace,
    Project,
    Agent,
    AgentVersion,
    Workflow,
    WorkflowVersion,
    KnowledgeBase,
    Dataset,
    DatasetVersion,
    DatasetExample,
    Evaluator,
    EvaluatorVersion,
    Experiment,
    Deployment,
    DeploymentRevision,
    ModelProviderConfig,
    McpServer,
    McpTool,
    ApiKey,
    WebhookEndpoint,
    MemoryEntry,
    UsageDay,
    AuditLog,
)
# Bookkeeping that means nothing outside of this installation, and hashes.
_INTERNAL = {
    "organization_id",
    "claim",
    "content_hash",
    "generation",
    "idempotency_key",
    "key_hash",
    "lease_expires_at",
    "model_name",
    "reviewed_hash",
    "schema_hash",
    "storage_key",
    "stretch",
}

_README = """\
AgentForge data export
Organization: {name}
Created: {created}

Each .jsonl file holds one JSON object per line. The files under "files" are the original
documents. Objects refer to each other by id.

Not included:
- Credentials: provider keys, credentials of MCP servers, API keys and webhook secrets.
- The input and output of runs that used documents or personal memory you may not read. They have
  "hidden": true.
- Personal memory and conversations of other people, and all conversations with the built-in
  assistants.
- Data that can be computed again, such as passages, vectors and saved states of runs.
- Traces, approvals and the scores of experiments. Experiments can be exported on their own page.
"""


@dataclass
class _Writer:
    """Writes the archive in a thread, because compressing takes time."""

    archive: ZipFile
    missing: list[str] = field(default_factory=list)

    async def rows(self, name: str, batches: AsyncIterator[Iterable[dict[str, Any]]]) -> None:
        with self.archive.open(f"{name}.jsonl", "w", force_zip64=True) as file:
            async for batch in batches:
                text = "".join(
                    json.dumps(row, default=str, ensure_ascii=False) + "\n" for row in batch
                )
                await asyncio.to_thread(file.write, text.encode())

    async def file(self, name: str, data: bytes) -> None:
        await asyncio.to_thread(self.archive.writestr, name, data)


def exported_columns(model: type[Base]) -> list[Any]:
    return [
        column
        for column in model.__table__.columns
        if column.name not in _INTERNAL
        and not column.info.get("encrypted")
        and not isinstance(column.type, LargeBinary)
    ]


async def _batches(
    session: AsyncSession, query: Executable
) -> AsyncIterator[Iterable[dict[str, Any]]]:
    result = await session.stream(query.execution_options(yield_per=_BATCH))
    async for partition in result.mappings().partitions():
        yield [dict(row) for row in partition]


async def _runs(
    session: AsyncSession, model: type[AgentRun] | type[WorkflowRun], hidden: Any, org_id: UUID
) -> AsyncIterator[Iterable[dict[str, Any]]]:
    query = (
        select(*exported_columns(model), hidden.label("hidden"))
        .where(model.organization_id == org_id)
        .order_by(model.created_at, model.id)
    )
    async for batch in _batches(session, query):
        rows = list(batch)
        for row in rows:
            if row["hidden"]:
                row |= {"input": None, "output": None, "error_message": None}
        yield rows


def _safe_name(document: Document) -> str:
    name = re.sub(r"[^\w.-]+", "_", document.name).strip("._") or "document"
    return f"files/{document.knowledge_base_id}/{document.id}-{name[-120:]}"


async def _write(session: AsyncSession, writer: _Writer, org_id: UUID, user_id: UUID) -> None:
    members = (
        select(
            User.id,
            User.email,
            User.name,
            OrganizationMember.role,
            OrganizationMember.created_at.label("joined_at"),
        )
        .join(OrganizationMember, OrganizationMember.user_id == User.id)
        .where(OrganizationMember.organization_id == org_id)
        .order_by(OrganizationMember.created_at)
    )
    await writer.rows("members", _batches(session, members))
    for model in _TABLES:
        table = cast(Table, model.__table__)
        query = (
            select(*exported_columns(model))
            .where(table.c.organization_id == org_id)
            .order_by(table.c.created_at, table.c.id)
        )
        await writer.rows(table.name, _batches(session, query))
    threads = select(*exported_columns(ConversationThread)).where(
        ConversationThread.organization_id == org_id, ConversationThread.created_by == user_id
    )
    await writer.rows("conversation_threads", _batches(session, threads))
    hidden = output_hidden(org_id, user_id)
    await writer.rows("agent_runs", _runs(session, AgentRun, hidden, org_id))
    hidden = workflow_output_hidden(org_id, user_id)
    await writer.rows("workflow_runs", _runs(session, WorkflowRun, hidden, org_id))

    readable = (Document.organization_id == org_id, document_visible(org_id, user_id))
    query = select(*exported_columns(Document)).where(*readable).order_by(Document.created_at)
    await writer.rows("documents", _batches(session, query))
    documents = list(
        await session.scalars(select(Document).where(*readable).order_by(Document.created_at))
    )
    # Reading files can take minutes, for which no transaction has to stay open.
    await session.commit()
    total = 0
    for document in documents:
        total += document.size_bytes
        if total > MAX_FILES_BYTES:
            writer.missing.append(f"{document.name}: over the size limit of an export")
            continue
        try:
            data = await get_store().get(document.storage_key)
        except StorageError:
            writer.missing.append(f"{document.name}: the file could not be read")
            continue
        await writer.file(_safe_name(document), data)


async def build_export(org_id: UUID, export_id: UUID) -> None:
    """Does nothing when the export was already built or has been removed."""
    async with session_scope(org_id=org_id) as session:
        export = await session.get(DataExport, export_id)
        if export is None or export.status is not ExportStatus.PENDING:
            return
        user_id = export.requested_by
        role = await session.scalar(
            select(OrganizationMember.role).where(
                OrganizationMember.organization_id == org_id, OrganizationMember.user_id == user_id
            )
        )
        name = (await session.get_one(Organization, org_id)).name
    values: dict[str, Any] = {"status": ExportStatus.FAILED}
    try:
        # The role may have changed since the request.
        if role is not None and Permission.ORG_MANAGE in ROLE_PERMISSIONS[role]:
            key, size = await _build(org_id, user_id, export_id, name)
            values = {"status": ExportStatus.READY, "storage_key": key, "size_bytes": size}
    except Exception:
        log.exception("export_failed", export_id=str(export_id))
    now = datetime.now(UTC)
    async with session_scope(org_id=org_id) as session:
        kept = await session.scalar(
            update(DataExport)
            .where(DataExport.id == export_id, DataExport.status == ExportStatus.PENDING)
            .values(**values, finished_at=now, expires_at=now + EXPORT_TTL)
            .returning(DataExport.id)
        )
        await session.commit()
    if kept is None and "storage_key" in values:
        await get_store().delete(values["storage_key"])


async def _build(org_id: UUID, user_id: UUID, export_id: UUID, name: str) -> tuple[str, int]:
    with tempfile.TemporaryDirectory(prefix="agentforge-export-") as folder:
        path = Path(folder) / "export.zip"
        with ZipFile(path, "w", ZIP_DEFLATED) as archive:
            writer = _Writer(archive)
            async with session_scope(org_id=org_id, user_id=user_id) as session:
                await _write(session, writer, org_id, user_id)
            readme = _README.format(
                name=name, created=datetime.now(UTC).isoformat(timespec="seconds")
            )
            if writer.missing:
                readme += "\nOriginal files that are missing:\n"
                readme += "".join(f"- {line}\n" for line in writer.missing)
            await writer.file("README.txt", readme.encode())
        key = new_key(org_id, export_id)
        await get_store().put_file(key, path)
        return key, path.stat().st_size
