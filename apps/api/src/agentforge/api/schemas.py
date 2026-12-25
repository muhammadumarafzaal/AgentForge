from datetime import date, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    SecretStr,
    StringConstraints,
)

from agentforge.core.permissions import Permission, Role
from agentforge.execution.config import AgentConfig
from agentforge.gateway.types import ProviderKind
from agentforge.models import CallStatus, ExportStatus, HealthStatus, RunStatus

Email = Annotated[EmailStr, AfterValidator(str.lower)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Password = Annotated[str, StringConstraints(min_length=10, max_length=128)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Output(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Page[T](BaseModel):
    items: list[T]
    total: int
    limit: int
    offset: int


class RegisterIn(Input):
    email: Email
    name: Name
    password: Password
    organization_name: Name | None = None


class LoginIn(Input):
    email: Email
    password: Annotated[str, StringConstraints(max_length=128)]


class ProfileIn(Input):
    name: Name


class PasswordChangeIn(Input):
    current_password: Annotated[str, StringConstraints(max_length=128)]
    new_password: Password


class PasswordForgotIn(Input):
    email: Email


class PasswordResetIn(Input):
    token: Annotated[str, StringConstraints(max_length=2000)]
    new_password: Password


class AuthOptionsOut(BaseModel):
    # False when no email server is configured.
    password_recovery: bool


class DeviceOut(BaseModel):
    id: UUID
    user_agent: str | None
    created_at: datetime
    last_used_at: datetime
    current: bool


class UserOut(Output):
    id: UUID
    email: str
    name: str
    created_at: datetime


class MembershipOut(BaseModel):
    organization_id: UUID
    organization_name: str
    # When everything in the organization will be deleted, if an owner asked for it.
    deletion_at: datetime | None
    role: Role
    permissions: list[Permission]


class SessionOut(BaseModel):
    user: UserOut
    memberships: list[MembershipOut]


class OrganizationIn(Input):
    name: Name


class OrganizationOut(Output):
    id: UUID
    name: str
    deletion_at: datetime | None
    created_at: datetime


class OrganizationDeletionIn(Input):
    # Both make sure that this is meant, and meant by the person who is signed in.
    name: Annotated[str, StringConstraints(max_length=200)]
    password: Annotated[str, StringConstraints(max_length=128)]


class DataExportOut(BaseModel):
    id: UUID
    status: ExportStatus
    size_bytes: int | None
    created_at: datetime
    expires_at: datetime


class MemberOut(BaseModel):
    user_id: UUID
    email: str
    name: str
    role: Role
    joined_at: datetime


class RoleIn(Input):
    role: Role


class InvitationIn(Input):
    email: Email
    role: Role = Role.DEVELOPER


class InvitationOut(Output):
    id: UUID
    email: str
    role: Role
    expires_at: datetime
    created_at: datetime


class InvitationCreatedOut(InvitationOut):
    # Shown once.
    accept_url: str
    # False when no email server is configured, so the inviter has to share the link.
    emailed: bool


class InvitationAcceptIn(Input):
    token: Annotated[str, StringConstraints(max_length=200)]


class WorkspaceIn(Input):
    name: Name
    restricted: bool = False


class WorkspacePatch(Input):
    name: Name | None = None
    restricted: bool | None = None


class WorkspaceOut(Output):
    id: UUID
    name: str
    restricted: bool
    created_at: datetime


class WorkspaceMemberIn(Input):
    user_id: UUID


class ProjectIn(Input):
    workspace_id: UUID
    name: Name
    description: str = Field(default="", max_length=2000)


class ProjectPatch(Input):
    name: Name | None = None
    description: str | None = Field(default=None, max_length=2000)
    archived: bool | None = None


class ProjectOut(Output):
    id: UUID
    workspace_id: UUID
    name: str
    description: str
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None


class AuditLogOut(BaseModel):
    id: UUID
    action: str
    resource_type: str
    resource_id: UUID | None
    actor_name: str | None
    details: dict
    created_at: datetime


class ProviderKindOut(BaseModel):
    kind: ProviderKind
    temperature: bool
    effort: bool
    requires_key: bool
    custom_base_url: bool
    embeddings: bool


ApiKey = Annotated[SecretStr, Field(min_length=8, max_length=500)]
BaseUrl = Annotated[str, StringConstraints(max_length=500)]


class ProviderIn(Input):
    name: Name
    kind: ProviderKind
    api_key: ApiKey | None = None
    base_url: BaseUrl | None = None


class ProviderPatch(Input):
    name: Name | None = None
    enabled: bool | None = None
    api_key: ApiKey | None = None
    base_url: BaseUrl | None = None


class ProviderOut(BaseModel):
    id: UUID
    name: str
    kind: ProviderKind
    base_url: str | None
    enabled: bool
    key_last_four: str | None
    health: HealthStatus
    health_message: str | None
    health_checked_at: datetime | None
    model_count: int
    created_at: datetime


Rate = Annotated[Decimal, Field(ge=0, le=100_000, decimal_places=6)]


class ModelIn(Input):
    provider_id: UUID
    model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    input_price: Rate | None = None
    output_price: Rate | None = None
    cached_input_price: Rate | None = None


class ModelPriceIn(Input):
    input_price: Rate | None
    output_price: Rate | None
    cached_input_price: Rate | None = None


class ModelOut(Output):
    id: UUID
    provider_id: UUID
    model: str
    display_name: str
    context_window: int | None
    input_price: Decimal | None
    output_price: Decimal | None
    cached_input_price: Decimal | None


class ToolOut(BaseModel):
    name: str
    description: str
    parameters: dict


class VersionIn(Input):
    config: AgentConfig
    note: str = Field(default="", max_length=500)


class AgentIn(VersionIn):
    project_id: UUID
    name: Name
    description: str = Field(default="", max_length=2000)


class AgentPatch(Input):
    name: Name | None = None
    description: str | None = Field(default=None, max_length=2000)
    archived: bool | None = None


class AgentOut(BaseModel):
    id: UUID
    project_id: UUID
    name: str
    description: str
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None
    latest_version_id: UUID
    latest_version: int


class VersionOut(Output):
    id: UUID
    agent_id: UUID
    number: int
    config: AgentConfig
    note: str
    created_at: datetime


class RunIn(Input):
    agent_id: UUID
    # Omit to run the latest version.
    agent_version_id: UUID | None = None
    # Continues a conversation, so the agent sees its earlier turns.
    thread_id: UUID | None = None
    input: Annotated[str, StringConstraints(min_length=1, max_length=100_000)]


class RunSummaryOut(BaseModel):
    id: UUID
    trace_id: str
    project_id: UUID
    agent_id: UUID
    agent_name: str
    agent_version_id: UUID
    version: int
    status: RunStatus
    is_mock: bool
    input_preview: str
    error_code: str | None
    error_message: str | None
    iterations: int
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal | None
    # The experiment that started this run.
    experiment_id: UUID | None = None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    # Set when an API key called a deployment.
    deployment_id: UUID | None


class InvocationOut(Output):
    id: UUID
    provider_kind: ProviderKind
    model: str
    iteration: int
    attempt: int
    status: CallStatus
    stop_reason: str | None
    error_code: str | None
    error_message: str | None
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int
    cost_usd: Decimal | None
    latency_ms: int
    started_at: datetime


class ToolExecutionOut(Output):
    id: UUID
    iteration: int
    call_id: str
    tool_name: str
    arguments: dict | None
    output: str
    status: CallStatus
    latency_ms: int
    started_at: datetime


class CitationOut(BaseModel):
    """A passage the run found. The place is None when the caller may not read the document, or
    when it was deleted."""

    number: int
    chunk_id: UUID | None = None
    knowledge_base_id: UUID | None = None
    document_id: UUID | None = None
    document_name: str | None = None
    page: int | None = None
    section: str | None = None
    score: float | None = None


class RunOut(RunSummaryOut):
    input: str
    output: str | None
    # Set while the run waits for a person.
    pending_approval_id: UUID | None = None
    # The workflow run that started this run.
    workflow_run_id: UUID | None = None
    thread_id: UUID | None
    # True when output, tool data and citations are left out, because the run used documents or
    # personal memory that the caller may not read.
    output_hidden: bool
    citations: list[CitationOut] = []
    model_invocations: list[InvocationOut] = []
    tool_executions: list[ToolExecutionOut] = []


class DailyUsageOut(BaseModel):
    day: date
    succeeded: int
    failed: int
    tokens: int


class OverviewOut(BaseModel):
    days: int
    projects: int
    agents: int
    runs: int
    succeeded: int
    failed: int
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal
    # Finished runs whose cost is unknown because a model has no price.
    unpriced_runs: int
    average_duration_ms: int | None
    daily: list[DailyUsageOut]
    recent_runs: list[RunSummaryOut]
    recent_failures: list[RunSummaryOut]
