from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field, StringConstraints

from agentforge.core.permissions import Permission, Role

Email = Annotated[EmailStr, AfterValidator(str.lower)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Password = Annotated[str, StringConstraints(min_length=10, max_length=128)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Output(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Page[T](BaseModel):
    items: list[T]
    total: int
    limit: int
    offset: int


class RegisterIn(Input):
    email: Email
    name: Name
    password: Password
    organization_name: Name | None = None


class LoginIn(Input):
    email: Email
    password: Annotated[str, StringConstraints(max_length=128)]


class ProfileIn(Input):
    name: Name


class PasswordChangeIn(Input):
    current_password: Annotated[str, StringConstraints(max_length=128)]
    new_password: Password


class UserOut(Output):
    id: UUID
    email: str
    name: str
    created_at: datetime


class MembershipOut(BaseModel):
    organization_id: UUID
    organization_name: str
    role: Role
    permissions: list[Permission]


class SessionOut(BaseModel):
    user: UserOut
    memberships: list[MembershipOut]


class OrganizationIn(Input):
    name: Name


class OrganizationOut(Output):
    id: UUID
    name: str
    created_at: datetime


class MemberOut(BaseModel):
    user_id: UUID
    email: str
    name: str
    role: Role
    joined_at: datetime


class RoleIn(Input):
    role: Role


class InvitationIn(Input):
    email: Email
    role: Role = Role.DEVELOPER


class InvitationOut(Output):
    id: UUID
    email: str
    role: Role
    expires_at: datetime
    created_at: datetime


class InvitationCreatedOut(InvitationOut):
    # Shown once. AgentForge does not send email yet, so the inviter shares the link.
    accept_url: str


class InvitationAcceptIn(Input):
    token: Annotated[str, StringConstraints(max_length=200)]


class WorkspaceIn(Input):
    name: Name
    restricted: bool = False


class WorkspacePatch(Input):
    name: Name | None = None
    restricted: bool | None = None


class WorkspaceOut(Output):
    id: UUID
    name: str
    restricted: bool
    created_at: datetime


class WorkspaceMemberIn(Input):
    user_id: UUID


class ProjectIn(Input):
    workspace_id: UUID
    name: Name
    description: str = Field(default="", max_length=2000)


class ProjectPatch(Input):
    name: Name | None = None
    description: str | None = Field(default=None, max_length=2000)
    archived: bool | None = None


class ProjectOut(Output):
    id: UUID
    workspace_id: UUID
    name: str
    description: str
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None


class AuditLogOut(BaseModel):
    id: UUID
    action: str
    resource_type: str
    resource_id: UUID | None
    actor_name: str | None
    details: dict
    created_at: datetime
