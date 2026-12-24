"""Checks the tool definitions that an MCP server lists, before anything is stored."""

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from jsonschema.exceptions import SchemaError
from mcp_types import Tool

from agentforge.execution.tools import schema_dialect

_MAX_NAME = 128
_MAX_DESCRIPTION = 8_000
_MAX_SCHEMA_BYTES = 32_000
_MAX_SCHEMA_DEPTH = 20
_MAX_MODEL_NAME = 64
_REFERENCES = ("$ref", "$dynamicRef", "$recursiveRef")
# Control, zero-width, direction and tag characters can hide text from the person who reviews it.
_HIDDEN = re.compile(
    "[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b\u2060\ufeff\u202a-\u202e\u2066-\u2069"
    "\ud800-\udfff\U000e0000-\U000e007f]"
)


class InvalidTool(Exception):
    """The definition cannot be used. The message is safe to show."""


@dataclass(frozen=True)
class Definition:
    name: str
    description: str
    input_schema: dict[str, Any]
    # The server's own claims about the tool. Shown to people, never used to decide anything.
    annotations: dict[str, Any]

    @property
    def schema_hash(self) -> str:
        content = [self.description, self.input_schema, self.annotations]
        return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def clean_text(value: str) -> str:
    return _HIDDEN.sub("", value)


def _check_text(value: str) -> None:
    if _HIDDEN.search(value):
        raise InvalidTool("The definition contains invisible characters.")


def _check_node(node: Any, depth: int = 0) -> None:
    if depth > _MAX_SCHEMA_DEPTH:
        raise InvalidTool(f"The schema is nested more than {_MAX_SCHEMA_DEPTH} levels deep.")
    if isinstance(node, str):
        _check_text(node)
    elif isinstance(node, list):
        for item in node:
            _check_node(item, depth + 1)
    elif isinstance(node, dict):
        for key, value in node.items():
            _check_text(key)
            if key in _REFERENCES and isinstance(value, str) and not value.startswith("#"):
                raise InvalidTool("The schema refers to an external document.")
            if key == "$schema" and depth and isinstance(value, str):
                raise InvalidTool("The schema mixes JSON Schema versions.")
            _check_node(value, depth + 1)


def _check_schema(schema: dict[str, Any]) -> None:
    _check_node(schema)
    if len(json.dumps(schema)) > _MAX_SCHEMA_BYTES:
        raise InvalidTool(f"The schema is larger than {_MAX_SCHEMA_BYTES} bytes.")
    if schema.get("type") != "object":
        raise InvalidTool("The schema does not describe an object.")
    try:
        schema_dialect(schema).check_schema(schema)
    except (SchemaError, RecursionError):
        raise InvalidTool("The schema is not valid JSON Schema.") from None


def read_definition(tool: Tool) -> Definition:
    if not 0 < len(tool.name) <= _MAX_NAME:
        raise InvalidTool(f"The name must have 1 to {_MAX_NAME} characters.")
    description = tool.description or ""
    if len(description) > _MAX_DESCRIPTION:
        raise InvalidTool(f"The description is longer than {_MAX_DESCRIPTION} characters.")
    _check_text(tool.name)
    _check_text(description)
    _check_schema(tool.input_schema)
    annotations = (
        tool.annotations.model_dump(mode="json", exclude_none=True) if tool.annotations else {}
    )
    title = tool.title or annotations.pop("title", None)
    if title:
        annotations["title"] = clean_text(title)[:200]
    return Definition(tool.name, description, tool.input_schema, annotations)


def server_slug(name: str) -> str:
    """The first part of a tool's model-facing name. It never contains the separator `__`."""
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:20].strip("_")
    return slug if slug[:1].isalpha() else f"mcp_{slug}".strip("_")


def model_name(slug: str, name: str) -> str:
    """A name every model provider accepts, unique for each tool of each server."""
    safe = re.sub(r"[^a-zA-Z0-9_-]", "_", name)
    candidate = f"{slug}__{safe}"
    if safe == name and len(candidate) <= _MAX_MODEL_NAME:
        return candidate
    # The original was altered or cut, so a hash of it keeps two similar names apart.
    suffix = hashlib.sha256(name.encode()).hexdigest()[:8]
    return f"{candidate[: _MAX_MODEL_NAME - 9]}_{suffix}"
