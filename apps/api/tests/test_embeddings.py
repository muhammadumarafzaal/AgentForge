import json

import httpx
import pytest

from agentforge.gateway.embeddings import (
    EmbeddingRequest,
    GeminiEmbedder,
    MockEmbedder,
    OllamaEmbedder,
    OpenAIEmbedder,
    build_embedder,
    check_vectors,
)
from agentforge.gateway.types import ErrorKind, ProviderError, ProviderKind


def request(model="m", texts=("a", "b"), dimensions=2, purpose="document") -> EmbeddingRequest:
    return EmbeddingRequest(model, list(texts), dimensions, purpose)


def transport(reply: dict, seen: list, status: int = 200) -> httpx.MockTransport:
    def handler(call: httpx.Request) -> httpx.Response:
        seen.append((str(call.url), json.loads(call.content)))
        return httpx.Response(status, json=reply)

    return httpx.MockTransport(handler)


async def test_openai():
    seen: list = []
    rows = [{"index": 1, "embedding": [0, 1]}, {"index": 0, "embedding": [1, 0]}]
    client = OpenAIEmbedder("sk", transport({"data": rows, "usage": {"prompt_tokens": 7}}, seen))
    result = await client.embed(request("text-embedding-3-small"))
    assert (result.vectors, result.input_tokens) == ([[1, 0], [0, 1]], 7)
    assert seen[0] == (
        "https://api.openai.com/v1/embeddings",
        {"model": "text-embedding-3-small", "input": ["a", "b"], "dimensions": 2},
    )
    await client.embed(request("text-embedding-ada-002"))
    assert "dimensions" not in seen[1][1]


async def test_gemini_states_the_purpose_in_the_way_each_model_expects():
    seen: list = []
    client = GeminiEmbedder("key", transport({"embeddings": [{"values": [1, 0]}]}, seen))
    result = await client.embed(request("gemini-embedding-001", ["q"], purpose="query"))
    # This response had no usage, so the count is unknown and not zero.
    assert (result.vectors, result.input_tokens) == ([[1, 0]], None)
    url, body = seen[0]
    assert url.endswith("/v1beta/models/gemini-embedding-001:batchEmbedContents")
    assert body["requests"] == [
        {
            "model": "models/gemini-embedding-001",
            "outputDimensionality": 2,
            "taskType": "RETRIEVAL_QUERY",
            "content": {"parts": [{"text": "q"}]},
        }
    ]
    await client.embed(request("gemini-embedding-2", ["d"]))
    item = seen[1][1]["requests"][0]
    assert item["content"]["parts"] == [{"text": "title: none | text: d"}]
    assert "taskType" not in item


async def test_ollama_reports_an_error_instead_of_cutting_text():
    seen: list = []
    reply = {"embeddings": [[1, 0], [0, 1]], "prompt_eval_count": 4}
    client = OllamaEmbedder("http://localhost:11434", transport(reply, seen))
    assert (await client.embed(request())).input_tokens == 4
    assert seen[0][0] == "http://localhost:11434/api/embed"
    assert seen[0][1]["truncate"] is False


async def test_errors_are_translated():
    client = OpenAIEmbedder("sk", transport({"error": {"message": "slow down"}}, [], 429))
    with pytest.raises(ProviderError) as error:
        await client.embed(request())
    assert error.value.kind is ErrorKind.RATE_LIMIT


@pytest.mark.parametrize(
    ("vectors", "kind"),
    [
        ([[1, 0]], ErrorKind.BAD_OUTPUT),
        ([[1, 0, 0], [0, 1, 0]], ErrorKind.INVALID_REQUEST),
        ([[0, 0], [1, 0]], ErrorKind.BAD_OUTPUT),
        ([[float("nan"), 0], [1, 0]], ErrorKind.BAD_OUTPUT),
    ],
)
def test_unusable_vectors_are_refused(vectors, kind):
    with pytest.raises(ProviderError) as error:
        check_vectors(request(), vectors)
    assert error.value.kind is kind


async def test_mock_is_deterministic_and_ranks_shared_words_higher():
    texts = ["refund after thirty days", "Refund days", "office parking", "..."]
    first = await MockEmbedder().embed(request(texts=texts, dimensions=256))
    again = await MockEmbedder().embed(request(texts=texts, dimensions=256))
    assert first == again
    check_vectors(request(texts=texts, dimensions=256), first.vectors)
    refund, similar, other, _ = first.vectors

    def dot(a, b):
        return sum(x * y for x, y in zip(a, b, strict=True))

    assert dot(refund, similar) > 0.5 > dot(refund, other)


def test_anthropic_has_no_embeddings():
    with pytest.raises(ProviderError, match="no embeddings API"):
        build_embedder(ProviderKind.ANTHROPIC, api_key="sk-ant-123456")
