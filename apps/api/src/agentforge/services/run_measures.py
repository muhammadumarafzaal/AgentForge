"""SQL expressions that lists, filters and statistics about runs share, so that they agree."""

from typing import Any
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Float,
    Select,
    Text,
    and_,
    case,
    cast,
    func,
    literal_column,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import InstrumentedAttribute, aliased

from agentforge.models import (
    AgentRun,
    Approval,
    McpTool,
    NodeExecution,
    WorkflowRun,
    WorkflowVersion,
)


def _milliseconds(start: ColumnElement[Any], end: ColumnElement[Any]) -> ColumnElement[float]:
    return cast(func.extract("epoch", end - start) * 1000, Float)


def waited_ms(
    link: InstrumentedAttribute[UUID | None], record_id: InstrumentedAttribute[UUID]
) -> ColumnElement[float]:
    """How long a run or a step waited for people. `link` is the column of Approval for it."""
    until = func.coalesce(Approval.decided_at, func.now())
    waited = func.sum(_milliseconds(Approval.created_at.expression, until))
    return func.coalesce(select(waited).where(link == record_id).scalar_subquery(), 0.0)


def agent_duration_ms() -> ColumnElement[float | None]:
    """How long a finished agent run took, without the time it waited for people."""
    elapsed = _milliseconds(AgentRun.started_at.expression, AgentRun.finished_at.expression)
    active = elapsed - waited_ms(Approval.agent_run_id, AgentRun.id)
    # greatest() ignores NULL, which stands for a run that has not finished or never started.
    return case((elapsed.is_not(None), func.greatest(active, 0.0)))


def workflow_duration_ms() -> ColumnElement[float | None]:
    """The same for a workflow run, which measures the time itself."""
    ended = and_(WorkflowRun.finished_at.is_not(None), WorkflowRun.started_at.is_not(None))
    return case((ended, cast(WorkflowRun.active_ms, Float)))


def step_duration_ms() -> ColumnElement[float | None]:
    waited = waited_ms(Approval.node_execution_id, NodeExecution.id)
    return func.greatest(cast(NodeExecution.latency_ms, Float) - waited, 0.0)


def _step_config() -> ColumnElement[Any]:
    return func.jsonb_path_query_first(
        WorkflowVersion.definition,
        literal_column("'$.nodes[*] ? (@.id == $id).config'::jsonpath"),
        func.jsonb_build_object("id", NodeExecution.node_id),
        type_=JSONB,
    )


def step_tool_name() -> ColumnElement[str]:
    """The tool that a step of `tool_steps` calls. An MCP tool may have been removed since."""
    config = _step_config()
    return func.coalesce(config["tool"].astext, McpTool.model_name, "removed MCP tool")


def tool_steps(*columns: Any) -> Select[*tuple[Any, ...]]:
    """Workflow steps that call a tool themselves. The definition the run is pinned to names it."""
    run = aliased(WorkflowRun)
    return (
        select(*columns)
        .select_from(NodeExecution)
        .join(run, run.id == NodeExecution.run_id)
        .join(WorkflowVersion, WorkflowVersion.id == run.workflow_version_id)
        .outerjoin(McpTool, cast(McpTool.id, Text) == _step_config()["tool_id"].astext)
        .where(NodeExecution.node_type.in_(["tool", "mcp_tool"]))
    )
