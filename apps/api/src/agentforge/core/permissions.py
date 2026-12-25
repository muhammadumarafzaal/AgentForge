from enum import StrEnum


class Role(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    DEVELOPER = "developer"
    EVALUATOR = "evaluator"
    VIEWER = "viewer"


class Permission(StrEnum):
    READ = "read"
    ORG_MANAGE = "org:manage"
    MEMBERS_MANAGE = "members:manage"
    WORKSPACES_MANAGE = "workspaces:manage"
    AUDIT_READ = "audit:read"
    PROJECTS_WRITE = "projects:write"
    PROVIDERS_MANAGE = "providers:manage"
    AGENTS_WRITE = "agents:write"
    AGENTS_RUN = "agents:run"
    MCP_MANAGE = "mcp:manage"
    DEPLOYMENTS_WRITE = "deployments:write"
    # API keys and webhooks, which let other systems in and send data out.
    API_ACCESS_MANAGE = "api_access:manage"
    APPROVALS_DECIDE = "approvals:decide"
    KNOWLEDGE_WRITE = "knowledge:write"
    EVALUATIONS_WRITE = "evaluations:write"


_VIEWER = {Permission.READ}
_EVALUATOR = _VIEWER | {Permission.AGENTS_RUN, Permission.EVALUATIONS_WRITE}
_DEVELOPER = _EVALUATOR | {
    Permission.PROJECTS_WRITE,
    Permission.AGENTS_WRITE,
    Permission.DEPLOYMENTS_WRITE,
    Permission.KNOWLEDGE_WRITE,
}
_ADMIN = _DEVELOPER | {
    Permission.MEMBERS_MANAGE,
    Permission.WORKSPACES_MANAGE,
    Permission.AUDIT_READ,
    Permission.PROVIDERS_MANAGE,
    Permission.MCP_MANAGE,
    Permission.API_ACCESS_MANAGE,
    Permission.APPROVALS_DECIDE,
}

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.VIEWER: frozenset(_VIEWER),
    Role.EVALUATOR: frozenset(_EVALUATOR),
    Role.DEVELOPER: frozenset(_DEVELOPER),
    Role.ADMIN: frozenset(_ADMIN),
    Role.OWNER: frozenset(Permission),
}

_RANK = {
    Role.VIEWER: 0,
    Role.EVALUATOR: 1,
    Role.DEVELOPER: 2,
    Role.ADMIN: 3,
    Role.OWNER: 4,
}


def can_assign(actor: Role, target: Role) -> bool:
    """A member may only grant or change roles up to their own level."""
    return _RANK[actor] >= _RANK[target]
