#!/usr/bin/env bash
# S3 and AC-20. Restore both backup artifacts and verify them.
#
#   ./backend/scripts/restore.sh backups/wiser-20261118T031500Z.sql.gz wiser_restore_check
#
# ADR 0010 made a complete restore two artifacts rather than one, so this
# script also extracts the matching course file archive, found by swapping the
# .sql.gz suffix for -courses.tar.gz. A database restored from today against
# files from yesterday is a subtly broken course rather than an obviously
# broken one, which is why the pair is located by its shared stamp instead of
# being passed separately.
#
# The second argument names a NEW database. This script refuses to write over
# the live one, and it extracts the files to a new directory for the same
# reason: a restore drill that can destroy production is a liability rather
# than a rehearsal.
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

# ----------------------------------------------------------- course files
COURSE_ARCHIVE="${COURSE_ARCHIVE:-${ARCHIVE%.sql.gz}-courses.tar.gz}"
RESTORE_DIR="${RESTORE_DIR:-./restore-check-courses}"

echo
if [ ! -f "$COURSE_ARCHIVE" ]; then
	echo "no course file archive at $COURSE_ARCHIVE" >&2
	echo "the database alone is not a complete restore under ADR 0010." >&2
	exit 1
fi

if [ -e "$RESTORE_DIR" ]; then
	echo "refusing to extract over the existing directory '$RESTORE_DIR'" >&2
	exit 1
fi

echo "extracting $COURSE_ARCHIVE to $RESTORE_DIR"
mkdir -p "$RESTORE_DIR"
tar -xzf "$COURSE_ARCHIVE" -C "$RESTORE_DIR"

echo
echo "course files restored:"
find "$RESTORE_DIR" -name 'course.md' -print | sed 's/^/  /'
echo "  $(find "$RESTORE_DIR" -name 'course.md' | wc -l | tr -d ' ') course file(s)"

echo
echo "compare these against the live counts recorded in manual test 8 step 1."
echo "AC-20 needs both artifacts to match: a course row in the database must"
echo "have its course.md in the extracted tree, and both must come from the"
echo "same stamp."
