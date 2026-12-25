#!/bin/sh
# Restores a backup into a new, empty Compose installation: scripts/restore.sh DIRECTORY
# Put the old CREDENTIAL_ENCRYPTION_KEY into .env first. Start the application afterwards.
set -eu
source=${1:?usage: scripts/restore.sh DIRECTORY}
[ -r "$source/database.dump" ] && [ -r "$source/documents.tar" ] || {
  echo "$source holds no complete backup." >&2
  exit 1
}
docker compose up -d --wait postgres
tables=$(docker compose exec -T postgres sh -c \
  "psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -Atc \"SELECT count(*) FROM pg_tables WHERE schemaname = 'public'\"")
if [ "$tables" != 0 ]; then
  echo "The database is not empty. Nothing was changed." >&2
  exit 1
fi
docker compose exec -T postgres \
  sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --exit-on-error --single-transaction' \
  < "$source/database.dump"
docker compose --profile app run --rm --no-deps -T api \
  sh -c 'cd /var/lib/agentforge/documents && tar -xf -' < "$source/documents.tar"
echo "Restored. Start the application with: docker compose --profile app up -d --wait"
