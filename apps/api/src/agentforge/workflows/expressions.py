"""The declarative language of conditions, routers, transforms and templates.

A reference is a dotted path to earlier data, for example `input.question` or
`nodes.search.results.0.title`. It is resolved only through dictionary keys and list positions, so
Python attributes cannot be reached. A template is text with `{{ reference }}` placeholders.
Substituted text is never read as a template again, and there is no way to call or evaluate code.
"""

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import Field, JsonValue, StringConstraints

from agentforge.execution.config import Strict

_PATH = r"[A-Za-z_][\w-]*(?:\.[\w-]+)*"
_PLACEHOLDER = re.compile(r"\{\{([^{}]*)\}\}")
_REFERENCE = re.compile(_PATH, re.ASCII)
_MAX_RENDERED = 200_000

Reference = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Template = Annotated[str, StringConstraints(max_length=20_000)]


class ExpressionError(Exception):
    """A reference, template or comparison that cannot be evaluated. Safe to show to the user."""


@dataclass(frozen=True)
class Scope:
    """The data a node may read: the run's input and the outputs of nodes that have run."""

    input: dict[str, Any]
    nodes: dict[str, Any]

    def resolve(self, reference: str) -> Any:
        """Return the referenced value. A node that has not run counts as null."""
        root, *path = parse_reference(reference)
        if root == "nodes":
            if path[0] not in self.nodes:
                return None
            value = self.nodes[path[0]]
            path = path[1:]
        else:
            value = self.input
        for key in path:
            if isinstance(value, dict) and key in value:
                value = value[key]
            elif isinstance(value, list) and key.isdecimal() and int(key) < len(value):
                value = value[int(key)]
            else:
                raise ExpressionError(f"{reference} has no value: {key!r} was not found.")
        return value


def parse_reference(reference: str) -> list[str]:
    if not _REFERENCE.fullmatch(reference):
        raise ExpressionError(f"{reference!r} is not a reference such as input.question.")
    parts = reference.split(".")
    if parts[0] not in ("input", "nodes"):
        raise ExpressionError(f"{reference!r} must start with input or nodes.")
    if len(parts) < 2:
        raise ExpressionError(f"{reference!r} must name a field.")
    return parts


def template_references(template: str) -> list[str]:
    """List the references in a template. Raises ExpressionError when it is malformed."""
    references = [match.strip() for match in _PLACEHOLDER.findall(template)]
    for reference in references:
        parse_reference(reference)
    if "{{" in _PLACEHOLDER.sub("", template):
        raise ExpressionError("A {{ is missing its closing }}.")
    return references


def value_references(value: JsonValue) -> Iterator[str]:
    """List the references in every template inside a JSON value."""
    if isinstance(value, str):
        yield from template_references(value)
    elif isinstance(value, dict):
        for item in value.values():
            yield from value_references(item)
    elif isinstance(value, list):
        for item in value:
            yield from value_references(item)


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def render(template: str, scope: Scope) -> str:
    text = _PLACEHOLDER.sub(lambda match: _as_text(scope.resolve(match[1].strip())), template)
    if len(text) > _MAX_RENDERED:
        raise ExpressionError(f"The text is longer than {_MAX_RENDERED:,} characters.")
    return text


def render_value(value: JsonValue, scope: Scope) -> Any:
    """Render every template in a JSON value. A lone placeholder keeps its type."""
    if isinstance(value, str):
        alone = _PLACEHOLDER.fullmatch(value.strip())
        return scope.resolve(alone[1].strip()) if alone else render(value, scope)
    if isinstance(value, dict):
        return {key: render_value(item, scope) for key, item in value.items()}
    if isinstance(value, list):
        return [render_value(item, scope) for item in value]
    return value


class Operator(StrEnum):
    EQUALS = "equals"
    NOT_EQUALS = "not_equals"
    CONTAINS = "contains"
    NOT_CONTAINS = "not_contains"
    STARTS_WITH = "starts_with"
    GREATER_THAN = "greater_than"
    LESS_THAN = "less_than"
    AT_LEAST = "at_least"
    AT_MOST = "at_most"
    IS_EMPTY = "is_empty"
    IS_NOT_EMPTY = "is_not_empty"
    IS_TRUE = "is_true"
    IS_FALSE = "is_false"


UNARY = frozenset({Operator.IS_EMPTY, Operator.IS_NOT_EMPTY, Operator.IS_TRUE, Operator.IS_FALSE})


class Rule(Strict):
    left: Reference
    operator: Operator
    right: Template = ""


class RuleSet(Strict):
    match: Literal["all", "any"] = "all"
    rules: list[Rule] = Field(min_length=1, max_length=20)


def _number(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    # Bounded, because int(Decimal("1e999999999")) would exhaust the memory.
    return number if number.is_finite() and abs(number.adjusted()) <= 300 else None


def _reject_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")


def _equal(left: Any, right: Any) -> bool:
    # The right side is typed into a text box, so "3" has to match 3 and "true" has to match true.
    numbers = _number(left), _number(right)
    if None not in numbers:
        return numbers[0] == numbers[1]
    return _as_text(left) == _as_text(right)


def _contains(left: Any, right: Any) -> bool:
    if isinstance(left, list):
        return any(_equal(item, right) for item in left)
    if isinstance(left, dict):
        return _as_text(right) in left
    return _as_text(right).casefold() in _as_text(left).casefold()


def _compare(rule: Rule, left: Any, right: Any) -> bool:
    a, b = _number(left), _number(right)
    if a is None or b is None:
        raise ExpressionError(f"{rule.left} and {rule.right!r} are not both numbers.")
    match rule.operator:
        case Operator.GREATER_THAN:
            return a > b
        case Operator.LESS_THAN:
            return a < b
        case Operator.AT_LEAST:
            return a >= b
        case _:
            return a <= b


def _holds(rule: Rule, scope: Scope) -> bool:
    left = scope.resolve(rule.left)
    right = render_value(rule.right, scope)
    match rule.operator:
        case Operator.EQUALS:
            return _equal(left, right)
        case Operator.NOT_EQUALS:
            return not _equal(left, right)
        case Operator.CONTAINS:
            return _contains(left, right)
        case Operator.NOT_CONTAINS:
            return not _contains(left, right)
        case Operator.STARTS_WITH:
            return _as_text(left).startswith(_as_text(right))
        case Operator.IS_EMPTY:
            return left in (None, "", [], {})
        case Operator.IS_NOT_EMPTY:
            return left not in (None, "", [], {})
        case Operator.IS_TRUE:
            return _as_text(left).strip().lower() == "true"
        case Operator.IS_FALSE:
            return _as_text(left).strip().lower() == "false"
        case _:
            return _compare(rule, left, right)


def holds(rules: RuleSet, scope: Scope) -> bool:
    results = [_holds(rule, scope) for rule in rules.rules]
    return all(results) if rules.match == "all" else any(results)


class Operation(StrEnum):
    """What a transform does to a value after its template was rendered."""

    KEEP = "keep"
    TRIM = "trim"
    LOWERCASE = "lowercase"
    UPPERCASE = "uppercase"
    TO_NUMBER = "to_number"
    PARSE_JSON = "parse_json"
    LENGTH = "length"


def apply_operation(operation: Operation, value: Any) -> Any:
    match operation:
        case Operation.TRIM:
            return _as_text(value).strip()
        case Operation.LOWERCASE:
            return _as_text(value).lower()
        case Operation.UPPERCASE:
            return _as_text(value).upper()
        case Operation.TO_NUMBER:
            number = _number(value)
            if number is None:
                raise ExpressionError(f"{_as_text(value)[:100]!r} is not a number.")
            return int(number) if number == number.to_integral_value() else float(number)
        case Operation.PARSE_JSON:
            try:
                return json.loads(_as_text(value), parse_constant=_reject_constant)
            except (ValueError, RecursionError):
                raise ExpressionError("The text is not valid JSON.") from None
        case Operation.LENGTH:
            return len(value) if isinstance(value, list | dict) else len(_as_text(value))
        case _:
            return value
