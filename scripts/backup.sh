#!/bin/sh
# Saves the database and the documents of the Compose installation: scripts/backup.sh DIRECTORY
# The application can keep running. CREDENTIAL_ENCRYPTION_KEY is not part of the backup.
set -eu
# The files hold the data of every organization.
umask 077
target=${1:?usage: scripts/backup.sh DIRECTORY}
mkdir -p "$target"
if [ -e "$target/database.dump" ]; then
  echo "$target already holds a backup." >&2
  exit 1
fi
# The database comes first. A document stored in between is then an extra file, not a missing one.
docker compose exec -T postgres \
  sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' > "$target/database.partial"
docker compose --profile app run --rm --no-deps -T api \
  sh -c 'cd /var/lib/agentforge/documents && tar -cf - .' > "$target/documents.tar"
mv "$target/database.partial" "$target/database.dump"
echo "Saved to $target. Keep CREDENTIAL_ENCRYPTION_KEY in another place."
