"""Numbers for the operator's monitoring, in the text format of Prometheus.

They describe the installation, not its tenants. The address does not exist until METRICS_TOKEN is
set, and it is not under /api/v1, so the web app does not pass requests on to it.
"""

import time
from secrets import compare_digest
from typing import Annotated

from fastapi import APIRouter, Header
from fastapi.responses import PlainTextResponse

from agentforge.core.config import get_settings
from agentforge.core.errors import NotFound, Unauthenticated
from agentforge.core.metrics import counters
from agentforge.core.redis import get_redis

router = APIRouter(tags=["health"])

_QUEUE = "arq:queue"
_MAX_JOBS = 1000
_COUNTERS = {
    "traces_exported": "Traces sent to the OpenTelemetry collector.",
    "traces_refused": "Traces that the collector did not accept.",
    "trace_export_failures": "Attempts to send a trace that will be repeated.",
    "spans_lost": "Operations of runs that could not be recorded.",
}


async def _waiting_jobs() -> tuple[int, float]:
    """Jobs that no worker has started yet, up to 1000, and how long the oldest has waited."""
    now = time.time() * 1000
    due = await get_redis().zrangebyscore(
        _QUEUE, "-inf", now, start=0, num=_MAX_JOBS, withscores=True
    )
    if not due:
        return 0, 0.0
    async with get_redis().pipeline() as pipe:
        for job_id, _ in due:
            pipe.exists(f"arq:in-progress:{job_id}")
        started = await pipe.execute()
    since = [score for (_, score), running in zip(due, started, strict=True) if not running]
    return len(since), (now - min(since)) / 1000 if since else 0.0


@router.get("/metrics", include_in_schema=False)
async def read_metrics(authorization: Annotated[str, Header()] = "") -> PlainTextResponse:
    token = get_settings().metrics_token
    if token is None:
        raise NotFound("Not found.")
    if not compare_digest(authorization.encode(), f"Bearer {token.get_secret_value()}".encode()):
        raise Unauthenticated("Send the metrics token.")
    waiting, oldest = await _waiting_jobs()
    stored = await counters()
    metrics = [
        ("queue_waiting_jobs", "gauge", "Jobs that are due and not started.", waiting),
        ("queue_oldest_wait_seconds", "gauge", "How long the oldest of them has waited.", oldest),
        *((f"{k}_total", "counter", v, stored.get(k, 0)) for k, v in _COUNTERS.items()),
    ]
    lines = [
        line
        for name, kind, description, value in metrics
        for line in (
            f"# HELP agentforge_{name} {description}",
            f"# TYPE agentforge_{name} {kind}",
            f"agentforge_{name} {value}",
        )
    ]
    return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")
