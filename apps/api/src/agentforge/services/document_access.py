"""Who may read a document. Every query that returns documents or passages uses this condition."""

from uuid import UUID

from sqlalchemy import ColumnElement, Uuid, and_, any_, literal, or_, select

from agentforge.core.permissions import Role
from agentforge.models import Document, DocumentVisibility, OrganizationMember


def document_visible(org_id: UUID, user_id: UUID | None) -> ColumnElement[bool]:
    """Restricted documents are for the chosen roles and members, and for organization owners.

    The role is read inside the query, so a change of role applies to the next search. Without a
    person, for example after an account was deleted, only unrestricted documents remain.
    """
    unrestricted = Document.visibility == DocumentVisibility.PROJECT
    if user_id is None:
        return unrestricted
    role = (
        select(OrganizationMember.role)
        .where(OrganizationMember.organization_id == org_id, OrganizationMember.user_id == user_id)
        .scalar_subquery()
    )
    return or_(
        unrestricted,
        role == Role.OWNER,
        role == any_(Document.allowed_roles),
        and_(role.is_not(None), literal(user_id, Uuid) == any_(Document.allowed_user_ids)),
    )
