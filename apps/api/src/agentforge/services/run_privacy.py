"""Hides what a run produced from people who may not read what it was based on."""

from uuid import UUID

from sqlalchemy import ColumnElement, and_, any_, not_, or_, select
from sqlalchemy.orm import InstrumentedAttribute, aliased

from agentforge.models import AgentRun, Document, NodeExecution, RetrievalLog, WorkflowRun
from agentforge.services.document_access import document_visible

# Shown to people who may neither read a run nor decide about what it asks for.
APPROVAL_TITLE_HIDDEN = "An action of a private run"
# An error can quote the answer, or what a provider replied. Its code says nothing private.
ERROR_HIDDEN = "The details are hidden, because this run used data that you may not read."


def visible_error(message: str | None, *, hidden: bool) -> str | None:
    return ERROR_HIDDEN if hidden and message else message


def _found_unreadable(
    org_id: UUID, viewer_id: UUID, search: ColumnElement[bool]
) -> ColumnElement[bool]:
    """Whether a search found a document that the viewer may not read now."""
    return (
        select(RetrievalLog.id)
        .join(Document, Document.id == any_(RetrievalLog.document_ids))
        .where(search, not_(document_visible(org_id, viewer_id)))
        .exists()
    )


def _workflow_read_private(
    org_id: UUID,
    viewer_id: UUID,
    workflow_run_id: ColumnElement[UUID] | InstrumentedAttribute[UUID],
) -> ColumnElement[bool]:
    """Whether any step of a workflow run did. Later steps receive the results of earlier ones, so
    all steps of a workflow run are treated alike."""
    step, agent_run = aliased(NodeExecution), aliased(AgentRun)
    # SQLAlchemy finds the outer query by itself only one level up, and this is two levels down.
    steps = (
        select(step.id)
        .where(step.run_id == workflow_run_id)
        .correlate(WorkflowRun)
        .scalar_subquery()
    )
    searched = RetrievalLog.node_execution_id.in_(steps)
    by_agent = _found_unreadable(org_id, viewer_id, RetrievalLog.run_id == agent_run.id)
    return or_(
        select(agent_run.id)
        .where(agent_run.node_execution_id.in_(steps), or_(agent_run.is_private, by_agent))
        .exists(),
        select(RetrievalLog.id).where(searched, RetrievalLog.used_restricted).exists(),
        _found_unreadable(org_id, viewer_id, searched),
    )


def output_hidden(org_id: UUID, viewer_id: UUID) -> ColumnElement[bool]:
    """True for other people's agent runs that used restricted documents or personal memory, for
    runs that found a document which has been restricted since, and for the steps of a workflow run
    that did either."""
    workflow_run_id = (
        select(NodeExecution.run_id)
        .where(NodeExecution.id == AgentRun.node_execution_id)
        .correlate(AgentRun)
        .scalar_subquery()
    )
    in_workflow = and_(
        AgentRun.node_execution_id.is_not(None),
        _workflow_read_private(org_id, viewer_id, workflow_run_id),
    )
    return and_(
        AgentRun.created_by.is_distinct_from(viewer_id),
        or_(
            AgentRun.is_private,
            _found_unreadable(org_id, viewer_id, RetrievalLog.run_id == AgentRun.id),
            in_workflow,
        ),
    )


def workflow_output_hidden(org_id: UUID, viewer_id: UUID) -> ColumnElement[bool]:
    """The same for a whole workflow run."""
    return and_(
        WorkflowRun.created_by.is_distinct_from(viewer_id),
        _workflow_read_private(org_id, viewer_id, WorkflowRun.id),
    )


def output_private(org_id: UUID) -> ColumnElement[bool]:
    """True for runs whose output is hidden from anyone except the person they acted for. Such an
    output must not be copied to a place that others can read."""
    nobody = UUID(int=0)
    return output_hidden(org_id, nobody)
