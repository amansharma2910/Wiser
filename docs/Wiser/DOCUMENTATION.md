# Wiser Documentation

Last updated: 2026-11-18, after the Phase 1 event-backbone implementation and
the move to a monorepo layout.

Wiser is an always-on learning agent for a single user. One short topic
becomes a planned course, and the agent keeps the learner on track over
Telegram. Source of scope is docs/PRD-Wiser.md.

This document describes the system as built. Phase 1 is the event backbone
and carries no learning content: the agent echoes, sets timers, and proves it
can do so without losing or duplicating anything.

## Project Structure

This is a monorepo. Every service Wiser needs lives here.

```
backend/          the Python application, below
dashboard/        reserved for the Next.js dashboard. Phase 5, not started
infra/            Caddy configuration
docs/             PRD, plans, ADRs, metrics, features, roadmap
docker-compose.yml   orchestrates every service, so it stays at the root
.env.example      one environment file for every service
```

The backend:

```
backend/src/wiser/
  config.py            every operational parameter from ADR 0006
  clock.py             injectable time, so tests need no sleeps
  logging.py           structured JSON logs, correlation IDs, secret redaction
  db.py                asyncpg pool and the single-run advisory lock
  models.py            channel neutral domain types
  repository.py        every SQL statement in the system
  ids.py               run IDs and idempotency key derivation
  debounce.py          the batching decision, as pure arithmetic
  quiet_hours.py       the quiet window, as pure arithmetic
  outbox_state.py      the outbox state machine and its legal transitions
  state_keys.py        keys in the system_state table
  ingest.py            the one ingest path both transports share
  factories.py         construction of concrete adapters
  runtime.py           shared process bootstrap
  run.py               composition root for the single-process deployment
  cli.py               operator commands

  channels/            M13. base.py, telegram.py, fake.py
  telemetry/           ADR 0004. base.py, posthog.py
  alerts/              ADR 0003. base.py, resend.py, service.py
  transport/           M1. polling.py, drain.py, switch.py

  api/                 webhook receiver, health view, scheduler watchdog
  scheduler/           timer tick and webhook health poll
  worker/              batch claiming, the handler, atomic commit
  sender/              outbox draining, retries, the ambiguous send policy

  verify.py            assisted live verification against the real Bot API
  faults.py            deliberate crash points for manual tests 6 and 7

backend/migrations/versions/   Alembic. 0001_event_backbone.py
backend/tests/                 unit, integration, contract, static, plus support
backend/scripts/               entrypoint, backup, restore, secret scan
```

Forty-nine Python modules, roughly 5,600 lines of source and 3,300 lines of
tests.

Each of `api`, `scheduler`, `worker` and `sender` has a `__main__.py`, so
each runs alone with `python -m wiser.<module>`. ADR 0002 runs them together
in one container through `wiser.run`, and the separate entrypoints are what
keep a later split a Compose change rather than a rewrite.

## Third-Party Dependencies

| Package | Version | Purpose |
| :---- | :---- | :---- |
| fastapi | 0.163.2 | The webhook receiver and the health endpoint |
| uvicorn | 0.54.0 | ASGI server, run programmatically from wiser.run |
| asyncpg | 0.32.0 | Postgres driver. Strictly async, per ADR 0002 constraint 1 |
| alembic | 1.20.1 | Migrations, from the first commit per ADR 0001 |
| sqlalchemy[asyncio] | 2.1.9 | Required by Alembic. Not used for queries |
| greenlet | 3.5.6 | Transitive, required by SQLAlchemy's asyncio support |
| pydantic | 2.14.3 | Payload and configuration validation |
| pydantic-settings | 2.16.3 | Environment configuration |
| httpx | 0.28.1 | Outbound HTTP to Telegram, Resend and PostHog. Async |

Development only: pytest 9.2.0, pytest-asyncio 1.5.0, ruff 0.17.5,
import-linter 2.16.

Managed by uv with a committed lockfile (ADR 0006), so a rebuild months from
now resolves the same versions. There is no PostHog or Resend SDK: both are
one HTTP call, and a thin adapter is cheaper than a dependency.

## Cross-Module Dependency Map

The binding constraint from ADR 0002: **the API, scheduler, worker and sender
never import one another.** They communicate only through Postgres. This is
enforced by an import-linter contract (AC-23) that runs in pre-commit, in CI,
and as automated test case 24.

```
                    composition roots
          wiser.run          wiser.cli          wiser.<module>.__main__
               |                  |                      |
               +------------------+----------------------+
                                  | builds and injects
                                  v
        +---------+---------+-----+-----+---------+
        |         |         |           |         |
      api     scheduler   worker      sender    (no edges between these)
        |         |         |           |
        +---------+---------+-----------+
                        | all depend on
                        v
      ingest, transport, repository, db, config, clock, logging,
      models, quiet_hours, debounce, ids, outbox_state, state_keys
                        |
                        v
            channels / telemetry / alerts (ports)
                        |
                        v
                     Postgres
```

Three contracts hold:

1. **AC-23**: `api`, `scheduler`, `worker` and `sender` are independent.
2. **Shared layers never import a module.** The arrow points one way only.
3. **M13**: the processing core (`worker.service`, `worker.handler`,
   `ingest`, `transport.polling`, `transport.drain`, `repository`) never
   imports `channels.telegram`. Only a composition root constructs a concrete
   adapter, and it injects it.

## Setup and Run Instructions

### Prerequisites

Four accounts, all free at this volume:

1. A Telegram bot from BotFather. Send it `/start` once from your own
   account, because a bot cannot message you until you open the conversation.
2. Your numeric Telegram user ID. Message @userinfobot to find it.
3. A Resend account for alert email (optional; alerts are logged without it).
4. A PostHog project in the **US** region (optional; emission is disabled
   without a key).

No SIM, no subscription, and no host. Polling mode needs none of them.

### Local development

Run everything from the repository root. The backend is a uv project inside
`backend/`, and `.env` lives at the root so Compose and the backend share one
file. Settings looks for it at the repository root first and in the current
directory second, so both invocation styles work.

```bash
cp .env.example .env                              # token and user ID
uv sync --project backend
uv run --directory backend alembic upgrade head
uv run --directory backend wiser run
```

### Docker Compose

```bash
cp .env.example .env
docker compose up -d            # caddy, db, app
docker compose logs -f app
```

Three services, per ADR 0002. Postgres has no published port: it is reachable
only from the Compose network, which is M17. Caddy is only needed for webhook
mode and the Phase 5 dashboard.

### Switching transport

Set `WISER_TRANSPORT_MODE` and restart. The application configures Telegram
on startup, because the two transports are mutually exclusive and Telegram
returns 409 if both are active.

Polling mode calls `deleteWebhook` **without** `drop_pending_updates`, so
switching to polling preserves any backlog and is also the first half of the
drain procedure.

### Operator commands

| Command | What it does |
| :---- | :---- |
| `wiser health` | Inbox, outbox and timer depths |
| `wiser inject-update '<json>' --times 10` | Feed a raw update through the ingest path. Manual test 2 |
| `wiser seed-timers --count 50 --hours 24` | Seed the accuracy soak. Manual test 5 |
| `wiser verify-live` | Assisted verification against the real Bot API. Covers manual tests 1 and 2 |
| `wiser timer-report` | Real-clock timer accuracy against the 5 minute target. Manual test 5 |
| `wiser drain-webhook` | The S5 drain, end to end. Manual test 10 |
| `wiser webhook-info` | Inbound transport health |
| `wiser set-webhook` / `wiser delete-webhook` | Transport switching by hand |

`wiser delete-webhook --drop-pending` exists but discards queued updates.
Never use it during a drain.

### Backup and restore

S3 requires a daily backup and a restore that has actually been executed.

```bash
./backend/scripts/backup.sh                           # host crontab, daily
./backend/scripts/restore.sh backups/wiser-<stamp>.sql.gz wiser_restore_check
```

`restore.sh` refuses to write over the live database. An opt-in Compose
service does the same job inside Docker:
`docker compose --profile backup up -d`.

The drill was executed on 2026-11-18 against a live stack: three events,
three outbox rows and one run backed up and restored with matching counts,
and the restored database had zero claimable rows, so a restored instance
resends nothing.

### Checks

```bash
docker run --rm -d --name wiser-test-db -p 5433:5432 \
  -e POSTGRES_PASSWORD=test -e POSTGRES_DB=wiser_test postgres:16
export WISER_TEST_DSN=postgresql://postgres:test@127.0.0.1:5433/wiser_test

cd backend
uv run ruff check . && uv run ruff format --check .
uv run lint-imports                                    # AC-23
uv run python scripts/secret_scan.py                   # AC-21
uv run pytest
```

The secret scan always covers the whole monorepo, whatever directory it is
run from, because it anchors on the git toplevel rather than the cwd.

Integration tests skip without `WISER_TEST_DSN`, deliberately: a skipped
delivery guarantee test that reports success is worse than no test.

## Architectural Overview

### The loop

```
Telegram ──(webhook or getUpdates)──> ingest ──> events
                                                   |
scheduler ──(60s tick)──> timers ──fired──────────>+
                                                   |
                                      debounce 3s  v
                                            worker claims a batch
                                                   |
                                   one transaction |
                                                   v
                                   outbox + timers + events done + run
                                                   |
                                   sender ─────────+──> Telegram
```

Everything is durable at every step, and nothing is acknowledged before it is
stored.

### The five guarantees, and where each lives

| Guarantee | Mechanism | Where |
| :---- | :---- | :---- |
| An update delivered twice is processed once | Partial unique index on `events.update_id` | `repository.insert_telegram_event` |
| A burst produces one run, not several | Debounce on the newest pending event | `debounce.ready_to_claim` |
| Only one run at a time | `pg_try_advisory_lock` on a dedicated connection | `db.Database.advisory_lock` |
| A crashed run loses nothing and duplicates nothing | Claim commits alone with a lease; the outcome commits atomically | `worker.service.Worker` |
| Nothing sends at 02:00 | Quiet hours gate at queue time and again at send time | `quiet_hours`, `sender.service` |

### Acknowledgement contract

The two transports acknowledge differently, and both rules are the same rule:
never acknowledge an update that is not stored.

- **Webhook**: HTTP 200 only after the insert commits. A storage failure
  returns 503 so Telegram retries.
- **Polling**: the stored offset advances in the same transaction as the
  insert. A rejected update still advances the offset, because an update from
  a non-allowlisted sender is never written to `events` and would otherwise
  be refetched forever.

### The one guarantee that is a policy

The Bot API has no idempotency key and, more consequentially, no method for a
bot to read back its own sent messages. A process death between dispatching
`sendMessage` and recording the returned `message_id` leaves an outcome that
is permanently unknowable.

ADR 0005 chose the policy: **prefer redelivery over silent loss.** A row left
in `sending` past 60 seconds is sent again. A duplicated lesson is mildly
annoying; a lost lesson is a missed session that the nudge policy escalates
against the user. The window is narrowed to one network round trip, not
closed, because it cannot be closed.

### Schema

Four backbone tables from ADR 0001, plus one operational table.

| Table | Holds |
| :---- | :---- |
| `events` | The inbox. Inbound updates and fired timers, with status, lease and raw payload |
| `timers` | Scheduled work. Kinds are open ended so later phases add their own |
| `outbox` | Outbound messages with an idempotency key and a state machine |
| `runs` | The audit log PRD 7.2 requires, with model, token and cost columns null until Phase 2 |
| `system_state` | Operational cursors. See the deviation note in the feature doc |

### Deliberate crash points

Two manual procedures need the process to die at an exact moment that cannot
be hand-timed: between `sendMessage` landing and the result being recorded,
and between the claim commit and the outcome commit.

`WISER_FAULT_INJECTION` provides both, as `crash_after_send` and
`crash_before_commit`. They call `os._exit`, which skips every cleanup path,
so they stand in for SIGKILL rather than for a graceful shutdown. The default
is off, an armed process logs a CRITICAL line at startup, and `.env.example`
keeps the line commented out.

**Disarm promptly.** The app container carries `restart: unless-stopped`, so
after the deliberate crash it comes back still armed and crashes again on the
next cycle: roughly one extra delivered copy per 60 seconds for
`crash_after_send`, and one consumed attempt per lease expiry for
`crash_before_commit`, which eventually dead letters the batch by design.
Manual tests 6 and 7 say so at the step where it matters. For a controlled
run, use a one-off container instead, which has no restart policy:

```bash
docker compose stop app
docker compose run --rm -e WISER_FAULT_INJECTION=crash_after_send app python -m wiser.run
```

### Suppressing quiet hours for a test

The default window is 22:00 to 08:00 local, which means the send path cannot
be exercised by hand during the hours a developer is most likely to be
testing. `WISER_QUIET_HOURS_ENABLED=false` suppresses the window without
touching `WISER_QUIET_HOURS_START` or `WISER_QUIET_HOURS_END`, so the
configured times stay readable and nobody has to remember to restore them.

The mechanism reuses what `QuietHours` already means by disabled: a zero
length window. `Settings.quiet_hours` collapses `end` onto `start` when the
flag is false, so every consumer (worker, sender, health endpoint) inherits
the answer through the same property and no call site branches on the flag.

Like fault injection, this is a debug affordance nobody should discover by
accident, so it announces itself three ways:

- `build_runtime` logs a CRITICAL line at startup naming the window it is
  suppressing.
- The `wiser started` line reads `"quiet_hours": "disabled"` rather than a
  window that is not being honoured.
- `/health` reports `quiet_hours.enabled`, so the state is visible remotely
  without shell access.

```bash
# Compose reads .env only when a container is created, so restart is not
# enough. Recreate it.
docker compose up -d app
```

**The flag does not release messages already parked.** Release time is
computed at queue time rather than at send time, which is what makes the
pacing survive a restart, so rows queued before the flag was set keep the
`send_after` they were given. Send a fresh message to exercise the path, or
move `send_after` back by hand for the existing rows.

### Telemetry and alerting

Both are ports with null implementations, so the system runs end to end with
neither configured.

- **Telemetry** emits the eighteen event taxonomy to PostHog Cloud US. The
  tracking plan names the implementation call site for every event, so drift
  between the two is visible.
  Emission is queued and never awaited, so a PostHog outage cannot delay a
  message. Postgres stays the system of record and every metric is
  reconstructable in SQL (ADR 0004).
- **Alerts** go by email through Resend. This is the only component with no
  Telegram dependency, which is the entire point of ADR 0003 as amended.
  Alert failures are logged and surfaced on the health endpoint; they never
  crash a caller or block a run.

### What Phase 2 inherits

- A schema it can query directly, with the cost columns already present.
- A channel adapter interface, so WhatsApp is a new implementation rather
  than a rewrite.
- A worker whose handler is a pure function of the claimed batch. Replacing
  `worker/handler.py` with a LangGraph agent changes nothing about the
  transaction boundaries around it.
- An event taxonomy that already carries the properties Phase 2's cost
  dashboard needs.
