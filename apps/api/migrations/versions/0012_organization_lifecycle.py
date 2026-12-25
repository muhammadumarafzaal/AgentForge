"""organization export and deletion"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from agentforge.core.config import get_settings
from agentforge.core.rls import protect

revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The worker acts for no organization when it looks for what is due, and the application role may
# not delete an organization or its append-only tables. Each function does one fixed thing, and
# deletes only what is due.
_SECURITY = "SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp"
_FUNCTIONS = {
    "expired_exports()": (
        "RETURNS TABLE(organization_id uuid, export_id uuid) LANGUAGE sql STABLE",
        "SELECT e.organization_id, e.id FROM data_exports e WHERE e.expires_at <= now()",
    ),
    "organizations_to_delete()": (
        "RETURNS SETOF uuid LANGUAGE sql STABLE",
        "SELECT id FROM organizations WHERE deletion_at <= now()",
    ),
    "delete_organization(target uuid)": (
        "RETURNS boolean LANGUAGE plpgsql",
        """
        BEGIN
          PERFORM 1 FROM organizations WHERE id = target AND deletion_at <= now() FOR UPDATE;
          IF NOT FOUND THEN
            RETURN false;
          END IF;
          -- These refer to rows that the cascade could remove before them.
          DELETE FROM memory_entries WHERE organization_id = target;
          DELETE FROM agent_runs WHERE organization_id = target;
          DELETE FROM organizations WHERE id = target;
          RETURN true;
        END
        """,
    ),
}


def upgrade() -> None:
    op.add_column(
        "organizations", sa.Column("deletion_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_table(
        "data_exports",
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "ready",
                "failed",
                name="status",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("storage_key", sa.String(length=200), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_data_exports_organization_id"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
            name=op.f("fk_data_exports_requested_by"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_data_exports")),
    )
    op.create_index(op.f("ix_data_exports_organization_id"), "data_exports", ["organization_id"])
    protect("data_exports")

    app_user = get_settings().postgres_app_user
    for signature, (returns, body) in _FUNCTIONS.items():
        op.execute(f"CREATE FUNCTION {signature} {returns} {_SECURITY} AS $${body}$$")
        name = signature.replace("target ", "")
        op.execute(f"REVOKE EXECUTE ON FUNCTION {name} FROM PUBLIC")
        op.execute(f'GRANT EXECUTE ON FUNCTION {name} TO "{app_user}"')


def downgrade() -> None:
    for signature in _FUNCTIONS:
        op.execute(f"DROP FUNCTION {signature.replace('target ', '')}")
    op.drop_table("data_exports")
    op.drop_column("organizations", "deletion_at")
