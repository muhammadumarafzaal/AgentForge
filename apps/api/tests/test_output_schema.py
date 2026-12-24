import json
import time

import pytest

from agentforge.execution.output_schema import check_output_schema, output_problem
from agentforge.gateway.types import StopReason
from tests.conftest import create_agent
from tests.support import ScriptedProvider, calls, execute, says

SCHEMA = {
    "type": "object",
    "properties": {"city": {"type": "string"}, "tags": {"type": "array", "items": {}}},
    "required": ["city"],
    "additionalProperties": False,
}
GOOD = '{"city": "Lahore"}'


@pytest.mark.parametrize(
    ("schema", "message"),
    [
        ({"type": "string"}, "top level"),
        ({"type": "object", "properties": {"a": {"type": "nope"}}}, "not valid"),
        ({"type": "object", "properties": {"a": {"pattern": "^(a+)+$"}}}, "may not use pattern"),
        ({"type": "object", "allOf": [{"$ref": "https://evil.example/s"}]}, "own definitions"),
        ({"type": "object", "description": "x" * 21_000}, "longer than"),
    ],
)
def test_unsafe_schemas_are_rejected(schema, message):
    with pytest.raises(ValueError, match=message):
        check_output_schema(schema)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (GOOD, None),
        ("Lahore", "not valid JSON"),
        ("{}", "'city' is a required property"),
        ('{"city": 5}', "at city"),
        ('{"city": "x", "tags": ' + "[" * 100_000 + "]" * 100_000 + "}", "nested too deeply"),
    ],
)
def test_answers_are_checked(text, message):
    problem = output_problem(SCHEMA, text)
    assert problem is None if message is None else message in (problem or "")


def test_a_schema_that_refers_to_itself_ends():
    started = time.monotonic()
    assert output_problem({"type": "object", "$ref": "#"}, "{}")
    assert time.monotonic() - started < 5


async def test_schema_is_validated_on_save_and_kept_in_the_version(owner):
    agent, config = await create_agent(owner, output_schema=SCHEMA)
    url = f"/agents/{agent['id']}/versions"
    saved = (await owner.client.get(url)).json()["items"]
    assert saved[0]["config"]["output_schema"] == SCHEMA
    config["output_schema"] = {"type": "object", "required": "city"}
    assert (await owner.client.post(url, json={"config": config})).status_code == 422


async def test_an_answer_that_breaks_the_schema_is_retried_unseen(owner):
    agent, _ = await create_agent(owner, output_schema=SCHEMA)
    provider = ScriptedProvider(says("Lahore, of course"), says(GOOD))
    run = await execute(owner, agent, provider)
    assert (run["status"], run["output"]) == ("succeeded", GOOD)
    first, second = run["model_invocations"]
    assert (first["status"], first["error_code"]) == ("failed", "provider_bad_output")
    assert second["status"] == "succeeded"
    # Both attempts were billed by the provider.
    assert run["input_tokens"] == 20
    assert provider.requests[0].output_schema == SCHEMA
    stream = (await owner.client.get(f"/agent-runs/{run['id']}/events")).text
    data = [json.loads(line[6:]) for line in stream.splitlines() if line.startswith("data: ")]
    assert "".join(event.get("text") or "" for event in data) == GOOD


async def test_a_run_fails_when_no_answer_matches(owner):
    agent, _ = await create_agent(owner, output_schema=SCHEMA)
    run = await execute(owner, agent, ScriptedProvider(says("{}")))
    assert (run["status"], run["error_code"]) == ("failed", "provider_bad_output")
    assert "'city' is a required property" in run["error_message"]
    assert len(run["model_invocations"]) == 3


async def test_tool_calls_are_not_held_to_the_schema(owner):
    agent, _ = await create_agent(owner, output_schema=SCHEMA, tools=["calculator"])
    turns = calls("calculator", {"expression": "1+1"}), says(GOOD)
    run = await execute(owner, agent, ScriptedProvider(*turns))
    assert run["status"] == "succeeded"
    assert run["model_invocations"][0]["stop_reason"] == StopReason.TOOL_USE
