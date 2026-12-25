"""find work that no queue holds any more"""

from collections.abc import Sequence

from alembic import op

from agentforge.core.config import get_settings

revision: str = "0014"
down_revision: str | Sequence[str] | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Runs inside a workflow or an experiment are left out: whatever started them looks after them.
_BODY = """
  SELECT organization_id, 'agent_run', id, NULL::integer FROM agent_runs
  WHERE status IN ('queued', 'running') AND node_execution_id IS NULL AND experiment_id IS NULL
    AND coalesce(started_at, created_at) < now() - idle
  UNION ALL
  SELECT organization_id, 'workflow_run', id, NULL FROM workflow_runs
  WHERE (status = 'queued' AND created_at < now() - idle)
    OR (status = 'running' AND lease_expires_at < now() - interval '1 minute')
  UNION ALL
  SELECT a.organization_id, 'approval', a.id, NULL FROM approvals a
  LEFT JOIN agent_runs r ON r.id = a.agent_run_id
  LEFT JOIN workflow_runs w ON w.id = a.workflow_run_id
  WHERE coalesce(r.status, w.status) = 'waiting_approval' AND (
    (a.status = 'pending' AND a.expires_at < now() - idle)
    OR (a.status IN ('approved', 'rejected', 'expired') AND a.decided_at < now() - idle
      AND NOT EXISTS (
        SELECT 1 FROM approvals later
        WHERE later.created_at > a.created_at
          AND (later.agent_run_id = a.agent_run_id OR later.workflow_run_id = a.workflow_run_id)
      ))
  )
  UNION ALL
  SELECT organization_id, 'experiment', id, stretch FROM experiments
  WHERE status IN ('queued', 'running')
    AND coalesce(lease_expires_at, started_at, created_at) < now() - idle
  UNION ALL
  SELECT organization_id, 'document', id, generation FROM documents
  WHERE status IN ('pending', 'processing') AND created_at < now() - idle
"""


def upgrade() -> None:
    op.execute(
        "CREATE FUNCTION stranded_work(idle interval) "
        "RETURNS TABLE(organization_id uuid, kind text, id uuid, part integer) "
        "LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp "
        f"AS $${_BODY}$$"
    )
    op.execute("REVOKE EXECUTE ON FUNCTION stranded_work(interval) FROM PUBLIC")
    app_user = get_settings().postgres_app_user
    op.execute(f'GRANT EXECUTE ON FUNCTION stranded_work(interval) TO "{app_user}"')


def downgrade() -> None:
    op.execute("DROP FUNCTION stranded_work(interval)")
