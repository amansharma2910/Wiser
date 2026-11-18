#!/usr/bin/env bash
# S3 and AC-20. Restore a backup into a clean database and verify it.
#
#   ./backend/scripts/restore.sh backups/wiser-20261118T031500Z.sql.gz wiser_restore_check
#
# The second argument names a NEW database. This script refuses to write over
# the live one, because a restore drill that can destroy production is a
# liability rather than a rehearsal.
set -euo pipefail

ARCHIVE="${1:?usage: restore.sh <archive.sql.gz> <target-database>}"
TARGET_DB="${2:?usage: restore.sh <archive.sql.gz> <target-database>}"
DB_SERVICE="${DB_SERVICE:-db}"
DB_USER="${POSTGRES_USER:-wiser}"
LIVE_DB="${POSTGRES_DB:-wiser}"

if [ "$TARGET_DB" = "$LIVE_DB" ]; then
	echo "refusing to restore over the live database '$LIVE_DB'" >&2
	exit 1
fi

echo "creating $TARGET_DB"
docker compose exec -T "$DB_SERVICE" psql -U "$DB_USER" -d postgres \
	-c "drop database if exists $TARGET_DB" \
	-c "create database $TARGET_DB"

echo "restoring $ARCHIVE"
gunzip -c "$ARCHIVE" | docker compose exec -T "$DB_SERVICE" psql -U "$DB_USER" -d "$TARGET_DB"

echo
echo "row counts in the restored database:"
docker compose exec -T "$DB_SERVICE" psql -U "$DB_USER" -d "$TARGET_DB" -c \
	"select 'events' as table, count(*) from events
	 union all select 'timers', count(*) from timers
	 union all select 'outbox', count(*) from outbox
	 union all select 'runs', count(*) from runs
	 union all select 'system_state', count(*) from system_state;"

echo
echo "compare these against the live counts recorded in manual test 8 step 1."
