#!/bin/sh
# Used by CI: backs up the running installation, erases it, restores it and compares.
# DESTROYS the volumes of the Compose project. Never run it where data matters.
set -eu
[ "${CI:-}" = true ] || { echo "This erases all data and runs only in CI." >&2; exit 1; }
summary() {
  docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At' <<'SQL'
SELECT 'users', count(*) FROM users
UNION ALL SELECT 'agent_versions', count(*) FROM agent_versions
UNION ALL SELECT 'workflow_runs', count(*) FROM workflow_runs
UNION ALL SELECT 'documents', count(*) FROM documents
UNION ALL SELECT 'policies', count(*) FROM pg_policies
ORDER BY 1;
SQL
  docker compose --profile app run --rm --no-deps -T api \
    sh -c 'cd /var/lib/agentforge/documents && find . -type f -exec sha256sum {} + | sort'
}
work=$(mktemp -d)
docker compose --profile app stop web api worker
summary > "$work/before"
scripts/backup.sh "$work/backup"
docker compose --profile app --profile demo down -v
scripts/restore.sh "$work/backup"
summary > "$work/after"
cat "$work/after"
grep -q '^documents|[1-9]' "$work/after"
diff "$work/before" "$work/after"
docker compose --profile app up -d --wait
