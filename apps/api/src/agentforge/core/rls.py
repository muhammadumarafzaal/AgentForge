"""Helpers used by migrations to grant access and enable row-level security."""

from alembic import op

from agentforge.core.config import get_settings

TENANT_CHECK = "organization_id = app_current_org()"


def grant(table: str, privileges: str = "SELECT, INSERT, UPDATE, DELETE") -> None:
    op.execute(f'GRANT {privileges} ON {table} TO "{get_settings().postgres_app_user}"')


def protect(
    table: str,
    *,
    using: str = TENANT_CHECK,
    check: str = TENANT_CHECK,
    privileges: str = "SELECT, INSERT, UPDATE, DELETE",
) -> None:
    """Grant the app role access to a tenant table, restricted by an RLS policy."""
    grant(table, privileges)
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenant_isolation ON {table} USING ({using}) WITH CHECK ({check})")
