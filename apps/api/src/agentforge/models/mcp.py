from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import ForeignKey, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from agentforge.models.agents import HealthStatus, _tenant_fk
from agentforge.models.base import Base, IdMixin, TenantMixin, TimestampMixin, str_enum


class McpTransport(StrEnum):
    STREAMABLE_HTTP = "streamable_http"
    STDIO = "stdio"


class ApprovalPolicy(StrEnum):
    ALLOW = "allow"
    REQUIRE_APPROVAL = "require_approval"
    DENY = "deny"


class McpServer(TenantMixin, TimestampMixin, Base):
    __tablename__ = "mcp_servers"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "name"),
        UniqueConstraint("organization_id", "slug"),
    )

    name: Mapped[str] = mapped_column(String(120))
    # First part of the name under which models see this server's tools. It never changes.
    slug: Mapped[str] = mapped_column(String(40))
    transport: Mapped[McpTransport] = mapped_column(str_enum(McpTransport, "transport"))
    url: Mapped[str | None] = mapped_column(String(500))
    # An entry of the operator's MCP_STDIO_SERVERS setting.
    stdio_id: Mapped[str | None] = mapped_column(String(100))
    auth_header: Mapped[str | None] = mapped_column(String(100))
    encrypted_auth_value: Mapped[bytes | None] = mapped_column(info={"encrypted": True})
    enabled: Mapped[bool] = mapped_column(server_default=text("true"), default=True)
    health: Mapped[HealthStatus] = mapped_column(
        str_enum(HealthStatus, "health"), default=HealthStatus.UNKNOWN, server_default="unknown"
    )
    health_message: Mapped[str | None] = mapped_column(String(500))
    health_checked_at: Mapped[datetime | None]
    # Set while a test or discovery is waiting or running in the worker.
    check_requested_at: Mapped[datetime | None]
    # Reported by the server.
    protocol_version: Mapped[str | None] = mapped_column(String(20))
    server_name: Mapped[str | None] = mapped_column(String(200))
    server_version: Mapped[str | None] = mapped_column(String(100))
    last_discovered_at: Mapped[datetime | None]
    # Tools that the last discovery refused: [{"name": ..., "reason": ...}].
    skipped_tools: Mapped[list[dict[str, str]]] = mapped_column(
        JSONB, server_default=text("'[]'"), default=list
    )
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class McpTool(TenantMixin, IdMixin, Base):
    __tablename__ = "mcp_tools"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("server_id", "name"),
        UniqueConstraint("organization_id", "model_name"),
        _tenant_fk("server_id", "mcp_servers"),
    )

    server_id: Mapped[UUID]
    # The server's name for the tool, and the one that models see.
    name: Mapped[str] = mapped_column(String(128))
    model_name: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(Text)
    input_schema: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # Hints such as "read only". The server makes these claims, so nothing may rely on them.
    untrusted_annotations: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # Covers the description, schema and annotations.
    schema_hash: Mapped[str] = mapped_column(String(64))
    enabled: Mapped[bool] = mapped_column(server_default=text("false"), default=False)
    policy: Mapped[ApprovalPolicy] = mapped_column(
        str_enum(ApprovalPolicy, "policy"),
        default=ApprovalPolicy.REQUIRE_APPROVAL,
        server_default="require_approval",
    )
    # The definition as it was when a person last enabled the tool. A different current definition
    # means that the server changed it since.
    reviewed_definition: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    reviewed_hash: Mapped[str | None] = mapped_column(String(64))
    reviewed_at: Mapped[datetime | None]
    reviewed_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # True: only the projects in mcp_tool_permissions may use the tool.
    restricted: Mapped[bool] = mapped_column(server_default=text("false"), default=False)
    first_seen_at: Mapped[datetime]
    last_seen_at: Mapped[datetime]
    # True when the last discovery no longer listed the tool.
    stale: Mapped[bool] = mapped_column(server_default=text("false"), default=False)


class McpToolPermission(TenantMixin, IdMixin, Base):
    """Allows one project to use a restricted tool."""

    __tablename__ = "mcp_tool_permissions"
    __table_args__ = (
        UniqueConstraint("tool_id", "project_id"),
        _tenant_fk("tool_id", "mcp_tools"),
        _tenant_fk("project_id", "projects"),
    )

    tool_id: Mapped[UUID]
    project_id: Mapped[UUID]
