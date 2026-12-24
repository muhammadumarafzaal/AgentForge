from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, SecretStr, StringConstraints, model_validator

from agentforge.api.schemas import Input, Name, Output
from agentforge.models import ApprovalPolicy, HealthStatus, McpTransport

HeaderName = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9-]{1,100}$")
]
HeaderValue = Annotated[SecretStr, Field(min_length=8, max_length=4000)]
ServerUrl = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class McpServerIn(Input):
    name: Name
    transport: McpTransport = McpTransport.STREAMABLE_HTTP
    url: ServerUrl | None = None
    auth_header: HeaderName = "Authorization"
    auth_value: HeaderValue | None = None
    # The id of a local server that the operator offers.
    stdio_id: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def _matches_transport(self) -> Self:
        if self.transport is McpTransport.STDIO:
            if self.stdio_id is None or self.url is not None or self.auth_value is not None:
                raise ValueError("A local server needs only the id of an offered server.")
        elif self.url is None or self.stdio_id is not None:
            raise ValueError("A remote server needs an address.")
        return self


class McpServerPatch(Input):
    name: Name | None = None
    enabled: bool | None = None
    url: ServerUrl | None = None
    auth_header: HeaderName | None = None
    # Null removes the stored credential.
    auth_value: HeaderValue | None = None


class SkippedTool(BaseModel):
    name: str
    reason: str


class McpServerOut(BaseModel):
    id: UUID
    name: str
    slug: str
    transport: McpTransport
    url: str | None
    stdio_id: str | None
    auth_header: str | None
    has_credential: bool
    enabled: bool
    health: HealthStatus
    health_message: str | None
    health_checked_at: datetime | None
    checking: bool
    protocol_version: str | None
    server_name: str | None
    server_version: str | None
    last_discovered_at: datetime | None
    skipped_tools: list[SkippedTool]
    tool_count: int
    enabled_tool_count: int
    # Tools that the server changed after a person had reviewed them.
    changed_tool_count: int
    created_at: datetime


class StdioOptionOut(BaseModel):
    id: str
    description: str


class McpToolSummaryOut(Output):
    id: UUID
    server_id: UUID
    server_name: str
    name: str
    model_name: str
    description: str
    # Claims made by the server. Nothing may rely on them.
    untrusted_annotations: dict[str, Any]
    schema_hash: str
    enabled: bool
    policy: ApprovalPolicy
    stale: bool
    changed: bool
    restricted: bool
    first_seen_at: datetime
    last_seen_at: datetime


class ToolDefinitionOut(BaseModel):
    description: str
    input_schema: dict[str, Any]
    annotations: dict[str, Any]


class McpToolOut(McpToolSummaryOut):
    input_schema: dict[str, Any]
    reviewed_definition: ToolDefinitionOut | None
    reviewed_at: datetime | None
    # Projects that may use a restricted tool. Shown only to members who manage MCP servers.
    project_ids: list[UUID]


class McpToolPatch(Input):
    enabled: bool | None = None
    # Required to enable: the hash of the definition that the person has seen.
    schema_hash: str | None = Field(default=None, max_length=64)
    policy: ApprovalPolicy | None = None
    # Null allows every project.
    project_ids: list[UUID] | None = Field(default=None, max_length=200)


class McpTrialIn(Input):
    arguments: dict[str, Any] = {}


class McpTrialOut(BaseModel):
    id: UUID
    status: Literal["running", "succeeded", "failed"]
    output: str | None = None
    latency_ms: int | None = None
