import contextlib
import time
import urllib.request

import pytest

from agentforge.execution import toolbox
from agentforge.execution.tools import ToolError, run_builtin, validate_arguments
from agentforge.gateway.types import ToolSpec
from tests.conftest import create_agent
from tests.support import ScriptedProvider, calls, execute, says


@pytest.mark.parametrize(
    ("expression", "expected"),
    [("2 + 3 * 4", "14"), ("-(2 ** 3) / 4", "-2.0"), ("7 // 2 % 2", "1")],
)
def test_calculator(expression, expected):
    assert run_builtin("calculator", {"expression": expression}) == expected


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('os').system('id')",
        "'a' * 1000000000",
        "9 ** 9 ** 9",
        "(1).__class__",
        "True + 1",
        "1 / 0",
        "(-8) ** 0.5",
        "2 +",
        "(" * 400,
    ],
)
def test_calculator_rejects_unsafe_or_invalid_input(expression):
    with pytest.raises(ToolError):
        run_builtin("calculator", {"expression": expression})


@pytest.mark.parametrize("arguments", [None, {}, {"expression": 5}, {"expression": "1", "x": 1}])
def test_arguments_are_validated_against_the_schema(arguments):
    with pytest.raises(ToolError):
        run_builtin("calculator", arguments)


def test_current_time():
    assert run_builtin("current_time", {"timezone": "Asia/Karachi"}).endswith("+05:00")
    with pytest.raises(ToolError):
        run_builtin("current_time", {"timezone": "../../etc/passwd"})


async def test_a_tool_that_needs_approval_is_blocked_without_one(owner, monkeypatch):
    executed = []

    async def refund(arguments):
        executed.append(arguments)
        return "refunded"

    async def source(_session, _context, _config):
        spec = ToolSpec("refund", "Refund an order.", {"type": "object"})
        return [toolbox.BoundTool(spec, refund, requires_approval=True)]

    monkeypatch.setattr(toolbox, "SOURCES", (*toolbox.SOURCES, source))
    agent, _ = await create_agent(owner)
    run = await execute(owner, agent, ScriptedProvider(calls("refund", {}), says("Sorry")))
    assert executed == []
    assert run["tool_executions"][0]["status"] == "failed"
    assert "needs an approval" in run["tool_executions"][0]["output"]


async def test_two_tools_with_one_name_fail_the_run(owner, monkeypatch):
    monkeypatch.setattr(toolbox, "SOURCES", (toolbox.builtin_tools, toolbox.builtin_tools))
    agent, _ = await create_agent(owner, tools=["calculator"])
    run = await execute(owner, agent, ScriptedProvider(says("Hi")))
    assert run["error_code"] == "tool_conflict"


def object_schema(**keywords) -> dict:
    return {"type": "object", **keywords}


EVIL = "^(a+)+$"


@pytest.mark.parametrize(
    "schema",
    [
        object_schema(properties={"x": {"type": "string", "pattern": EVIL}}),
        object_schema(patternProperties={EVIL: {}}, additionalProperties=False),
        object_schema(patternProperties={EVIL: {}}, unevaluatedProperties=False),
        object_schema(propertyNames={"pattern": EVIL}),
        object_schema(properties={"x": {"not": {"pattern": EVIL}}}),
        object_schema(properties={"x": {"$ref": "#/enum/0"}}, enum=[{"pattern": EVIL}]),
        object_schema(**{"$schema": "http://json-schema.org/draft-07/schema#", "$ref": "#/x"})
        | {"x": {"patternProperties": {EVIL: {}}, "additionalProperties": False}},
    ],
)
def test_hostile_patterns_are_not_evaluated(schema):
    text = "a" * 60 + "!"
    started = time.perf_counter()
    # Only the time matters: a schema may still refuse the arguments for another reason.
    with contextlib.suppress(ToolError):
        validate_arguments(ToolSpec("evil", "", schema), {"x": text, text: 1})
    assert time.perf_counter() - started < 2


def test_rules_beside_a_pattern_still_apply():
    schema = object_schema(
        properties={"x": {"type": "string", "pattern": "^x"}}, additionalProperties=False
    )
    spec = ToolSpec("tool", "", schema)
    assert validate_arguments(spec, {"x": "other"}) == {"x": "other"}
    for arguments in ({"x": 1}, {"y": "x"}):
        with pytest.raises(ToolError, match="Invalid arguments"):
            validate_arguments(spec, arguments)


def doubling_schema() -> dict:
    """Each definition uses the next one twice, so a naive check takes 2^40 steps."""
    definitions: dict = {
        f"d{i}": {"allOf": [{"$ref": f"#/$defs/d{i + 1}"}, {"$ref": f"#/$defs/d{i + 1}"}]}
        for i in range(40)
    }
    return object_schema(**{"$defs": definitions | {"d40": {}}, "$ref": "#/$defs/d0"})


@pytest.mark.parametrize(
    "schema",
    [
        object_schema(**{"$ref": "#"}),
        object_schema(allOf=[{"$ref": "#"}, {"$ref": "#"}]),
        doubling_schema(),
        object_schema(properties={"x": {"$ref": "http://127.0.0.1:9/schema.json"}}),
        object_schema(properties={"x": {"$ref": "#/missing"}}),
    ],
)
def test_schemas_that_cannot_be_evaluated_fail_the_call_only(schema, monkeypatch):
    def fetch(*_args, **_kwargs):
        raise AssertionError("A schema must never cause a request")

    monkeypatch.setattr(urllib.request, "urlopen", fetch)
    with pytest.raises(ToolError, match=r"cannot be evaluated|too complex"):
        validate_arguments(ToolSpec("tool", "", schema), {"x": "1"})


def test_a_recursive_schema_works_for_real_arguments():
    schema = object_schema(properties={"child": {"$ref": "#"}, "name": {"type": "string"}})
    spec = ToolSpec("tree", "", schema)
    nested = {"name": "a", "child": {"name": "b", "child": {}}}
    assert validate_arguments(spec, nested) == nested
    with pytest.raises(ToolError, match="Invalid arguments"):
        validate_arguments(spec, {"child": {"name": 1}})
