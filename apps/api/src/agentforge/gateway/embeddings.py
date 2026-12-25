"""Text embeddings, next to the chat interface. A vector is comparable only with vectors from the
same provider, model and number of dimensions."""

import hashlib
import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from urllib.parse import quote

import httpx

from agentforge.gateway.factory import check_base_url
from agentforge.gateway.http import HttpClient
from agentforge.gateway.types import CAPABILITIES, ErrorKind, ProviderError, ProviderKind

# Stays below the documented limits: 2,048 inputs and 300,000 tokens per OpenAI request.
BATCH_SIZE = 64
MAX_DIMENSIONS = 4096
MOCK_EMBEDDING_MODEL = "mock-embedding-1"


@dataclass(frozen=True)
class EmbeddingRequest:
    model: str
    texts: list[str]
    dimensions: int
    # Some models embed a question differently from the passages that answer it.
    purpose: Literal["document", "query"]


@dataclass(frozen=True)
class EmbeddingResult:
    vectors: list[list[float]]
    # None when the provider did not report a count.
    input_tokens: int | None


class EmbeddingProvider(Protocol):
    kind: ProviderKind

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResult:
        """Return one vector per text, in order. Raises ProviderError on failure."""
        ...

    async def aclose(self) -> None: ...


@dataclass(frozen=True)
class EmbeddingModel:
    """A suggestion for the settings form. Any other model name is accepted as well."""

    kind: ProviderKind
    model: str
    dimensions: int


EMBEDDING_MODELS = (
    EmbeddingModel(ProviderKind.MOCK, MOCK_EMBEDDING_MODEL, 256),
    EmbeddingModel(ProviderKind.OPENAI, "text-embedding-3-small", 1536),
    EmbeddingModel(ProviderKind.OPENAI, "text-embedding-3-large", 3072),
    EmbeddingModel(ProviderKind.GEMINI, "gemini-embedding-2", 1536),
    EmbeddingModel(ProviderKind.GEMINI, "gemini-embedding-001", 1536),
    EmbeddingModel(ProviderKind.OLLAMA, "embeddinggemma", 768),
)


class MockEmbedder:
    """Hashed word counts. Finds shared words, not shared meaning, and calls no model."""

    kind = ProviderKind.MOCK

    async def aclose(self) -> None:
        return None

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResult:
        return EmbeddingResult(
            [self._vector(text, request.dimensions) for text in request.texts],
            sum(len(text.split()) for text in request.texts),
        )

    @staticmethod
    def _vector(text: str, dimensions: int) -> list[float]:
        vector = [0.0] * dimensions
        for word, count in Counter(re.findall(r"\w+", text.lower())).items():
            digest = hashlib.sha256(word.encode()).digest()
            sign = 1 if digest[8] % 2 else -1
            vector[int.from_bytes(digest[:8]) % dimensions] += sign * (1 + math.log(count))
        length = math.sqrt(sum(value * value for value in vector))
        if length == 0:
            return [1.0] + [0.0] * (dimensions - 1)
        return [value / length for value in vector]


class OpenAIEmbedder:
    kind = ProviderKind.OPENAI

    def __init__(self, api_key: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._http = HttpClient(
            "https://api.openai.com/v1/", {"Authorization": f"Bearer {api_key}"}, transport
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResult:
        body: dict[str, Any] = {"model": request.model, "input": request.texts}
        # Only text-embedding-3 and later models accept this parameter.
        if request.model != "text-embedding-ada-002":
            body["dimensions"] = request.dimensions
        reply = await self._http.post_json("embeddings", body)
        rows = sorted(reply.get("data", []), key=lambda row: row["index"])
        return EmbeddingResult(
            [row["embedding"] for row in rows], (reply.get("usage") or {}).get("prompt_tokens")
        )


class GeminiEmbedder:
    kind = ProviderKind.GEMINI

    def __init__(self, api_key: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._http = HttpClient(
            "https://generativelanguage.googleapis.com/v1beta/",
            {"x-goog-api-key": api_key},
            transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    @staticmethod
    def _item(request: EmbeddingRequest, text: str) -> dict[str, Any]:
        query = request.purpose == "query"
        item: dict[str, Any] = {
            "model": f"models/{request.model}",
            "outputDimensionality": request.dimensions,
        }
        if request.model == "gemini-embedding-001":
            item["taskType"] = "RETRIEVAL_QUERY" if query else "RETRIEVAL_DOCUMENT"
        else:
            # Later models take the task as a prefix of the text and reject taskType.
            text = (
                f"task: search result | query: {text}" if query else f"title: none | text: {text}"
            )
        return item | {"content": {"parts": [{"text": text}]}}

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResult:
        reply = await self._http.post_json(
            f"models/{quote(request.model, safe='')}:batchEmbedContents",
            {"requests": [self._item(request, text) for text in request.texts]},
        )
        return EmbeddingResult(
            [row.get("values", []) for row in reply.get("embeddings", [])],
            (reply.get("usageMetadata") or {}).get("promptTokenCount"),
        )


class OllamaEmbedder:
    kind = ProviderKind.OLLAMA

    def __init__(self, base_url: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._http = HttpClient(base_url.rstrip("/") + "/api/", transport=transport)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResult:
        reply = await self._http.post_json(
            "embed",
            {
                "model": request.model,
                "input": request.texts,
                "dimensions": request.dimensions,
                # An error is better than a passage that silently lost its end.
                "truncate": False,
            },
        )
        return EmbeddingResult(reply.get("embeddings", []), reply.get("prompt_eval_count"))


def build_embedder(
    kind: ProviderKind, *, api_key: str | None = None, base_url: str | None = None
) -> EmbeddingProvider:
    if not CAPABILITIES[kind].embeddings:
        raise ProviderError(
            ErrorKind.INVALID_REQUEST, f"The provider {kind} has no embeddings API."
        )
    if kind is ProviderKind.MOCK:
        return MockEmbedder()
    if kind is ProviderKind.OLLAMA:
        try:
            return OllamaEmbedder(check_base_url(base_url or ""))
        except ValueError as exc:
            raise ProviderError(ErrorKind.INVALID_REQUEST, str(exc)) from None
    if not api_key:
        raise ProviderError(ErrorKind.AUTH, "This provider has no API key configured.")
    return OpenAIEmbedder(api_key) if kind is ProviderKind.OPENAI else GeminiEmbedder(api_key)


def check_vectors(request: EmbeddingRequest, vectors: list[list[float]]) -> None:
    """A wrong count, length or value would be stored as a silently wrong search result."""
    if len(vectors) != len(request.texts):
        raise ProviderError(
            ErrorKind.BAD_OUTPUT, "The provider returned the wrong number of embeddings."
        )
    for vector in vectors:
        if len(vector) != request.dimensions:
            raise ProviderError(
                ErrorKind.INVALID_REQUEST,
                f"{request.model} returned {len(vector)} dimensions, but the knowledge base "
                f"expects {request.dimensions}.",
            )
        if not all(map(math.isfinite, vector)) or not any(vector):
            raise ProviderError(
                ErrorKind.BAD_OUTPUT, "The provider returned an unusable embedding."
            )
