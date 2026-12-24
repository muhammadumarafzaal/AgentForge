"""Rules for the JSON Schema an agent's final answer must match."""

import json
from collections.abc import Iterator
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

_MAX_SCHEMA_CHARS = 20_000
# A tenant's regular expression could take exponential time and block the worker.
_REGEX_KEYWORDS = {"pattern", "patternProperties"}


def _objects(value: Any) -> Iterator[dict[str, Any]]:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            yield item
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)


def check_output_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Raise ValueError unless the schema is valid, self-contained and safe to evaluate."""
    if schema.get("type") != "object":
        raise ValueError('The output schema must have "type": "object" at its top level')
    if len(json.dumps(schema)) > _MAX_SCHEMA_CHARS:
        raise ValueError(f"The output schema is longer than {_MAX_SCHEMA_CHARS} characters")
    for item in _objects(schema):
        if used := _REGEX_KEYWORDS & item.keys():
            raise ValueError(f"The output schema may not use {min(used)}")
        reference = item.get("$ref")
        if isinstance(reference, str) and not reference.startswith("#"):
            raise ValueError("The output schema may only reference its own definitions")
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError(f"The output schema is not valid: {exc.message[:300]}") from None
    return schema


def output_problem(schema: dict[str, Any], text: str) -> str | None:
    """Describe why a model's answer does not match the schema, or return None if it does."""
    try:
        value = json.loads(text)
        error = next(iter(Draft202012Validator(schema).iter_errors(value)), None)
    except ValueError:
        return "The model's answer is not valid JSON."
    except RecursionError:
        return "The model's answer is nested too deeply."
    if error is None:
        return None
    where = "/".join(str(part) for part in error.absolute_path) or "the top level"
    return f"The model's answer does not match the output schema at {where}: {error.message[:300]}"
