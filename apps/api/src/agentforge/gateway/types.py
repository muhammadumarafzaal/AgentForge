"""Provider-neutral request and response types."""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal, Protocol


class ProviderKind(StrEnum):
    MOCK = "mock"
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    GEMINI = "gemini"
    OLLAMA = "ollama"
    OPENROUTER = "openrouter"
    GROQ = "groq"


@dataclass(frozen=True)
class Capabilities:
    """What a provider's API accepts. Unsupported settings are rejected when a version is saved."""

    temperature: bool = True
    effort: bool = False
    tools: bool = True
    requires_key: bool = True
    custom_base_url: bool = False
    embeddings: bool = True


CAPABILITIES: dict[ProviderKind, Capabilities] = {
    ProviderKind.MOCK: Capabilities(requires_key=False),
    ProviderKind.OPENAI: Capabilities(),
    # The Messages API rejects temperature, top_p and top_k since version 2026-10-21.
    # Anthropic has no embeddings API.
    ProviderKind.ANTHROPIC: Capabilities(temperature=False, effort=True, embeddings=False),
    ProviderKind.GEMINI: Capabilities(),
    ProviderKind.OLLAMA: Capabilities(requires_key=False, custom_base_url=True),
    ProviderKind.OPENROUTER: Capabilities(embeddings=False),
    ProviderKind.GROQ: Capabilities(embeddings=False),
}

Effort = Literal["low", "medium", "high", "xhigh", "max"]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    # None when the model produced arguments that are not a JSON object.
    arguments: dict[str, Any] | None


@dataclass(frozen=True)
class Message:
    role: Literal["user", "assistant", "tool"]
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None
    tool_name: str | None = None
    is_error: bool = False
    # The provider's own form of an assistant turn. Reasoning blocks and signatures have to be sent
    # back unchanged, so the adapter that produced them replays this instead of `content`.
    native: Any = None
    native_kind: ProviderKind | None = None


@dataclass(frozen=True)
class ModelRequest:
    model: str
    messages: list[Message]
    system: str = ""
    tools: list[ToolSpec] = field(default_factory=list)
    max_output_tokens: int = 4096
    temperature: float | None = None
    effort: Effort | None = None
    # A JSON Schema for the final answer. Providers enforce it to different degrees, so the caller
    # still validates the text.
    output_schema: dict[str, Any] | None = None


@dataclass(frozen=True)
class Usage:
    # Includes cached tokens.
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0


class StopReason(StrEnum):
    END = "end"
    TOOL_USE = "tool_use"
    MAX_TOKENS = "max_tokens"


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class Completed:
    message: Message
    stop_reason: StopReason
    usage: Usage


StreamEvent = TextDelta | Completed


@dataclass(frozen=True)
class Price:
    """US dollars per million tokens."""

    input: Decimal
    output: Decimal
    cached_input: Decimal | None = None


@dataclass(frozen=True)
class ModelInfo:
    id: str
    display_name: str
    context_window: int | None = None
    # Only when the provider says so itself.
    price: Price | None = None


class ErrorKind(StrEnum):
    AUTH = "provider_auth"
    RATE_LIMIT = "provider_rate_limit"
    TIMEOUT = "provider_timeout"
    INVALID_REQUEST = "provider_invalid_request"
    UNAVAILABLE = "provider_unavailable"
    BAD_OUTPUT = "provider_bad_output"
    REFUSED = "provider_refused"


RETRYABLE = {
    ErrorKind.RATE_LIMIT,
    ErrorKind.TIMEOUT,
    ErrorKind.UNAVAILABLE,
    ErrorKind.BAD_OUTPUT,
}


class ProviderError(Exception):
    def __init__(
        self,
        kind: ErrorKind,
        message: str,
        *,
        retry_after: float | None = None,
        usage: Usage | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.retry_after = retry_after
        self.usage = usage or Usage()

    @property
    def retryable(self) -> bool:
        return self.kind in RETRYABLE


class ModelProvider(Protocol):
    kind: ProviderKind

    def stream(self, request: ModelRequest) -> AsyncIterator[StreamEvent]:
        """Yield text deltas, then exactly one Completed. Raises ProviderError on failure."""
        ...

    async def list_models(self) -> list[ModelInfo]: ...

    async def aclose(self) -> None: ...
