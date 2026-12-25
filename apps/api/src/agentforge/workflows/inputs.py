"""Checks the input of a run against the fields its Start node declares."""

from math import isfinite
from typing import Any

from agentforge.workflows.definition import InputField, StartNode, WorkflowDefinition

_MAX_TEXT = 100_000


class InvalidInput(Exception):
    pass


def _accepts(field: InputField, value: Any) -> bool:
    match field.type:
        case "text":
            return isinstance(value, str) and len(value) <= _MAX_TEXT and "\0" not in value
        case "number":
            # JSON as Python reads it allows NaN and Infinity, which the database cannot store.
            return (
                isinstance(value, int | float) and not isinstance(value, bool) and isfinite(value)
            )
        case "boolean":
            return isinstance(value, bool)


def read_input(definition: WorkflowDefinition, raw: dict[str, Any]) -> dict[str, Any]:
    """Return a value for every declared field. An omitted optional one is null."""
    start = next(node for node in definition.nodes if isinstance(node, StartNode))
    fields = {field.name: field for field in start.config.inputs}
    if unknown := sorted(raw.keys() - fields.keys()):
        raise InvalidInput(f"This workflow has no input called {unknown[0]}.")
    for name, field in fields.items():
        value = raw.get(name)
        if value is None or value == "":
            if field.required:
                raise InvalidInput(f"The input {name} is required.")
        elif not _accepts(field, value):
            raise InvalidInput(f"The input {name} is not a valid {field.type}.")
    return {name: raw.get(name) for name in fields}
