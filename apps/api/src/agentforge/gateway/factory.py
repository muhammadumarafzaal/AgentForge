from urllib.parse import urlsplit

from agentforge.core.config import get_settings
from agentforge.gateway.mock import MockProvider
from agentforge.gateway.types import ErrorKind, ModelProvider, ProviderError, ProviderKind


def check_base_url(url: str) -> str:
    """Allow only operator-approved hosts, so a tenant cannot probe the internal network."""
    parts = urlsplit(url)
    allowed = {h.strip() for h in get_settings().ollama_allowed_hosts.split(",") if h.strip()}
    if (
        parts.scheme not in ("http", "https")
        or parts.username is not None
        or parts.netloc not in allowed
        or parts.query
        or parts.fragment
    ):
        raise ValueError("This server address is not in OLLAMA_ALLOWED_HOSTS.")
    return url.rstrip("/")


def build_provider(
    kind: ProviderKind, *, api_key: str | None = None, base_url: str | None = None
) -> ModelProvider:
    # Adapters load on first use. The Anthropic SDK alone more than doubles startup time.
    if kind is ProviderKind.MOCK:
        return MockProvider()
    if kind is ProviderKind.OLLAMA:
        from agentforge.gateway.ollama import OllamaProvider

        try:
            return OllamaProvider(check_base_url(base_url or ""))
        except ValueError as exc:
            raise ProviderError(ErrorKind.INVALID_REQUEST, str(exc)) from None
    if not api_key:
        raise ProviderError(ErrorKind.AUTH, "This provider has no API key configured.")
    if kind is ProviderKind.OPENAI:
        from agentforge.gateway.openai import OpenAIProvider

        return OpenAIProvider(api_key)
    if kind is ProviderKind.ANTHROPIC:
        from agentforge.gateway.anthropic import AnthropicProvider

        return AnthropicProvider(api_key)
    if kind is ProviderKind.OPENROUTER:
        from agentforge.gateway.compatible import OpenRouterProvider

        return OpenRouterProvider(api_key)
    if kind is ProviderKind.GROQ:
        from agentforge.gateway.compatible import GroqProvider

        return GroqProvider(api_key)
    from agentforge.gateway.gemini import GeminiProvider

    return GeminiProvider(api_key)
