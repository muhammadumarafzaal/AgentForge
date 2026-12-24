"""An action that needs an approval, and the fingerprint that ties the approval to it."""

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from agentforge.execution.tools import ToolError
from agentforge.gateway.types import ToolSpec

_MAX_LENGTH = 50_000


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


@dataclass(frozen=True)
class Action:
    title: str
    # Everything that will be executed, before redaction.
    details: dict[str, Any]
    digest: str


def describe(title: str, details: dict[str, Any], *identity: Any) -> Action:
    """Describe an action. `identity` adds what the digest covers beyond the details."""
    text = _canonical([details, *identity])
    if len(text) > _MAX_LENGTH:
        # Shortening it would hide part of the action from the reviewer.
        raise ToolError("The action is too long for a person to review.")
    return Action(title[:300], details, hashlib.sha256(text.encode()).hexdigest())


def tool_action(spec: ToolSpec, arguments: dict[str, Any]) -> Action:
    """Describe a tool call. The digest also changes when the tool's own definition does."""
    details = {"tool": spec.name, "arguments": arguments}
    return describe(f"Run the tool {spec.name}", details, spec.description, spec.parameters)
