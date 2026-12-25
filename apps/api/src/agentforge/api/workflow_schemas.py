from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, Field, JsonValue, StringConstraints

from agentforge.api.schemas import Input, InvocationOut, Name, Output
from agentforge.models import ApprovalKind, ApprovalStatus, NodeStatus, RunStatus
from agentforge.workflows.definition import WorkflowDefinition
from agentforge.workflows.validation import Problem

# Read by the validator, which reports every problem with the node it belongs to.
RawDefinition = dict[str, JsonValue]


class WorkflowVersionIn(Input):
    definition: RawDefinition
    note: str = Field(default="", max_length=500)


class WorkflowIn(WorkflowVersionIn):
    project_id: UUID
    name: Name
    description: str = Field(default="", max_length=2000)


class WorkflowPatch(Input):
    name: Name | None = None
    description: str | None = Field(default=None, max_length=2000)
    archived: bool | None = None


class WorkflowOut(BaseModel):
    id: UUID
    project_id: UUID
    name: str
    description: str
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None
    latest_version_id: UUID
    latest_version: int


class WorkflowVersionOut(Output):
    id: UUID
    workflow_id: UUID
    number: int
    definition: WorkflowDefinition
    note: str
    created_at: datetime


class ValidateIn(Input):
    project_id: UUID
    definition: RawDefinition


class ValidationOut(BaseModel):
    valid: bool
    problems: list[Problem]


class WorkflowRunIn(Input):
    workflow_id: UUID
    # Omit to run the latest version.
    workflow_version_id: UUID | None = None
    input: dict[str, JsonValue] = {}


class ResumeIn(Input):
    # Agrees to run nodes again whose action may already have happened.
    repeat_interrupted: bool = False


class WorkflowRunSummaryOut(BaseModel):
    id: UUID
    trace_id: str
    project_id: UUID
    workflow_id: UUID
    # Set when an API key called a deployment.
    deployment_id: UUID | None
    workflow_name: str
    workflow_version_id: UUID
    version: int
    status: RunStatus
    # The worker disappeared. The run can be resumed or cancelled.
    stalled: bool
    # True when the run used documents or personal memory that the viewer may not read.
    output_hidden: bool
    is_mock: bool
    error_code: str | None
    error_message: str | None
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal | None
    active_ms: int
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class NodeExecutionOut(Output):
    id: UUID
    node_id: str
    node_type: str
    node_name: str
    visit: int
    attempt: int
    status: NodeStatus
    input: Any
    output: Any
    error_code: str | None
    error_message: str | None
    latency_ms: int | None
    started_at: datetime
    finished_at: datetime | None
    agent_run_id: UUID | None = None
    model_invocations: list[InvocationOut] = []


class WorkflowRunOut(WorkflowRunSummaryOut):
    input: dict[str, Any]
    output: Any
    node_executions: list[NodeExecutionOut] = []


class ApprovalOut(BaseModel):
    id: UUID
    project_id: UUID
    kind: ApprovalKind
    status: ApprovalStatus
    title: str
    # Null when the run is private and the viewer may not decide about it.
    action: dict[str, Any] | None
    agent_run_id: UUID | None
    workflow_run_id: UUID | None
    requested_by: str | None
    decided_by: str | None
    comment: str
    created_at: datetime
    decided_at: datetime | None
    expires_at: datetime


class DecisionIn(Input):
    approved: bool
    comment: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""
