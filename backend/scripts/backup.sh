#!/usr/bin/env bash
# S3. Daily backup of both artifacts.
#
# ADR 0010 retired the claim that a pg_dump restore recovers everything. The
# markdown course files are authoritative for the narrative half of course
# state, so a complete backup is the database dump plus the file archive,
# taken from the same run. They share a timestamp for that reason, and a
# failure in either one removes both rather than leaving a half backup that
# looks complete.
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
APP_SERVICE="${APP_SERVICE:-app}"
DB_USER="${POSTGRES_USER:-wiser}"
DB_NAME="${POSTGRES_DB:-wiser}"
COURSE_DIR="${COURSE_DIR:-/var/lib/wiser/courses}"

mkdir -p "$BACKUP_DIR"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
target="$BACKUP_DIR/wiser-$stamp.sql.gz"
courses="$BACKUP_DIR/wiser-$stamp-courses.tar.gz"

echo "backing up $DB_NAME to $target"
docker compose exec -T "$DB_SERVICE" \
	pg_dump --clean --if-exists -U "$DB_USER" "$DB_NAME" | gzip >"$target"

if [ ! -s "$target" ]; then
	echo "database backup is empty, failing loudly rather than keeping a useless file" >&2
	rm -f "$target"
	exit 1
fi

echo "archiving course files from $APP_SERVICE:$COURSE_DIR to $courses"
docker compose exec -T "$APP_SERVICE" tar -cz -C "$COURSE_DIR" . >"$courses"

if [ ! -s "$courses" ]; then
	# An empty tarball is a real possibility before the first course exists,
	# but a zero byte file is not: tar always writes a header. A zero byte
	# file here means the command failed.
	echo "course file archive is empty, removing both artifacts" >&2
	rm -f "$target" "$courses"
	exit 1
fi

find "$BACKUP_DIR" -name 'wiser-*.sql.gz' -mtime "+$RETENTION_DAYS" -delete
find "$BACKUP_DIR" -name 'wiser-*-courses.tar.gz' -mtime "+$RETENTION_DAYS" -delete
echo "backup complete: database $(du -h "$target" | cut -f1), courses $(du -h "$courses" | cut -f1)"
