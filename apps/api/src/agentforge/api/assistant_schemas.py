from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints

from agentforge.api.schemas import CitationOut, Input
from agentforge.assistants.settings import Availability
from agentforge.gateway.types import ProviderKind
from agentforge.models import (
    AssistantKey,
    CallStatus,
    ProposalKind,
    ProposalStatus,
    RunStatus,
)


class AssistantInfoOut(BaseModel):
    key: AssistantKey
    # Rises with every change to its instructions or tools.
    version: int
    name: str
    description: str
    # Questions that fit the role of the caller.
    suggestions: list[str]


class AssistantModelOut(BaseModel):
    provider_id: UUID
    provider_name: str
    provider_kind: ProviderKind
    model: str


class AssistantStatusOut(BaseModel):
    status: Availability
    # The model the organization chose. None until someone does.
    model: AssistantModelOut | None
    assistants: list[AssistantInfoOut]


class AssistantModelIn(Input):
    provider_id: UUID
    model: Annotated[str, StringConstraints(min_length=1, max_length=200)]


class QuestionIn(Input):
    # Omit to start a new conversation.
    thread_id: UUID | None = None
    # Omit to go on with the assistant that answered last, or to start with the supervisor.
    assistant: AssistantKey | None = None
    input: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20_000)]


class PathStepOut(BaseModel):
    assistant: AssistantKey
    version: int


class AssistantToolCallOut(BaseModel):
    id: UUID
    assistant: AssistantKey
    tool_name: str
    status: CallStatus
    arguments: dict[str, Any] | None
    # The beginning of what the tool returned to the model.
    output: str
    latency_ms: int


class AssistantTurnOut(BaseModel):
    id: UUID
    thread_id: UUID
    status: RunStatus
    # Every assistant that took part, in order. The last one answers.
    path: list[PathStepOut]
    question: str
    answer: str | None
    error_code: str | None
    error_message: str | None
    tool_calls: list[AssistantToolCallOut]
    citations: list[CitationOut]
    proposal_ids: list[UUID]
    input_tokens: int
    output_tokens: int
    # The cost of the model calls. None when a model has no known price.
    cost_usd: Decimal | None
    created_at: datetime
    finished_at: datetime | None


class AssistantThreadOut(BaseModel):
    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


class AssistantThreadDetailOut(AssistantThreadOut):
    turns: list[AssistantTurnOut]


class ProposalOut(BaseModel):
    """A drafted change. Nothing happens before its owner confirms it."""

    id: UUID
    thread_id: UUID
    kind: ProposalKind
    status: ProposalStatus
    # The name of the agent or workflow.
    name: str
    description: str
    note: str
    project_name: str | None
    # The agent or workflow that would get a new version, and the version that was edited.
    target_id: UUID | None
    base_version: int | None
    # The configuration of an agent or the definition of a workflow, exactly as it will be saved.
    before: dict[str, Any] | None
    after: dict[str, Any]
    # Names for the ids that occur in them.
    names: dict[str, str]
    # The conversation read documents that not everyone in the project may read.
    used_restricted: bool
    # To be sent back with the confirmation.
    digest: str
    created_at: datetime
    expires_at: datetime
    decided_at: datetime | None
    resource_id: UUID | None


class ConfirmIn(Input):
    # The digest of the proposal as the person saw it.
    digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
