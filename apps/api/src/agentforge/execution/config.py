"""The versioned agent configuration. Stored as JSON and validated on save and before execution."""

from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from agentforge.execution.output_schema import check_output_schema
from agentforge.execution.tools import BUILTIN_TOOLS
from agentforge.gateway.types import Effort


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ModelRef(Strict):
    provider_id: UUID
    model: Annotated[str, StringConstraints(min_length=1, max_length=200)]


class ModelSettings(Strict):
    primary: ModelRef
    fallbacks: list[ModelRef] = Field(default=[], max_length=3)
    # "lowest_cost" tries the same candidates from cheapest to most expensive catalog price.
    routing: Literal["priority", "lowest_cost"] = "priority"
    max_output_tokens: int = Field(default=4096, ge=1, le=128_000)
    temperature: float | None = Field(default=None, ge=0, le=2)
    effort: Effort | None = None

    @property
    def candidates(self) -> list[ModelRef]:
        return [self.primary, *self.fallbacks]


class Limits(Strict):
    max_iterations: int = Field(default=8, ge=1, le=50)
    timeout_seconds: int = Field(default=120, ge=5, le=900)
    max_total_tokens: int = Field(default=100_000, ge=100, le=5_000_000)


class RetryPolicy(Strict):
    max_attempts: int = Field(default=3, ge=1, le=5)
    backoff_seconds: float = Field(default=1, ge=0, le=30)


class AgentConfig(Strict):
    schema_version: Literal[1] = 1
    system_prompt: str = Field(default="", max_length=50_000)
    model: ModelSettings
    tools: list[str] = Field(default=[], max_length=50)
    output_schema: Annotated[dict[str, Any], AfterValidator(check_output_schema)] | None = None
    # Ids of MCP tools. Whether they may be used is checked again when the agent runs.
    mcp_tools: list[UUID] = Field(default=[], max_length=50)
    limits: Limits = Limits()
    retry: RetryPolicy = RetryPolicy()

    @model_validator(mode="after")
    def _known_unique_tools(self) -> "AgentConfig":
        if len({*self.tools, *self.mcp_tools}) != len(self.tools) + len(self.mcp_tools):
            raise ValueError("Each tool can be attached only once")
        if unknown := sorted(set(self.tools) - set(BUILTIN_TOOLS)):
            raise ValueError(f"Unknown tools: {', '.join(unknown)}")
        return self
