import pytest

from agentforge.execution import toolbox
from agentforge.execution.queue import get_queue
from agentforge.execution.tools import ToolError, run_builtin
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
    # The expiry of the request must not keep the burst worker of another test waiting.
    await get_queue().delete("arq:queue")
    assert executed == []
    assert run["status"] == "waiting_approval"
    assert run["tool_executions"] == []


async def test_two_tools_with_one_name_fail_the_run(owner, monkeypatch):
    monkeypatch.setattr(toolbox, "SOURCES", (toolbox.builtin_tools, toolbox.builtin_tools))
    agent, _ = await create_agent(owner, tools=["calculator"])
    run = await execute(owner, agent, ScriptedProvider(says("Hi")))
    assert run["error_code"] == "tool_conflict"
