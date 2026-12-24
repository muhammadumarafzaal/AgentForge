from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Annotated
from uuid import UUID, uuid4

import httpx2
from fastapi import APIRouter, Depends
from sqlalchemy import Select, delete, func, select, update
from sqlalchemy.exc import IntegrityError

from agentforge.api.deps import OrgContext, PageDep, require
from agentforge.api.mcp_schemas import (
    McpServerIn,
    McpServerOut,
    McpServerPatch,
    McpToolOut,
    McpToolPatch,
    McpToolSummaryOut,
    McpTrialIn,
    McpTrialOut,
    SkippedTool,
    StdioOptionOut,
    ToolDefinitionOut,
)
from agentforge.api.schemas import Page
from agentforge.core.config import get_settings
from agentforge.core.errors import Conflict, NotFound, Unprocessable
from agentforge.core.outbound import check_url, parse_hosts
from agentforge.core.permissions import Permission
from agentforge.core.redis import enforce_rate_limit
from agentforge.core.security import encrypt_secret
from agentforge.execution.mcp.calls import usable_tools
from agentforge.execution.mcp.definitions import server_slug
from agentforge.execution.mcp.jobs import enqueue_check, enqueue_trial, read_trial
from agentforge.models import (
    ApprovalPolicy,
    HealthStatus,
    McpServer,
    McpTool,
    McpToolPermission,
    McpTransport,
    Project,
)
from agentforge.services.access import get_project
from agentforge.services.audit import record_audit

router = APIRouter(tags=["mcp"])

ReadCtx = Annotated[OrgContext, Depends(require(Permission.READ))]
ManageCtx = Annotated[OrgContext, Depends(require(Permission.MCP_MANAGE))]

# A check that has not finished by then was lost with its worker.
_CHECK_LIFETIME = timedelta(minutes=2)
# Set by the protocol or the HTTP client, so a tenant may not choose them.
_RESERVED_HEADERS = frozenset(
    [
        "accept",
        "accept-encoding",
        "connection",
        "content-length",
        "content-type",
        "host",
        "last-event-id",
        "origin",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    ]
)


def _audit(
    ctx: OrgContext, action: str, resource_type: str, resource_id: UUID, **details: object
) -> None:
    record_audit(
        ctx.session,
        org_id=ctx.org_id,
        actor_id=ctx.user.id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        **details,
    )


async def _get_server(ctx: OrgContext, server_id: UUID, *, lock: bool = False) -> McpServer:
    query = select(McpServer).where(
        McpServer.id == server_id, McpServer.organization_id == ctx.org_id
    )
    server = await ctx.session.scalar(query.with_for_update() if lock else query)
    if server is None:
        raise NotFound("MCP server not found.")
    return server


def _checking(server: McpServer) -> bool:
    requested = server.check_requested_at
    return requested is not None and datetime.now(UTC) - requested < _CHECK_LIFETIME


def _changed(tool: McpTool) -> bool:
    return tool.reviewed_hash is not None and tool.reviewed_hash != tool.schema_hash


async def _servers(ctx: OrgContext, server_id: UUID | None = None) -> list[McpServerOut]:
    changed = McpTool.reviewed_hash != McpTool.schema_hash
    counts = (
        select(
            McpTool.server_id,
            func.count().label("total"),
            func.count().filter(McpTool.enabled).label("enabled"),
            func.count().filter(changed).label("changed"),
        )
        .where(McpTool.organization_id == ctx.org_id, McpTool.stale.is_(False))
        .group_by(McpTool.server_id)
        .subquery()
    )
    query = (
        select(McpServer, counts.c.total, counts.c.enabled, counts.c.changed)
        .outerjoin(counts, counts.c.server_id == McpServer.id)
        .where(McpServer.organization_id == ctx.org_id)
        .order_by(McpServer.created_at)
    )
    if server_id:
        query = query.where(McpServer.id == server_id)
    return [
        McpServerOut(
            id=s.id,
            name=s.name,
            slug=s.slug,
            transport=s.transport,
            url=s.url,
            stdio_id=s.stdio_id,
            auth_header=s.auth_header,
            has_credential=s.encrypted_auth_value is not None,
            enabled=s.enabled,
            health=s.health,
            health_message=s.health_message,
            health_checked_at=s.health_checked_at,
            checking=_checking(s),
            protocol_version=s.protocol_version,
            server_name=s.server_name,
            server_version=s.server_version,
            last_discovered_at=s.last_discovered_at,
            skipped_tools=[SkippedTool(**skipped) for skipped in s.skipped_tools],
            tool_count=total or 0,
            enabled_tool_count=enabled or 0,
            changed_tool_count=changed_count or 0,
            created_at=s.created_at,
        )
        for s, total, enabled, changed_count in await ctx.session.execute(query)
    ]


def _checked_url(value: str) -> str:
    try:
        url = check_url(value, parse_hosts(get_settings().mcp_allowed_hosts))
    except ValueError as exc:
        raise Unprocessable(str(exc), code="url_not_allowed") from None
    if httpx2.URL(url).query:
        # Everyone in the organization can see the address.
        raise Unprocessable(
            "The address must not contain a query. Put credentials in the header.",
            code="url_not_allowed",
        )
    return url


def _checked_header(name: str) -> str:
    if name.lower() in _RESERVED_HEADERS or name.lower().startswith("mcp-"):
        raise Unprocessable(f"The header {name} cannot be set.", code="header_not_allowed")
    return name


def _encrypted(value: str) -> bytes:
    if not (value.isascii() and value.isprintable()):
        raise Unprocessable("The header value contains characters that are not allowed.")
    return encrypt_secret(value)


async def _free_slug(ctx: OrgContext, name: str) -> str:
    base = server_slug(name)
    taken = set(
        await ctx.session.scalars(
            select(McpServer.slug).where(McpServer.organization_id == ctx.org_id)
        )
    )
    if base not in taken:
        return base
    return next(slug for n in count(2) if (slug := f"{base}_{n}") not in taken)


@router.get("/mcp-servers/stdio-options")
async def list_stdio_options(_: ReadCtx) -> list[StdioOptionOut]:
    """Local servers that the operator offers. Their commands are never shown."""
    return [
        StdioOptionOut(id=key, description=entry.description)
        for key, entry in get_settings().mcp_stdio_servers.items()
    ]


@router.get("/mcp-servers")
async def list_servers(ctx: ReadCtx) -> list[McpServerOut]:
    return await _servers(ctx)


@router.get("/mcp-servers/{server_id}")
async def read_server(server_id: UUID, ctx: ReadCtx) -> McpServerOut:
    await _get_server(ctx, server_id)
    return (await _servers(ctx, server_id))[0]


@router.post("/mcp-servers", status_code=201)
async def create_server(body: McpServerIn, ctx: ManageCtx) -> McpServerOut:
    if body.stdio_id is not None and body.stdio_id not in get_settings().mcp_stdio_servers:
        raise Unprocessable("This local server is not offered here.", code="unknown_stdio_server")
    server = McpServer(
        id=uuid4(),
        organization_id=ctx.org_id,
        name=body.name,
        slug=await _free_slug(ctx, body.name),
        transport=body.transport,
        url=_checked_url(body.url) if body.url else None,
        stdio_id=body.stdio_id,
        created_by=ctx.user.id,
    )
    if body.auth_value is not None:
        server.auth_header = _checked_header(body.auth_header)
        server.encrypted_auth_value = _encrypted(body.auth_value.get_secret_value())
    ctx.session.add(server)
    _audit(
        ctx, "mcp_server.created", "mcp_server", server.id, name=body.name, transport=body.transport
    )
    await _commit_unique_name(ctx)
    return (await _servers(ctx, server.id))[0]


async def _commit_unique_name(ctx: OrgContext) -> None:
    try:
        await ctx.session.commit()
    except IntegrityError:
        raise Conflict("An MCP server with this name already exists.", code="name_taken") from None


@router.patch("/mcp-servers/{server_id}")
async def update_server(server_id: UUID, body: McpServerPatch, ctx: ManageCtx) -> McpServerOut:
    server = await _get_server(ctx, server_id, lock=True)
    fields = body.model_fields_set
    if server.transport is McpTransport.STDIO and fields & {"url", "auth_header", "auth_value"}:
        raise Unprocessable("A local server has no address or credential.")
    if body.name is not None:
        server.name = body.name
    if body.enabled is not None:
        server.enabled = body.enabled
    if body.url is not None and (url := _checked_url(body.url)) != server.url:
        if server.encrypted_auth_value is not None and "auth_value" not in fields:
            # Otherwise the stored credential would be sent to a host it was not entered for.
            raise Unprocessable(
                "Enter the credential again when you change the address.",
                code="credential_required",
            )
        server.url = url
        server.health = HealthStatus.UNKNOWN
        server.health_message = None
        # The reviews were of what another server offered.
        await ctx.session.execute(
            update(McpTool)
            .where(McpTool.server_id == server.id)
            .values(enabled=False, stale=True, reviewed_hash=None, reviewed_definition=None)
        )
    if "auth_value" in fields:
        value = body.auth_value
        server.encrypted_auth_value = _encrypted(value.get_secret_value()) if value else None
        if value is None:
            server.auth_header = None
        elif server.auth_header is None:
            server.auth_header = "Authorization"
    if body.auth_header is not None and server.encrypted_auth_value is not None:
        server.auth_header = _checked_header(body.auth_header)
    _audit(ctx, "mcp_server.updated", "mcp_server", server.id, fields=sorted(fields))
    await _commit_unique_name(ctx)
    return (await _servers(ctx, server.id))[0]


@router.delete("/mcp-servers/{server_id}", status_code=204)
async def delete_server(server_id: UUID, ctx: ManageCtx) -> None:
    server = await _get_server(ctx, server_id)
    _audit(ctx, "mcp_server.deleted", "mcp_server", server.id, name=server.name)
    await ctx.session.delete(server)
    await ctx.session.commit()


async def _request_check(ctx: OrgContext, server_id: UUID, *, discover: bool) -> McpServerOut:
    await enforce_rate_limit("mcp-check", str(ctx.org_id), limit=30, window_seconds=60)
    server = await _get_server(ctx, server_id, lock=True)
    if _checking(server):
        raise Conflict("A check of this server is already running.", code="already_checking")
    server.check_requested_at = datetime.now(UTC)
    if not discover:
        _audit(ctx, "mcp_server.tested", "mcp_server", server.id)
    await ctx.session.commit()
    await enqueue_check(ctx.org_id, server.id, ctx.user.id, discover=discover)
    return (await _servers(ctx, server.id))[0]


@router.post("/mcp-servers/{server_id}/test", status_code=202)
async def test_server(server_id: UUID, ctx: ManageCtx) -> McpServerOut:
    """Check the connection in the worker. `checking` is true until the result is stored."""
    return await _request_check(ctx, server_id, discover=False)


@router.post("/mcp-servers/{server_id}/discover", status_code=202)
async def discover_tools(server_id: UUID, ctx: ManageCtx) -> McpServerOut:
    """Update the tools in the worker. New and changed tools are disabled until reviewed."""
    return await _request_check(ctx, server_id, discover=True)


def _summary(tool: McpTool, server: McpServer) -> dict:
    shared = McpToolSummaryOut.model_fields.keys() - {"server_name", "changed"}
    values = {field: getattr(tool, field) for field in shared}
    return values | {"server_name": server.name, "changed": _changed(tool)}


@router.get("/mcp-tools")
async def list_tools(
    ctx: ReadCtx, page: PageDep, server_id: UUID | None = None, project_id: UUID | None = None
) -> Page[McpToolSummaryOut]:
    """All tools, or with `project_id` only those that agents of that project may use."""
    query: Select[McpTool, McpServer]
    if project_id:
        await get_project(ctx, project_id)
        query = usable_tools(ctx.org_id, project_id)
    else:
        query = (
            select(McpTool, McpServer)
            .join(McpServer, McpServer.id == McpTool.server_id)
            .where(McpTool.organization_id == ctx.org_id)
        )
    if server_id:
        query = query.where(McpTool.server_id == server_id)
    total = await ctx.session.scalar(query.with_only_columns(func.count()))
    rows = await ctx.session.execute(
        query.order_by(McpTool.stale, McpServer.name, McpTool.name, McpTool.id)
        .limit(page.limit)
        .offset(page.offset)
    )
    return Page(
        items=[McpToolSummaryOut(**_summary(tool, server)) for tool, server in rows],
        total=total or 0,
        limit=page.limit,
        offset=page.offset,
    )


async def _get_tool(
    ctx: OrgContext, tool_id: UUID, *, lock: bool = False
) -> tuple[McpTool, McpServer]:
    query = (
        select(McpTool, McpServer)
        .join(McpServer, McpServer.id == McpTool.server_id)
        .where(McpTool.id == tool_id, McpTool.organization_id == ctx.org_id)
    )
    row = (
        await ctx.session.execute(query.with_for_update(of=McpTool) if lock else query)
    ).one_or_none()
    if row is None:
        raise NotFound("MCP tool not found.")
    tool, server = row
    return tool, server


async def _tool_out(ctx: OrgContext, tool: McpTool, server: McpServer) -> McpToolOut:
    projects = select(McpToolPermission.project_id).where(McpToolPermission.tool_id == tool.id)
    visible = ctx.can(Permission.MCP_MANAGE)
    reviewed = tool.reviewed_definition
    return McpToolOut(
        **_summary(tool, server),
        input_schema=tool.input_schema,
        reviewed_definition=ToolDefinitionOut(**reviewed) if reviewed else None,
        reviewed_at=tool.reviewed_at,
        project_ids=list(await ctx.session.scalars(projects)) if visible else [],
    )


@router.get("/mcp-tools/{tool_id}")
async def read_tool(tool_id: UUID, ctx: ReadCtx) -> McpToolOut:
    return await _tool_out(ctx, *await _get_tool(ctx, tool_id))


async def _set_projects(ctx: OrgContext, tool: McpTool, project_ids: list[UUID] | None) -> None:
    wanted = set(project_ids or [])
    found = await ctx.session.scalars(
        select(Project.id).where(Project.organization_id == ctx.org_id, Project.id.in_(wanted))
    )
    if wanted - set(found):
        raise Unprocessable("One of the projects does not exist.", code="unknown_project")
    tool.restricted = project_ids is not None
    await ctx.session.execute(delete(McpToolPermission).where(McpToolPermission.tool_id == tool.id))
    ctx.session.add_all(
        McpToolPermission(organization_id=ctx.org_id, tool_id=tool.id, project_id=project_id)
        for project_id in wanted
    )


@router.patch("/mcp-tools/{tool_id}")
async def update_tool(tool_id: UUID, body: McpToolPatch, ctx: ManageCtx) -> McpToolOut:
    tool, server = await _get_tool(ctx, tool_id, lock=True)
    details: dict[str, object] = {"name": tool.model_name}
    if body.enabled:
        if tool.stale:
            raise Conflict("The server no longer offers this tool.", code="stale")
        if body.schema_hash != tool.schema_hash:
            raise Conflict(
                "The tool has changed since you opened it. Review it again.", code="tool_changed"
            )
        tool.reviewed_hash = tool.schema_hash
        tool.reviewed_definition = {
            "description": tool.description,
            "input_schema": tool.input_schema,
            "annotations": tool.untrusted_annotations,
        }
        tool.reviewed_at = datetime.now(UTC)
        tool.reviewed_by = ctx.user.id
        details["schema_hash"] = tool.schema_hash
    if body.enabled is not None:
        tool.enabled = body.enabled
        details["enabled"] = body.enabled
    if body.policy is not None:
        details |= {"policy": body.policy, "previous_policy": tool.policy}
        tool.policy = body.policy
    if "project_ids" in body.model_fields_set:
        await _set_projects(ctx, tool, body.project_ids)
        details["projects"] = (
            "all" if body.project_ids is None else [str(project) for project in body.project_ids]
        )
    _audit(ctx, "mcp_tool.updated", "mcp_tool", tool.id, **details)
    await ctx.session.commit()
    return await _tool_out(ctx, tool, server)


@router.post("/mcp-tools/{tool_id}/calls", status_code=202)
async def try_tool(tool_id: UUID, body: McpTrialIn, ctx: ManageCtx) -> McpTrialOut:
    """Call a tool by hand, enabled or not. Read the result with the id that is returned."""
    await enforce_rate_limit("mcp-trial", str(ctx.org_id), limit=30, window_seconds=60)
    tool, server = await _get_tool(ctx, tool_id)
    if tool.stale or not server.enabled or tool.policy is ApprovalPolicy.DENY:
        raise Conflict(
            "This tool cannot be called: it is denied, gone or its server is disabled.",
            code="tool_unavailable",
        )
    _audit(ctx, "mcp_tool.tried", "mcp_tool", tool.id, name=tool.model_name)
    await ctx.session.commit()
    call_id = await enqueue_trial(ctx.org_id, tool.id, body.arguments)
    return McpTrialOut(id=call_id, status="running")


@router.get("/mcp-tools/{tool_id}/calls/{call_id}")
async def read_trial_result(tool_id: UUID, call_id: UUID, ctx: ManageCtx) -> McpTrialOut:
    result = await read_trial(ctx.org_id, tool_id, call_id)
    if result is None:
        raise NotFound("Call not found. Results are kept for ten minutes.")
    return McpTrialOut(id=call_id, **result)
