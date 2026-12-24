import pytest

from agentforge.execution.tools import ToolError, run_builtin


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
