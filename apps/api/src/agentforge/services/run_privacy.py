"""Hides what a run produced from people who may not read what it was based on."""

from uuid import UUID

from sqlalchemy import ColumnElement, and_, any_, not_, or_, select

from agentforge.models import AgentRun, Document, RetrievalLog
from agentforge.services.document_access import document_visible


def output_hidden(org_id: UUID, viewer_id: UUID) -> ColumnElement[bool]:
    """True for other people's runs that used restricted documents or personal memory, and for runs
    that found a document which has been restricted since."""
    unreadable = (
        select(RetrievalLog.id)
        .join(Document, Document.id == any_(RetrievalLog.document_ids))
        .where(RetrievalLog.run_id == AgentRun.id, not_(document_visible(org_id, viewer_id)))
        .exists()
    )
    return and_(
        AgentRun.created_by.is_distinct_from(viewer_id), or_(AgentRun.is_private, unreadable)
    )
