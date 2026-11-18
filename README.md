# Wiser

An always-on learning agent. Give it one short topic and it plans a course,
then keeps you on track over Telegram.

This repository is at **Phase 1: the event backbone**. There is no learning
content yet. What exists is the durable substrate every later phase sits on:
an event inbox, timers, an outbox with idempotent sending, and a worker that
processes at most one run at a time.

## Quick start

```bash
cp .env.example .env          # then fill in the bot token and your user ID
docker compose up -d          # Caddy, Postgres, and one app container
docker compose logs -f app
```

Polling mode needs no public endpoint, no domain and no TLS, so the whole
loop runs on a laptop with nothing but a bot token from BotFather.

Local development without Docker, from the repository root:

```bash
uv sync --project backend
uv run --directory backend alembic upgrade head
uv run --directory backend wiser run
```

## Repository layout

This is a monorepo. Every service lives here.

| Path | What |
| :---- | :---- |
| `backend/` | The Python application. Four independent modules plus shared layers |
| `backend/migrations/` | Alembic migrations. One so far |
| `backend/tests/` | The 25 automated test cases defined in the plan's QA section |
| `backend/scripts/` | Backup, restore, secret scan, container entrypoint |
| `dashboard/` | Reserved for the Next.js dashboard. Phase 5, not started |
| `infra/` | Caddy configuration |
| `docker-compose.yml` | Orchestrates every service, so it stays at the root |
| `docs/Wiser/DOCUMENTATION.md` | How the system works and how to operate it |
| `docs/plans/` | The implementation plan. v4 is current |
| `docs/adr/` | Six architecture decisions, with the reasoning |
| `docs/user_testing_documentation.md` | Ten manual test procedures |

## Checks

```bash
# A throwaway Postgres for the integration tests.
docker run --rm -d --name wiser-test-db -p 5433:5432 \
  -e POSTGRES_PASSWORD=test -e POSTGRES_DB=wiser_test postgres:16
export WISER_TEST_DSN=postgresql://postgres:test@127.0.0.1:5433/wiser_test

cd backend
uv run ruff check . && uv run ruff format --check .
uv run lint-imports                    # AC-23, the module boundary
uv run python scripts/secret_scan.py   # AC-21
uv run pytest
```

Integration tests skip without `WISER_TEST_DSN`. That is deliberate: a
skipped delivery guarantee test that reports success is worse than no test.
