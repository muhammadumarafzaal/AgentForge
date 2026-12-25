"""Helpers that read traces through the API."""

from datetime import UTC, datetime, timedelta
from typing import Any

from agentforge.execution import spans


def shape(trace: dict) -> list[str]:
    """One line per span, indented by its depth: kind, name, status."""
    lines = []
    for span in trace["spans"]:
        status = "" if span["status"] == "ok" else f" ({span['status']})"
        lines.append(f"{'  ' * span['depth']}{span['kind']} {span['name']}{status}")
    return lines


def check_nesting(trace: dict) -> None:
    """Every span but the first has a parent before it, exactly one level up."""
    depths: dict[str, int] = {}
    for span in trace["spans"]:
        assert span["id"] not in depths
        if depths:
            assert depths[span["parent_id"]] == span["depth"] - 1
        else:
            assert (span["parent_id"], span["depth"]) == (None, 0)
        depths[span["id"]] = span["depth"]


async def read(account, trace_id: str) -> dict:
    """The complete trace, with what is still waiting to be written."""
    assert await spans.flush()
    response = await account.client.get(f"/observability/traces/{trace_id}")
    assert response.status_code == 200, response.text
    trace = response.json()
    check_nesting(trace)
    return trace


async def read_span(account, trace: dict, kind: str, number: int = 0) -> dict:
    span = [span for span in trace["spans"] if span["kind"] == kind][number]
    response = await account.client.get(
        f"/observability/traces/{trace['trace_id']}/spans/{span['id']}"
    )
    assert response.status_code == 200, response.text
    return response.json()


async def find(account, **filters: Any) -> list[str]:
    """The ids of the runs that match."""
    filters.setdefault("since", (datetime.now(UTC) - timedelta(days=1)).isoformat())
    response = await account.client.get("/observability/traces", params=filters)
    assert response.status_code == 200, response.text
    return [trace["run_id"] for trace in response.json()["items"]]
