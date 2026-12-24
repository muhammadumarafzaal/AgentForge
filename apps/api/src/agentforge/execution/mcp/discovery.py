"""Connects to a server and stores what it offers. New and changed tools wait for a person."""

from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from uuid import UUID, uuid4

import structlog
from mcp_types import Tool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agentforge.core.db import session_scope
from agentforge.execution.mcp.calls import record_success
from agentforge.execution.mcp.definitions import (
    Definition,
    InvalidTool,
    model_name,
    read_definition,
)
from agentforge.execution.mcp.session import MAX_TOOLS, McpSession, Target
from agentforge.execution.tools import ToolError
from agentforge.models import HealthStatus, McpServer, McpTool
from agentforge.services.audit import record_audit

log = structlog.get_logger()


def _read(tools: Sequence[Tool], target: Target) -> tuple[dict[str, Definition], list[dict]]:
    """Split a listing into usable definitions and refused tools with the reason."""
    definitions: dict[str, Definition] = {}
    skipped = []
    for tool in tools:
        try:
            if tool.name in definitions:
                raise InvalidTool("The server lists this name twice.")
            definition = read_definition(tool)
            if target.leaks(str(asdict(definition))):
                raise InvalidTool("The definition contains a credential.")
            definitions[tool.name] = definition
        except InvalidTool as exc:
            skipped.append({"name": target.scrub(tool.name)[:128], "reason": str(exc)})
    return definitions, skipped


async def _store(
    session: AsyncSession,
    server: McpServer,
    definitions: dict[str, Definition],
    skipped: list[dict],
    actor_id: UUID,
) -> None:
    now = datetime.now(UTC)
    known = {
        tool.name: tool
        for tool in await session.scalars(select(McpTool).where(McpTool.server_id == server.id))
    }
    taken = {tool.model_name for tool in known.values()}
    added = 0
    for name, definition in definitions.items():
        tool = known.get(name)
        if tool is None:
            tool = McpTool(
                id=uuid4(),
                organization_id=server.organization_id,
                server_id=server.id,
                name=name,
                model_name=model_name(server.slug, name),
                first_seen_at=now,
            )
            if tool.model_name in taken:
                skipped.append({"name": name, "reason": "The name is too similar to another."})
                continue
            taken.add(tool.model_name)
            session.add(tool)
            added += 1
        elif tool.schema_hash != definition.schema_hash and tool.enabled:
            # What a person reviewed is no longer what the server offers.
            tool.enabled = False
            _audit(session, server, actor_id, "mcp_tool.changed_by_server", tool.id, name=name)
        tool.description = definition.description
        tool.input_schema = definition.input_schema
        tool.untrusted_annotations = definition.annotations
        tool.schema_hash = definition.schema_hash
        tool.last_seen_at = now
        tool.stale = False
    for name, tool in known.items():
        if name not in definitions:
            tool.stale = True
    server.skipped_tools = skipped
    server.last_discovered_at = now
    _audit(
        session,
        server,
        actor_id,
        "mcp_server.discovered",
        server.id,
        found=len(definitions),
        added=added,
        skipped=len(skipped),
    )


def _audit(
    session: AsyncSession,
    server: McpServer,
    actor_id: UUID,
    action: str,
    resource_id: UUID,
    **details: object,
) -> None:
    record_audit(
        session,
        org_id=server.organization_id,
        actor_id=actor_id,
        action=action,
        resource_type=action.partition(".")[0],
        resource_id=resource_id,
        **details,
    )


async def check_server(org_id: UUID, server_id: UUID, actor_id: UUID, *, discover: bool) -> None:
    """Test the connection and, with `discover`, update the stored tools."""
    async with session_scope(org_id=org_id) as session:
        server = await session.get(McpServer, server_id)
    if server is None:
        return
    error: str | None = None
    tools: list[Tool] = []
    definitions: dict[str, Definition] = {}
    skipped: list[dict] = []
    protocol = name = version = None
    connection: McpSession | None = None
    try:
        target = Target.of(server)
        connection = McpSession(target)
        client = await connection.client()
        protocol = client.protocol_version
        if info := client.server_info:
            name = target.scrub(info.title or info.name)[:200]
            version = target.scrub(info.version)[:100]
        if discover:
            tools, more = await connection.list_tools()
            definitions, skipped = _read(tools, target)
            if more:
                reason = f"Only the first {MAX_TOOLS} tools are used."
                skipped.append({"name": "Further tools", "reason": reason})
        await record_success(server_id)
    except ToolError as exc:
        error = str(exc)
    finally:
        if connection is not None:
            await connection.aclose()
    async with session_scope(org_id=org_id) as session:
        current = await session.get(McpServer, server_id, with_for_update=True)
        if current is None:
            return
        current.check_requested_at = None
        # A changed address means that these results describe another server.
        if current.url == server.url:
            current.health = HealthStatus.UNHEALTHY if error else HealthStatus.HEALTHY
            current.health_message = error
            current.health_checked_at = datetime.now(UTC)
            if error is None:
                current.protocol_version = protocol
                current.server_name = name
                current.server_version = version
                if discover:
                    await _store(session, current, definitions, skipped, actor_id)
        await session.commit()
    log.info("mcp_server_checked", server_id=str(server_id), ok=error is None, tools=len(tools))
