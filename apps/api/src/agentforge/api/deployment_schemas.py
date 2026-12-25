from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    Field,
    JsonValue,
    StringConstraints,
    field_serializer,
    model_validator,
)

from agentforge.api.schemas import Input, Name, Output
from agentforge.models import ApiKeyScope, DeploymentStatus, RunStatus

Slug = Annotated[
    str,
    StringConstraints(min_length=3, max_length=63, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$"),
]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
RequestsPerMinute = Annotated[int, Field(ge=1, le=6000)]


class DeploymentIn(Input):
    """Deploys either an agent or a workflow."""

    agent_id: UUID | None = None
    workflow_id: UUID | None = None
    # Omit to deploy the latest version. The deployment stays on it when newer ones are saved.
    version_id: UUID | None = None
    name: Name
    slug: Slug
    note: Note = ""
    requests_per_minute: RequestsPerMinute = 60

    @model_validator(mode="after")
    def _one_target(self) -> Self:
        if (self.agent_id is None) == (self.workflow_id is None):
            raise ValueError("Give either agent_id or workflow_id.")
        return self


class DeploymentPatch(Input):
    name: Name | None = None
    status: DeploymentStatus | None = None
    requests_per_minute: RequestsPerMinute | None = None


class RevisionIn(Input):
    # A version of the agent or workflow that is deployed.
    version_id: UUID
    note: Note = ""


class RollbackIn(Input):
    # The number of the revision to return to.
    revision: int
    note: Note = ""


class RevisionOut(BaseModel):
    id: UUID
    number: int
    version_id: UUID
    version: int
    rollback_of: int | None
    note: str
    created_by_name: str | None
    created_at: datetime


class DeploymentOut(BaseModel):
    id: UUID
    project_id: UUID
    # Exactly one of the two is set.
    agent_id: UUID | None
    workflow_id: UUID | None
    # The name of the agent or workflow.
    target_name: str
    name: str
    slug: str
    status: DeploymentStatus
    requests_per_minute: int
    live: RevisionOut
    created_at: datetime


class ApiKeyIn(Input):
    name: Name
    scopes: Annotated[list[ApiKeyScope], Field(min_length=1)] = list(ApiKeyScope)
    # Omit to allow every deployment of the organization.
    deployment_id: UUID | None = None
    requests_per_minute: RequestsPerMinute = 60
    expires_at: AwareDatetime | None = None


class ApiKeyOut(Output):
    id: UUID
    name: str
    prefix: str
    scopes: list[ApiKeyScope]
    deployment_id: UUID | None
    requests_per_minute: int
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None


class ApiKeyCreatedOut(ApiKeyOut):
    # Shown once.
    key: str


MAX_WAIT_SECONDS = 25


class InvokeIn(Input):
    # Text for an agent. For a workflow, an object with the fields of its Start step.
    input: (
        Annotated[str, StringConstraints(min_length=1, max_length=100_000)] | dict[str, JsonValue]
    )
    # sync waits for the result, async returns at once, stream sends Server-Sent Events.
    mode: Literal["sync", "async", "stream"] = "sync"
    # Only for sync. A run that takes longer continues, and the answer says how to follow it. The
    # maximum stays below the 30 seconds after which many proxies give up.
    wait_seconds: Annotated[int, Field(ge=1, le=MAX_WAIT_SECONDS)] = MAX_WAIT_SECONDS


class InvocationErrorOut(BaseModel):
    code: str
    message: str


class DeploymentRunOut(BaseModel):
    """A run as the caller of a deployment sees it, without configuration, tools or steps."""

    id: UUID
    deployment: str
    revision: int
    status: RunStatus
    # Text from an agent, any JSON value from a workflow.
    output: Any
    error: InvocationErrorOut | None
    # True when the mock provider answered instead of a real model.
    is_mock: bool
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal | None
    created_at: datetime
    finished_at: datetime | None

    @field_serializer("cost_usd")
    def _plain_number(self, cost: Decimal | None) -> str | None:
        # str() writes a cost of zero as "0E-8".
        return None if cost is None else f"{cost:f}"
