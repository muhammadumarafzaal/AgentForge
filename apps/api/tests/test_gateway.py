"""Adapter tests against each provider's documented wire format. No real provider is contacted."""

import json
from decimal import Decimal

import anthropic
import httpx
import httpx2
import pytest

from agentforge.gateway.anthropic import AnthropicProvider
from agentforge.gateway.factory import check_base_url
from agentforge.gateway.gemini import GeminiProvider
from agentforge.gateway.ollama import OllamaProvider
from agentforge.gateway.openai import OpenAIProvider
from agentforge.gateway.pricing import Price, estimate_cost
from agentforge.gateway.types import (
    Completed,
    ErrorKind,
    Message,
    ModelRequest,
    ProviderError,
    StopReason,
    TextDelta,
    ToolCall,
    ToolSpec,
    Usage,
)

TOOL = ToolSpec("calculator", "Math", {"type": "object", "properties": {}})
HISTORY = [
    Message("user", "2+2 and 3+3?"),
    Message(
        "assistant",
        "",
        (ToolCall("c1", "calculator", {"e": "2+2"}), ToolCall("c2", "calculator", {})),
    ),
    Message("tool", "4", tool_call_id="c1", tool_name="calculator"),
    Message("tool", "bad", tool_call_id="c2", tool_name="calculator", is_error=True),
]


def request(**kwargs) -> ModelRequest:
    defaults = {"model": "m", "messages": HISTORY, "system": "Be brief.", "tools": [TOOL]}
    return ModelRequest(**(defaults | kwargs))


def sse(*chunks) -> str:
    return "".join(f"data: {c if isinstance(c, str) else json.dumps(c)}\n\n" for c in chunks)


class Recorder:
    def __init__(self, text: str = "", status: int = 200, headers=None, lib=httpx) -> None:
        self.reply = (status, text, headers or {})
        self.lib = lib
        self.body: dict = {}

    def __call__(self, req):
        self.request = req
        self.body = json.loads(req.content) if req.content else {}
        status, text, headers = self.reply
        return self.lib.Response(status, text=text, headers=headers)

    @property
    def transport(self):
        return self.lib.MockTransport(self)


async def collect(provider, req) -> tuple[str, Completed]:
    events = [event async for event in provider.stream(req)]
    await provider.aclose()
    assert isinstance(events[-1], Completed)
    assert all(isinstance(e, TextDelta) for e in events[:-1])
    return "".join(e.text for e in events[:-1]), events[-1]


async def test_openai_streams_text_and_reassembles_tool_arguments():
    def call(**function):
        return {"choices": [{"delta": {"tool_calls": [{"index": 0, **function}]}}]}

    recorder = Recorder(
        sse(
            {"choices": [{"delta": {"content": "Let me "}}]},
            {"choices": [{"delta": {"content": "check."}}]},
            call(id="x1", function={"name": "calculator", "arguments": '{"e":'}),
            call(function={"arguments": '"1+1"}'}),
            {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
            {
                "choices": [],
                "usage": {
                    "prompt_tokens": 20,
                    "completion_tokens": 5,
                    "prompt_tokens_details": {"cached_tokens": 8},
                },
            },
            "[DONE]",
        )
    )
    text, done = await collect(
        OpenAIProvider("sk-test", recorder.transport), request(temperature=0.2)
    )
    assert text == "Let me check."
    assert done.message.tool_calls == (ToolCall("x1", "calculator", {"e": "1+1"}),)
    assert done.stop_reason is StopReason.TOOL_USE
    assert done.usage == Usage(20, 5, 8)
    assert recorder.body["temperature"] == 0.2
    assert [m["role"] for m in recorder.body["messages"]] == [
        "system",
        "user",
        "assistant",
        "tool",
        "tool",
    ]


async def test_openai_malformed_tool_arguments_become_none():
    delta = {
        "tool_calls": [{"index": 0, "id": "x", "function": {"name": "t", "arguments": "{oops"}}]
    }
    recorder = Recorder(sse({"choices": [{"delta": delta, "finish_reason": "tool_calls"}]}))
    _, done = await collect(OpenAIProvider("k", recorder.transport), request())
    assert done.message.tool_calls[0].arguments is None


async def test_truncated_stream_is_reported_as_bad_output():
    recorder = Recorder(sse({"choices": [{"delta": {"content": "Hel"}}]}))
    with pytest.raises(ProviderError) as caught:
        await collect(OpenAIProvider("k", recorder.transport), request())
    assert caught.value.kind is ErrorKind.BAD_OUTPUT


@pytest.mark.parametrize(
    ("status", "kind", "retryable"),
    [
        (401, ErrorKind.AUTH, False),
        (400, ErrorKind.INVALID_REQUEST, False),
        (429, ErrorKind.RATE_LIMIT, True),
        (503, ErrorKind.UNAVAILABLE, True),
    ],
)
async def test_http_errors_are_classified(status, kind, retryable):
    body = json.dumps({"error": {"message": "nope"}})
    recorder = Recorder(body, status, {"retry-after": "7"})
    with pytest.raises(ProviderError) as caught:
        await collect(OpenAIProvider("k", recorder.transport), request())
    error = caught.value
    assert (error.kind, error.retryable, error.retry_after) == (kind, retryable, 7.0)
    assert error.message == "nope"


def anthropic_sse(blocks: list[tuple[dict, list[dict]]], stop: str) -> str:
    events = [
        {
            "type": "message_start",
            "message": {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-6",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 10, "cache_read_input_tokens": 4, "output_tokens": 1},
            },
        }
    ]
    for index, (block, deltas) in enumerate(blocks):
        events.append({"type": "content_block_start", "index": index, "content_block": block})
        events += [{"type": "content_block_delta", "index": index, "delta": d} for d in deltas]
        events.append({"type": "content_block_stop", "index": index})
    events += [
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop, "stop_sequence": None},
            "usage": {"output_tokens": 9},
        },
        {"type": "message_stop"},
    ]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


def anthropic_provider(recorder: Recorder) -> AnthropicProvider:
    return AnthropicProvider(
        "sk-ant-test", anthropic.DefaultAsyncHttpxClient(transport=recorder.transport)
    )


def anthropic_recorder(text: str, status: int = 200, content_type="text/event-stream") -> Recorder:
    return Recorder(text, status, {"content-type": content_type}, lib=httpx2)


async def test_anthropic_stream_and_unchanged_replay_of_thinking_blocks():
    thinking = {"type": "thinking", "thinking": "", "signature": ""}
    recorder = anthropic_recorder(
        anthropic_sse(
            [
                (thinking, [{"type": "signature_delta", "signature": "sig=="}]),
                ({"type": "text", "text": ""}, [{"type": "text_delta", "text": "Checking"}]),
                (
                    {"type": "tool_use", "id": "t1", "name": "calculator", "input": {}},
                    [{"type": "input_json_delta", "partial_json": '{"e": "1"}'}],
                ),
            ],
            "tool_use",
        )
    )
    text, done = await collect(anthropic_provider(recorder), request(effort="low"))
    assert text == "Checking"
    assert done.message.tool_calls == (ToolCall("t1", "calculator", {"e": "1"}),)
    assert done.usage == Usage(14, 9, 4)
    assert recorder.body["output_config"] == {"effort": "low"}
    assert not {"temperature", "top_p", "top_k", "tool_choice"} & recorder.body.keys()
    # Both results of the parallel call are in one user message.
    assert [b["is_error"] for b in recorder.body["messages"][-1]["content"]] == [False, True]

    replay = [Message("user", "hi"), done.message, Message("tool", "1", tool_call_id="t1")]
    follow_up = anthropic_recorder(
        anthropic_sse(
            [({"type": "text", "text": ""}, [{"type": "text_delta", "text": "1"}])], "end_turn"
        )
    )
    await collect(anthropic_provider(follow_up), request(messages=replay))
    sent = follow_up.body["messages"][1]["content"]
    assert sent[0] == {"type": "thinking", "thinking": "", "signature": "sig=="}
    assert [b["type"] for b in sent] == ["thinking", "text", "tool_use"]


async def test_anthropic_refusal_and_errors():
    refusal = anthropic_recorder(anthropic_sse([], "refusal"))
    with pytest.raises(ProviderError) as caught:
        await collect(anthropic_provider(refusal), request())
    assert caught.value.kind is ErrorKind.REFUSED
    assert caught.value.usage.input_tokens == 14

    body = json.dumps({"type": "error", "error": {"type": "overloaded_error", "message": "busy"}})
    overloaded = anthropic_recorder(body, 529, "application/json")
    with pytest.raises(ProviderError) as caught:
        await collect(anthropic_provider(overloaded), request())
    assert caught.value.kind is ErrorKind.UNAVAILABLE


async def test_gemini_keeps_thought_signatures_and_counts_thinking_tokens():
    call = {"functionCall": {"name": "calculator", "args": {"e": "1"}}, "thoughtSignature": "abc"}
    recorder = Recorder(
        sse(
            {"candidates": [{"content": {"parts": [{"text": "hidden", "thought": True}]}}]},
            {
                "candidates": [
                    {"content": {"parts": [{"text": "Hi"}, call]}, "finishReason": "STOP"}
                ]
            },
            {
                "usageMetadata": {
                    "promptTokenCount": 7,
                    "candidatesTokenCount": 2,
                    "thoughtsTokenCount": 3,
                }
            },
        )
    )
    text, done = await collect(GeminiProvider("key", recorder.transport), request())
    assert text == "Hi"
    assert done.stop_reason is StopReason.TOOL_USE
    assert done.usage == Usage(7, 5)
    assert call in done.message.native
    assert recorder.request.headers["x-goog-api-key"] == "key"
    assert "key" not in str(recorder.request.url)
    responses = recorder.body["contents"][-1]["parts"]
    assert [next(iter(p["functionResponse"]["response"])) for p in responses] == ["result", "error"]


async def test_ollama_stream():
    lines = [
        {"message": {"content": "Hel"}},
        {"message": {"content": "lo"}},
        {"done": True, "done_reason": "stop", "prompt_eval_count": 3, "eval_count": 2},
    ]
    recorder = Recorder("\n".join(json.dumps(line) for line in lines))
    provider = OllamaProvider("http://localhost:11434", recorder.transport)
    text, done = await collect(provider, request(tools=[], temperature=0))
    assert text == "Hello"
    assert done.usage == Usage(3, 2)
    assert recorder.body["options"]["temperature"] == 0
    assert "tools" not in recorder.body


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest",
        "http://localhost:5432",
        "http://localhost:11434@evil.example",
        "file:///etc/passwd",
        "",
    ],
)
def test_ollama_address_must_be_allowlisted(url):
    with pytest.raises(ValueError, match="OLLAMA_ALLOWED_HOSTS"):
        check_base_url(url)


def test_cost_uses_cached_rate_and_unknown_price_is_not_zero():
    price = Price(Decimal(4), Decimal(20), Decimal("0.2"))
    usage = Usage(1_000_000, 100_000, 500_000)
    assert estimate_cost(price, usage) == Decimal("4.1")
    assert estimate_cost(Price(Decimal(4), Decimal(20)), usage) == Decimal(6)
    assert estimate_cost(None, usage) is None


async def test_output_schema_reaches_each_provider_in_its_own_form():
    schema = {"type": "object", "properties": {"n": {"type": "integer", "minimum": 1}}}
    req = request(output_schema=schema, tools=[], effort="low")
    sent = {}
    for name, make in {
        "openai": lambda t: OpenAIProvider("k", t),
        "gemini": lambda t: GeminiProvider("k", t),
        "ollama": lambda t: OllamaProvider("http://localhost:11434", t),
    }.items():
        recorder = Recorder("{}", status=400)
        with pytest.raises(ProviderError):
            await collect(make(recorder.transport), req)
        sent[name] = recorder.body
    recorder = Recorder("{}", status=400, lib=httpx2)
    with pytest.raises(ProviderError):
        client = httpx2.AsyncClient(transport=recorder.transport)
        await collect(AnthropicProvider("k", client), req)

    assert sent["openai"]["response_format"]["json_schema"]["schema"] == schema
    assert sent["gemini"]["generationConfig"]["responseMimeType"] == "application/json"
    assert sent["gemini"]["generationConfig"]["responseJsonSchema"] == schema
    assert sent["ollama"]["format"] == schema
    output = recorder.body["output_config"]
    assert output["effort"] == "low"
    # The API requires closed objects and does not accept numeric bounds.
    assert output["format"]["schema"]["additionalProperties"] is False
    assert "minimum" not in output["format"]["schema"]["properties"]["n"]
