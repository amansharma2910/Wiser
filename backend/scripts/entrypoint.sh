#!/bin/sh
# Migrate, then run. Alembic is idempotent, so a restart is safe.
#
# Migrations run here rather than in a separate service because there is
# exactly one application container and no rolling deploy to coordinate with.
set -e

echo "running database migrations"
alembic upgrade head

echo "starting: $*"
exec "$@"
