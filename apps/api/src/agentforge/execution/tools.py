"""Built-in tools. They are pure functions with no access to the network, files or a shell."""

import ast
import operator
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jsonschema import Draft202012Validator

from agentforge.gateway.types import ToolSpec


class ToolError(Exception):
    """A failure that is safe to show to the model."""


@dataclass(frozen=True)
class BuiltinTool:
    spec: ToolSpec
    run: Callable[[dict[str, Any]], str]


_OPERATORS: dict[type, Callable[..., Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}
_MAX_MAGNITUDE = 1e100


def _power(base: float, exponent: float) -> float:
    if abs(exponent) > 100 or abs(base) > 1e6:
        raise ToolError("The exponent or base is too large.")
    return base**exponent


def _evaluate(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _evaluate(node.body)
    if isinstance(node, ast.Constant):
        # bool is a subclass of int, and strings would allow "a" * 10**9.
        if isinstance(node.value, bool) or not isinstance(node.value, int | float):
            raise ToolError("Only numbers are supported.")
        value: float = node.value
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
        value = _power(_evaluate(node.left), _evaluate(node.right))
    elif isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
        value = _OPERATORS[type(node.op)](_evaluate(node.left), _evaluate(node.right))
    elif isinstance(node, ast.UnaryOp) and type(node.op) in _OPERATORS:
        value = _OPERATORS[type(node.op)](_evaluate(node.operand))
    else:
        raise ToolError("Only numbers and the operators + - * / // % ** ( ) are supported.")
    if isinstance(value, complex) or abs(value) > _MAX_MAGNITUDE:
        raise ToolError("The result is outside the supported range.")
    return value


def _calculator(arguments: dict[str, Any]) -> str:
    try:
        return str(_evaluate(ast.parse(arguments["expression"], mode="eval")))
    except ZeroDivisionError:
        raise ToolError("Division by zero.") from None
    except (SyntaxError, ValueError, RecursionError, MemoryError, OverflowError):
        raise ToolError("The expression could not be evaluated.") from None


def _current_time(arguments: dict[str, Any]) -> str:
    name = arguments.get("timezone", "UTC")
    try:
        zone = UTC if name == "UTC" else ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ToolError(f"Unknown timezone: {name}") from None
    return datetime.now(zone).isoformat(timespec="seconds")


BUILTIN_TOOLS: dict[str, BuiltinTool] = {
    tool.spec.name: tool
    for tool in (
        BuiltinTool(
            ToolSpec(
                "calculator",
                "Evaluate an arithmetic expression, for example (12.5 * 4) / 3.",
                {
                    "type": "object",
                    "properties": {"expression": {"type": "string", "maxLength": 500}},
                    "required": ["expression"],
                    "additionalProperties": False,
                },
            ),
            _calculator,
        ),
        BuiltinTool(
            ToolSpec(
                "current_time",
                "Get the current date and time in an IANA timezone, for example Asia/Karachi.",
                {
                    "type": "object",
                    "properties": {"timezone": {"type": "string", "maxLength": 64}},
                    "additionalProperties": False,
                },
            ),
            _current_time,
        ),
    )
}


def validate_arguments(spec: ToolSpec, arguments: dict[str, Any] | None) -> dict[str, Any]:
    if arguments is None:
        raise ToolError("The arguments are not a valid JSON object.")
    error = next(iter(Draft202012Validator(spec.parameters).iter_errors(arguments)), None)
    if error is not None:
        raise ToolError(f"Invalid arguments: {error.message[:300]}")
    return arguments


def run_builtin(name: str, arguments: dict[str, Any] | None) -> str:
    tool = BUILTIN_TOOLS[name]
    return tool.run(validate_arguments(tool.spec, arguments))
