import logging
import re
from collections.abc import MutableMapping
from typing import Any

import structlog

_SENSITIVE_KEY = re.compile(
    r"password|secret|token|api[_-]?key|authorization|cookie|credential", re.IGNORECASE
)
# Usage counters contain "token" but are not secrets.
_SAFE_KEY = re.compile(r"^(input|output|total|max|cached)_(\w+_)?tokens$")
_SECRET_VALUE = re.compile(
    r"(sk-[A-Za-z0-9_\-]{8,}|AIza[A-Za-z0-9_\-]{20,}|af_live_[A-Za-z0-9_\-]{8,}"
    r"|Bearer\s+[A-Za-z0-9_\-.=]{8,}|(?<=://)[^/\s:@]+:[^/\s@]+(?=@))"
)
REDACTED = "[redacted]"


def redact(value: Any, key: str = "") -> Any:
    """Remove secrets from a value by key name and by recognisable secret format."""
    if key and _SENSITIVE_KEY.search(key) and not _SAFE_KEY.match(key):
        return REDACTED
    if isinstance(value, str):
        return _SECRET_VALUE.sub(REDACTED, value)
    if isinstance(value, dict):
        return {k: redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact(v) for v in value]
    return value


def _redact_event(_: Any, __: str, event: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    return {k: redact(v, k) for k, v in event.items()}


def configure_logging(*, json: bool) -> None:
    renderer = structlog.processors.JSONRenderer() if json else structlog.dev.ConsoleRenderer()
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.format_exc_info,
            _redact_event,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        cache_logger_on_first_use=True,
    )
