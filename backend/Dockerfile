# Wiser backend image. Build context is backend/.
#
# ADR 0002 puts the API, scheduler, worker and sender in one container, run as
# concurrent asyncio tasks by wiser.run. The four independent entrypoints
# still exist (python -m wiser.api and so on), so splitting into separate
# containers later is a Compose change rather than a rebuild of this image.

FROM python:3.13-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

# ADR 0006 chose uv so the image and the local environment agree by
# construction rather than by discipline.
COPY --from=ghcr.io/astral-sh/uv:0.9.5 /uv /usr/local/bin/uv

WORKDIR /app

# Dependencies first, so a source change does not invalidate the layer.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-dev

COPY src/ ./src/
COPY migrations/ ./migrations/
COPY alembic.ini ./
COPY scripts/entrypoint.sh ./scripts/entrypoint.sh
RUN uv sync --frozen --no-dev && chmod +x ./scripts/entrypoint.sh

# Nothing in this process needs root.
#
# The course directory is created here, owned by that user, because Docker
# initialises a new named volume from whatever the image has at the mount
# point, ownership included. Without this the volume arrives owned by root,
# the non-root process cannot write to it, and ADR 0010's startup check does
# exactly what it is supposed to do: refuse to start. That is correct
# behaviour reporting a packaging defect, and the defect is here.
#
# The path matches the course_files mount in docker-compose.yml and the
# WISER_COURSE_FILES_DIR default. All three move together or none do.
RUN useradd --create-home --uid 10001 wiser \
    && mkdir -p /var/lib/wiser/courses \
    && chown -R wiser:wiser /app /var/lib/wiser
USER wiser

EXPOSE 8000

ENTRYPOINT ["./scripts/entrypoint.sh"]
CMD ["python", "-m", "wiser.run"]
