#!/usr/bin/env bash
# S3. Daily Postgres backup.
#
# Run from the repository root, which is where docker-compose.yml lives.
# Intended for a host
# crontab entry such as:
#
#   15 3 * * * cd /srv/wiser && ./backend/scripts/backup.sh >> /var/log/wiser-backup.log 2>&1
#
# The alternative is the opt-in backup service in docker-compose.yml. Use one
# or the other, not both.
#
# A backup that has never been restored is not a backup. scripts/restore.sh
# performs the drill, and manual test 8 requires it to have been run once
# before the first release.
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-./backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
DB_SERVICE="${DB_SERVICE:-db}"
DB_USER="${POSTGRES_USER:-wiser}"
DB_NAME="${POSTGRES_DB:-wiser}"

mkdir -p "$BACKUP_DIR"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
target="$BACKUP_DIR/wiser-$stamp.sql.gz"

echo "backing up $DB_NAME to $target"
docker compose exec -T "$DB_SERVICE" \
	pg_dump --clean --if-exists -U "$DB_USER" "$DB_NAME" | gzip >"$target"

if [ ! -s "$target" ]; then
	echo "backup is empty, failing loudly rather than keeping a useless file" >&2
	rm -f "$target"
	exit 1
fi

find "$BACKUP_DIR" -name 'wiser-*.sql.gz' -mtime "+$RETENTION_DAYS" -delete
echo "backup complete: $(du -h "$target" | cut -f1)"
