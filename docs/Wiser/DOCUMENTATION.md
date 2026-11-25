# Wiser Documentation

Last updated: 2026-11-25, after the Phase 5 implementation on
`feat/surfaces`: voice answers, the dashboard with the settings record and
the Composio calendar connection, and the Octen search fallback. Phases 3 to
5 are built but unshipped, and nothing from Phase 2 on has run against the
real vendors yet. Later the same day, the Phase 5 Should and Could items
were built: the dashboard's health strip, settings preview and course log,
the search counter and Exa short circuit, and the slot picker's least busy
day and calendar choice. Previously 2026-11-24, after Phase 4.

Wiser is an always-on learning agent for a single user. One short topic
becomes a planned course, and the agent keeps the learner on track over
Telegram. Source of scope is docs/PRD-Wiser.md.

This document describes the system as built.

**Phase 1** is the event backbone and carries no learning content: the agent
echoes, sets timers, and proves it can do so without losing or duplicating
anything.

**Phase 2** is the planned course. A message starts a setup conversation, the
agent sizes the course, finds and verifies reading for each topic, drafts a
syllabus and waits for approval before persisting anything. It is also the
first phase with a bill, so every model call passes through one gateway that
accounts for it and refuses to spend past a ceiling.

## Project Structure

This is a monorepo. Every service Wiser needs lives here.

```
backend/          the Python application, below
dashboard/        Phase 5, ADR 0022. The Next.js dashboard, a static export
infra/            Caddyfile, and caddy/Dockerfile, which builds the dashboard into Caddy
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

  backoff.py           the retry schedule, shared by the sender, the worker
                       and the gateway

  gateway/             Phase 2, ADR 0008. base.py, service.py, openrouter.py,
                       fake.py, pricing.py
  research/            Phase 2, ADR 0009. base.py, service.py, bands.py,
                       exa.py, fake.py, schemas.py
  planner/             Phase 2, ADR 0007 and ADR 0010. service.py, state.py,
                       markdown.py, files.py, schemas.py, prompts.py,
                       copy.py, graph.py

  session/             Phase 3, ADR 0011. service.py (the session machine),
                       state.py (routing, schedule and Leitner arithmetic),
                       slots.py (the slot picker), memory.py (recall, sync,
                       forget), entries.py (course file entries by marker),
                       prompts.py, schemas.py, copy.py
  calendar/            Phase 3, ADR 0015; since Phase 5, ADR 0023. base.py
                       (the port), composio.py, actions.py (connect, status,
                       disconnect), fake.py
  memory/              Phase 3, ADR 0013. base.py (the port), mem0.py, fake.py
  cli_learning.py      Phase 3 operator commands, registered by cli.py

  owner_support.py     Phase 4, ADR 0017. What the three owners share (course
                       load and save, messages, the spend pre-check), so none
                       imports another
  nudge/               Phase 4, ADR 0018. policy.py (pure, a registry by ID),
                       schedule.py (the one function the session engine
                       calls), service.py (the owner, and the missed pause)
  replan/              Phase 4, ADR 0019. rules.py (summary arithmetic and
                       proposal validation), service.py (the owner)
  verifier/            Phase 4, ADR 0020. service.py (the owner)
  dev_seed.py          Phase 4 test aid behind wiser dev-seed-progress. Dev
                       only; refused in production
  cli_accountability.py  Phase 4 operator commands and eval gates, registered
                       by cli.py

  speech/              Phase 5, ADR 0021. base.py (the port), elevenlabs.py,
                       fake.py, stage.py (the voice stage before the router)
  settings_record.py   Phase 5, ADR 0022. The live settings holder and the
                       settings owner
  schedule_rules.py    Phase 5. The one validation rule for the schedule
                       settings, shared by startup and the dashboard
  schedule_names.py    Phase 5. The settings owner and timer kind names
  api/auth.py          Phase 5. Supabase token verification
  api/dashboard.py     Phase 5. Every /api/dashboard route
  api/health.py        Phase 5. The one health reader behind /health and
                       the dashboard's health strip
  research/octen.py    Phase 5, ADR 0024. The fallback search adapter
  research/fetch.py    Phase 5. The direct page fetch both adapters share
  research/ledger.py   Phase 5. One search_calls row per provider call, for
                       the health view's per-provider counter
  cli_surfaces.py      Phase 5 operator commands, registered by cli.py

  verify.py            assisted live verification against the real Bot API
  faults.py            deliberate crash points for manual tests 6, 7, 15
                       and 24
```

```
backend/migrations/versions/   Alembic. 0001_event_backbone.py,
                               0002_planned_course.py, 0003_active_days.py,
                               0004_learning_loop.py, 0005_accountability.py,
                               0006_surfaces.py, 0007_surfaces_extras.py
backend/evals/                 the labelled sets: grading_set.json (grade-eval),
                               and, drafted 2026-11-24 and unconfirmed,
                               source_set.json, approval_set.json and
                               verify_intent_set.json (Phase 4 gates), and from
                               Phase 5 ten spoken items in grading_set.json and
                               voice_set_labels.json (voice gates)
backend/tests/                 unit, integration, contract, static, plus support
backend/scripts/               entrypoint, backup, restore, secret scan
```

115 Python modules, about 25,700 lines of source and 16,600 lines of tests,
plus the dashboard's few hundred lines of JavaScript.
The Phase 2, 3 and 4 packages are shared layers, not modules: they sit
below `api`, `scheduler`, `worker` and `sender` in the dependency map and
never import any of them.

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
| httpx | 0.28.1 | Outbound HTTP to Telegram, Resend, PostHog, OpenRouter, Exa, mem0, and from Phase 5 ElevenLabs, Composio, Octen and the Supabase key set. Async |
| langgraph | 1.2.23 | Phase 2, ADR 0007. Orchestrates inside one planner step, with no checkpointer |
| pyjwt[crypto] | 2.15.1 | Phase 5, ADR 0022. Verifies Supabase access tokens (ES256, RS256) |
| cryptography | 50.0.2 | Required by pyjwt's crypto extra. Its Phase 3 use, Fernet for the calendar token, was removed with ADR 0023. Brings cffi 2.1.1 and pycparser 3.12 |

Development only: pytest 9.2.0, pytest-asyncio 1.5.0, ruff 0.17.5,
import-linter 2.16.

The dashboard (`dashboard/package.json`, pinned, with a committed
`package-lock.json`): next 16.4.5 (static export only), react and react-dom
19.3.1, @supabase/supabase-js 2.119.0. Built in the Caddy image with Node 22;
no Node process runs in production.

Managed by uv with a committed lockfile (ADR 0006), so a rebuild months from
now resolves the same versions.

**There is still no vendor SDK in the backend.** PostHog, Resend, Telegram,
OpenRouter, Exa, mem0, ElevenLabs, Composio and Octen are all hand-rolled on
httpx, each behind a protocol with a fake beside
it. Every one of them is a handful of HTTP calls, and a thin adapter is
cheaper than a dependency plus its transitive tree.

LangGraph is the one framework-scale dependency, and ADR 0007 is candid that
it does little in Phase 2: a planner step is prepare, call, shape. It was
adopted so Phase 3's branching session flow would arrive against code that
anticipated it, but the session machine turned out not to need it: its steps
are a single call each, and the branching is routing, which is a plain
command table and state check (ADR 0011 decision 7 permits LangGraph within a
step but does not require it). Notably, its Postgres checkpointer is **not** used: it runs on
psycopg, which would contradict ADR 0002's asyncpg discipline, and it commits
on its own schedule inside a transaction the worker already owns.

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
      models, quiet_hours, debounce, ids, outbox_state, state_keys,
      backoff, planner, research, gateway, session,
      owner_support, nudge, replan, verifier
                        |
                        v
   channels / telemetry / alerts / gateway / research /
   calendar / memory (ports)
                        |
                        v
                     Postgres
```

Eleven contracts hold:

1. **AC-23**: `api`, `scheduler`, `worker` and `sender` are independent.
2. **Shared layers never import a module.** The arrow points one way only.
3. **M13**: the processing core (`worker.service`, `worker.handler`,
   `ingest`, `transport.polling`, `transport.drain`, `repository`) never
   imports `channels.telegram`. Only a composition root constructs a concrete
   adapter, and it injects it.
4. **M3** (Phase 2): the processing core never imports `gateway.openrouter`.
5. **M1** (Phase 2): the processing core never imports `research.exa`.
6. **SP-M11** (Phase 3): the processing core never imports the calendar
   vendor, `calendar.composio` since ADR 0023.
7. **ML-AC-10** (Phase 3): the processing core never imports `memory.mem0`.
8. **P4-AC-7** (Phase 4): `nudge`, `replan` and `verifier` are independent of
   one another.
9. **P4-AC-7** (Phase 4): no Phase 4 owner, nor `owner_support`, imports
   `session.service`. They may read `session.state`.
10. **P5-AC-3** (Phase 5): the processing core never imports
    `speech.elevenlabs`.
11. **P5-AC-3** (Phase 5): the processing core never imports
    `research.octen`.

The shared layers in contract 2 gain `speech`, `settings_record`,
`schedule_rules` and `schedule_names`.

`wiser.session` and the four Phase 4 modules are in the processing-core
source list of every vendor contract. Contracts 3 to 7, 10 and 11 are the
same rule applied to seven vendors: a WhatsApp channel or a different model
provider would be an added implementation rather than a change to any
caller. The Octen fallback is the one exception by design: ADR 0024 put it
inside the researcher's search step, where the budget count and telemetry
already were, so the researcher changed. All eleven run in pre-commit, in
CI, and as static test cases.

## Setup and Run Instructions

### Prerequisites

Four accounts, all free at this volume:

1. A Telegram bot from BotFather. Send it `/start` once from your own
   account, because a bot cannot message you until you open the conversation.
2. Your numeric Telegram user ID. Message @userinfobot to find it.
3. A Resend account for alert email (optional; alerts are logged without it).
4. A PostHog project in the **US** region (optional; emission is disabled
   without a key).

From Phase 5, four more, each optional (P5-AC-5): an ElevenLabs key (voice
answers; without it voice replies "please type"), a Supabase project with
email sign-in, sign-up off and your user created (the dashboard; without it
the dashboard API answers 503), a Composio account with a Google Calendar
auth config (without it check-ins use the fixed slot), and an Octen key (the
search fallback). The dashboard needs a host with a domain and TLS.

No SIM, no subscription, and no host. Polling mode needs none of them.

### Local development

Run everything from the repository root. The backend is a uv project inside
`backend/`, and `.env` lives at the root so Compose and the backend share one
file. Settings looks for it at the repository root first and in the current
directory second, so both invocation styles work.

```bash
cp .env.example .env                              # token and user ID
# ADR 0010 makes the course directory a startup check, and the shipped value
# is the Compose volume mount. Point it somewhere writable for a local run.
echo "WISER_COURSE_FILES_DIR=./courses" >> .env
uv sync --project backend
uv run --directory backend alembic upgrade head
uv run --directory backend wiser run
```

`./courses` is gitignored. Leaving the shipped value in place on a laptop is
not a silent degradation: the process refuses to start and says which setting
is wrong, which is the behaviour ADR 0010 asked for.

### Docker Compose

```bash
cp .env.example .env
docker compose up -d            # caddy, db, app
docker compose logs -f app
```

Three services, per ADR 0002. Postgres has no published port: it is reachable
only from the Compose network, which is M17. Caddy is only needed for webhook
mode and the Phase 5 dashboard, so `docker compose up -d db app` is enough in
polling mode.

Since Phase 5 the `caddy` service is built (`infra/caddy/Dockerfile`): a
Node stage builds the dashboard's static export with `WISER_SUPABASE_URL`
and `WISER_SUPABASE_ANON_KEY` as build arguments, and Caddy serves it and
proxies `/api/*`, `/health` and the webhook path to the app. Rebuild it after
changing either value: `docker compose build caddy`. For a local run over
plain HTTP, set `WISER_DOMAIN=http://localhost` (the Compose default).

The image creates `/var/lib/wiser/courses` owned by the non-root user it runs
as, because Docker initialises a new named volume from the image's contents
and ownership. A volume created before that change stays root-owned and the
app refuses to start; `docker volume rm wiser_course_files` fixes it once.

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
| `wiser spend --days 30` | Model spend by day and by course, with an unpriced-call count |
| `wiser research --concept X --topic T` | One research pass, printing every decision, reason and relative score |
| `wiser plan-course --concept X` | A whole course end to end with no Telegram, driving the real worker |
| `wiser next-slots` | The next seven check-in picks with their source. `--record-fixture PATH` writes tomorrow's raw Composio free and busy response, ids redacted, for the DA-AC-19 contract test. Manual tests 16 and 44 |
| `wiser grade-eval` | The labelled grading set through the real grader; exits non-zero below 17 of 20. `--spoken` runs the ten spoken items against 8 of 10. Manual tests 17 and 40 |
| `wiser run-session` | Brings the next check-in forward and drives one session at the terminal |
| `wiser nudge-log` | Every nudge for the live course (or `--course N`), sent or dropped, with its policy. Nudge-policy S2 |
| `wiser replan-preview` | A re-plan for the live course from the real gateway, validated, nothing stored or sent. Weekly-replan S2 |
| `wiser verify-source --item N` | Grades one reading against the real gateway, nothing stored or sent. Material-verifier S2 |
| `wiser verify-eval` | The MV-AC-13 gate: the source set through the real grader; exits 1 below 8 of 10. Manual test 35 |
| `wiser approval-eval` | The WR-AC-10 gate: the reply set through the approval classifier; exits 1 on any false approval. Manual test 35 |
| `wiser verify-intent-eval` | MV-AC-14, advisory: verify-request recognition accuracy |
| `wiser transcribe FILE` | Phase 5. One local recording through ElevenLabs: transcript, confidence, duration |
| `wiser voice-eval DIR` | Phase 5, VA-AC-17 gate: twenty labelled recordings against the confidence threshold. Manual test 40 |
| `wiser octen-search QUERY` | Phase 5, search S1: one query against Octen alone, each hit fetched and judged. Manual test 45 |
| `wiser dev-seed-progress --sessions 7 --band wrong` | Dev only. Marks the next sessions completed on past days and back-dates approval, so a weekly message falls due at once. Refused in production. Manual test 31 |

`wiser delete-webhook --drop-pending` exists but discards queued updates.
Never use it during a drain.

### Backup and restore

S3 requires a daily backup and a restore that has actually been executed.

**A complete backup is two artifacts, from 2026-11-20.** ADR 0010 put the
markdown course files on a named volume and made them authoritative for the
narrative half of course state, so a `pg_dump` restore alone no longer
recovers everything needed to operate. The restated claim: **Postgres holds
all structured state and is the point of record; a complete restore is the
database dump plus the file archive, taken from the same run.**

```bash
./backend/scripts/backup.sh                           # host crontab, daily
./backend/scripts/restore.sh backups/wiser-<stamp>.sql.gz wiser_restore_check
```

`backup.sh` writes `wiser-<stamp>.sql.gz` and `wiser-<stamp>-courses.tar.gz`
with the same stamp, and removes both if either is empty, because a half
backup that looks complete is worse than a failed one. `restore.sh` finds the
archive by swapping the suffix, refuses to write over the live database, and
refuses to extract over an existing directory. An opt-in Compose service does
the same job inside Docker: `docker compose --profile backup up -d`.

The drill was executed on 2026-11-18 against a live stack, before the file
archive existed: three events, three outbox rows and one run backed up and
restored with matching counts, and the restored database had zero claimable
rows, so a restored instance resends nothing.

**That drill is now incomplete and re-executing it against both artifacts is
an open obligation**, recorded in docs/features/course-planner_doc.md. A
database restored from today against files from yesterday is a subtly broken
course rather than an obviously broken one, which is why the pair shares a
stamp.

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
delivery guarantee test that reports success is worse than no test. Check the
count rather than the exit status.

The suite also strips every other `WISER_` variable from the environment
before collection, and says which ones it ignored. `Settings(_env_file=None)`
turns off the dotenv file and nothing else, so without that guard a shell
configured for local operation silently changes what a test asserts.

## Architectural Overview

### The loop

docs/wiser-architecture.mermaid is backbone-scoped and was last updated for
the Phase 1 channel change. The Phase 2 packages do not appear on it. The
diagrams below are the current picture.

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

Phase 2 added one arrow to that diagram, and ADR 0007 calls it the single
genuinely new pattern in the phase:

```
                                            worker claims a batch
                                                   |
                                         one planner step, bounded
                                                   |
                                   one transaction |
                                                   v
             outbox + domain writes + timers + events done + run
                                                   |
                            a continuation event ──+──> back into events
```

A run writes its own next step into the inbox, and the worker's existing one
second poll picks it up about four seconds later. A timer would have cost 0 to
64 seconds, about 34 on average, because a timer row becomes an inbox event
only on the next 60 second scheduler tick. The `internal` event source exists
so that the inbox no longer being purely a record of things that happened
outside the system stays visible in the data rather than inferred.

### The eight guarantees, and where each lives

| Guarantee | Mechanism | Where |
| :---- | :---- | :---- |
| An update delivered twice is processed once | Partial unique index on `events.update_id` | `repository.insert_telegram_event` |
| A burst produces one run, not several | Debounce on the newest pending event | `debounce.ready_to_claim` |
| Only one run at a time | `pg_try_advisory_lock` on a dedicated connection | `db.Database.advisory_lock` |
| A crashed run loses nothing and duplicates nothing | Claim commits alone with a lease; the outcome commits atomically | `worker.service.Worker` |
| Nothing Wiser starts sends at 02:00 | Quiet hours gate at queue time and again at send time. Since ADR 0014, a reply queued within 15 minutes of the learner's own message is exempt, flagged on the outbox row, and the only send permitted inside the window | `quiet_hours`, `worker.service`, `sender.service` |
| No run holds the lock for longer than 120 seconds | One bounded step per run, a step deadline the gateway honours, and `asyncio.timeout` around the step body | `planner.service.Planner` |
| A course cannot spend past its ceiling | Checked before dispatch, against a ledger that commits separately | `gateway.service.ModelGateway` |
| A step that runs twice produces one result | Every domain write keyed on the session rather than the run | `repository.apply_domain_write` |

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

### Where vendor failures stop

ADR 0007 decision 6, and it matters more than it looks. Before Phase 2 the
handler was pure, so it failed only for programming reasons. With network I/O
inside a run, a failure that escaped the handler would release the batch, the
one second poll would reclaim it immediately, and five attempts would be gone
in about five seconds: a thirty second provider outage would dead letter the
user's message.

So the planner catches every vendor failure, records it on its own record and
retries on its own schedule, leaving the event to complete normally. And the
worker's event retry path gained the backoff it never had, reusing the outbox
schedule rather than inventing a second one.

### The two stores, and the order they are written in

ADR 0010. Postgres holds the structured spine and markdown holds the
narrative, and the split is normative: a fact the system queries or branches
on lives in Postgres, and a fact a human or a model reads as narrative lives
in the file. Nothing is duplicated except the course identifier and the
syllabus version, which are the join.

The file is written **before** the Postgres commit, inside the step. A failed
file write fails the step before it commits, so the two can never disagree in
the direction that matters; a crash in between leaves a file with no committed
row, which is inert and is overwritten on retry. Postgres is the point of
record, always.

### Schema

Four backbone tables from ADR 0001, one operational table, seven from
Phase 2, six from Phase 3, two from Phase 4 and three from Phase 5.

| Table | Holds |
| :---- | :---- |
| `events` | The inbox. Inbound updates, fired timers and continuations, with status, lease, backoff and raw payload |
| `timers` | Scheduled work. Kinds are open ended so later phases add their own |
| `outbox` | Outbound messages with an idempotency key and a state machine |
| `runs` | The audit log PRD 7.2 requires. Its model, token and cost columns were null throughout Phase 1 by design and carry real values from Phase 2 |
| `system_state` | Operational cursors. See the deviation note in the feature doc |
| `planner_sessions` | The step machine's record. Authoritative for a plan in progress. One open session at a time, by partial unique index |
| `courses` | The structured spine of an approved course. One live course at a time, by partial unique index |
| `topics`, `subtopics` | The ordered course outline Phase 3 reads |
| `syllabus_versions` | Every version offered, superseded rather than edited |
| `read_list_items` | Verified reading with its extract, decision, reason and judge. Phase 3 writes quizzes from this text |
| `model_calls` | The append-only spend ledger. The one table written outside the run transaction |
| `learning_sessions` | Phase 3. One row per study day's session, with its step, planned date, first delivery, missed flag and outcome. One open session per course, by partial unique index |
| `quiz_questions`, `quiz_answers` | Each question with its format, answer key, rubric and source read list item; each answer with its band, score, study day and week, grading attempts and any dispute |
| `review_state` | Leitner box, due date, last band and last format per topic |
| `learner_facts` | Misconceptions, explanations that worked and preferences. The record; mem0 holds a searchable copy, with sync and delete state as columns |
| `calendar_connections` | Since ADR 0023, the single Composio connection: connected and pending account ids, the Composio user id, and whether a reconnect was requested. No token |
| `nudges` | Phase 4. One row per nudge level per stall, sent or dropped, with its policy ID. The log Phase 6 experiments read |
| `replan_proposals` | Phase 4. Each proposed re-plan with its trigger and status. One pending per course, by partial unique index |
| `settings` | Phase 5, ADR 0022. The single settings row: timezone (and a pending one with its date), quiet hours, check-in window, fixed slot, version. The environment only seeds it |
| `settings_changes` | Phase 5. The audit trail of every settings change and timezone fold, old and new values |
| `telegram_link` | Phase 5. The single dashboard link: a salted code hash, expiry, attempts, lockout, and once linked the Supabase subject |

Two Phase 1 columns were added in migration 0002: `events.available_at`, which
gives the retry path its backoff, and the widened `events.source` check
constraint that admits `internal`.

Migration 0003 (course-planner v2, ADR 0016) adds `courses.active_days`, a
smallint from 1 to 7 defaulting to 7. The default is the backfill: every
earlier course was planned as if the learner studied daily, so its dates do
not move. `courses.estimated_days` now means study days, and calendar length
is derived from the two.

Migration 0004 (Phase 3) adds those six tables, and to `courses` the chat to
message, a pause reason and timestamp, the run budget scope and ceiling, the
pending end request, the end time and the days paused for spend. `outbox`
gains `quiet_hours_exempt` (ADR 0014).

Migration 0005 (Phase 4) adds `nudges` and `replan_proposals`, widens the
`courses.paused_reason` check to admit `missed`, and adds to `courses` the
one pending request, the weekly clock, the review cap and the first
approval's planned count and end date (backfilled from current values, and
never changed after). `learning_sessions` gains `last_progress_at`, and
`read_list_items` gains the verdict columns and `not_recommended`.

Migration 0006 (Phase 5) adds `settings` (seeded from the environment),
`settings_changes` and `telegram_link`; the transcript columns on `events`
(`transcript`, `transcript_confidence`, `transcript_vendor`,
`voice_duration_secs`); `read_list_items.provider`, backfilled to `exa`; and
moves `calendar_connections` to Composio: the token column is dropped and an
existing row is kept with no account, so the learner is asked once to
reconnect from the dashboard. Its downgrade restores the Phase 4 schema and
deletes any calendar connection.

### Deliberate crash points

Five manual procedures need the process to die at an exact moment that cannot
be hand-timed:

| Point | Window |
| :---- | :---- |
| `crash_after_send` | Between `sendMessage` landing and the result being recorded |
| `crash_before_commit` | Between the claim commit and the outcome commit |
| `crash_mid_step` | Between a model call returning and the step committing, which is the window the separately committed spend row creates |
| `crash_after_markdown` | Between the course file being written and the commit, which is the window ADR 0010's write ordering creates |
| `crash_after_memory_sync` | Between mem0 confirming an add and the fact's synced mark committing (Phase 3) |

The last two prove something the first two cannot. `crash_before_commit`
cannot reach the spend ledger, because the ledger commits on its own, and it
cannot reach the file, because the file is written later in the step.

`WISER_FAULT_INJECTION` provides all five. They call `os._exit`, which skips every cleanup path,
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

Since Phase 5 the window comes from the settings row (ADR 0022), and
`WISER_QUIET_HOURS_START` and `_END` only seed it; this override stays an
environment-only debug switch applied on top of the row.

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

- **Telemetry** emits the event taxonomy (106 events as of Phase 5) to
  PostHog Cloud US. The
  tracking plan names the implementation call site for every event, so drift
  between the two is visible.
  Emission is queued and never awaited, so a PostHog outage cannot delay a
  message. Postgres stays the system of record and every metric is
  reconstructable in SQL (ADR 0004).
- **Alerts** go by email through Resend. This is the only component with no
  Telegram dependency, which is the entire point of ADR 0003 as amended.
  Alert failures are logged and surfaced on the health endpoint; they never
  crash a caller or block a run.

### A correction to what this document said about the handler

Until 2026-11-20 this section claimed that the worker's handler is a pure
function of the claimed batch, and that replacing it with a LangGraph agent
would change nothing about the transaction boundaries around it. The first
half is no longer true and the second half was always a half-truth.

`Handler.handle` is now async and performs network I/O: model calls and page
retrievals happen inside a run. **The transaction boundaries did not move.**
The outbox write, the timer write, the domain writes, the event completion and
the run record still commit as one transaction, exactly as Phase 1's M8
required. What changed is what sits between them, and the three mechanisms
that keep it safe are worth naming because the old claim implied none of them
were needed:

1. The handler still describes durable changes rather than performing them.
   `RunOutcome.writes` is applied by the worker inside its own transaction, so
   no write can escape the boundary.
2. Vendor failures never leave the handler, so a provider outage cannot
   consume the event's attempt budget.
3. One bounded step per run, with a deadline, so the advisory lock is never
   held across an unbounded wait.

A handler built with no planner behaves exactly as Phase 1's did, and a
characterisation suite written against the synchronous version asserts that
the five Phase 1 behaviours are byte-identical after the conversion.

### Phase 3: the learning loop

Built 2026-11-21 against ADRs 0011 to 0015. A router in the handler gives
every event one owner: a continuation by its `owner` field, a timer by its
kind, and text to the planner while a planner session is open, else to the
session engine while a course is live, else to the planner (which may start a
course) and then Phase 1. Approval hands off by enqueueing a session-owned
continuation in the same commit as the course. Phase 4 extends this router
with three owners and the live-course gates described below.

The session engine follows the planner's step machine: a Postgres record per
session, one bounded step per run, every durable change a domain write. Each
model call (lesson, questions, grading, free-form answers) is its own step
with a deadline, spending on the course's run budget. The worker now applies
domain writes before a run's own timers, so a run that cancels a course's
timers and sets a replacement keeps it. The feature docs carry the detail:
docs/features/session-engine_doc.md, quiz-engine_doc.md, memory-layer_doc.md
and slot-picker_doc.md.

### Phase 4: accountability

Built 2026-11-24 against ADRs 0017 to 0020 and ADR 0006 Part 5. Three owners
join the router, each with a timer kind and continuations of its own:
`nudge`, `replan` and `verifier`. The router now names every timer kind it
accepts; any other is a routing error rather than Phase 1's. Text during a
live course passes fixed gates in order: a verifier pending request, an
end-course confirmation, the command table (`/verify` and `/approve` go to
their owners), state-first session routing, the re-plan approval gate, the
verify intent gate, and only then the session engine. The gates are
deterministic; the two classifiers they lead to run in their owners' steps
and hand back what they do not claim. Before each event the router gives
every owner the session engine's in-memory course and session, so an event
later in a batch sees what an earlier one changed.

Every Phase 4 model and search call runs on the course's run budget, checks
the ceiling first, and degrades rather than pausing the course. The feature
docs carry the detail: docs/features/nudge-policy_doc.md,
weekly-replan_doc.md and material-verifier_doc.md.

**Completed in a second pass on 2026-11-24:** the `/status` additions and
the S2 commands, the eval gates and their drafted labelled sets (each gate
command exits 3 on a set nobody has confirmed, unless `--draft` is passed),
automated tests for the criteria the first pass left untested, and the two
known limits: plain-language verify while a re-plan proposal is pending,
and a same-batch missed pause, which the session engine now observes. The
verifier's research retries (ADR 0020 decision 1) followed the same day: a
search failure while finding alternatives sets a `verifier` timer on the
research retry schedule instead of giving up at once.
**Still open:** a person must confirm the three labelled sets before the
gates mean anything, and nothing in Phase 4 has run against the real
vendors. The Could items were not built.

### Phase 5: surfaces

Built 2026-11-25 against ADRs 0021 to 0024 and ADR 0006 Part 6. Feature docs:
docs/features/voice-answers_doc.md, dashboard_doc.md and
search-fallback_doc.md; the slot-picker doc covers the Composio move.

- **A voice stage before the router.** For each Telegram voice message the
  handler runs `VoiceStage.prepare`: duration cap, the typed-reply guard,
  the spend scope and its ceiling, the run's voice budget, then download,
  ElevenLabs transcription, a ledger row on the `transcribe` slot, and a
  confidence gate. It replies, or routes a copy whose text is the transcript
  and whose payload is marked `spoken`.
- **The settings record.** One Postgres row holds timezone, quiet hours, the
  check-in window and the fixed slot. `LiveSettings` writes its values into
  the shared `Settings` object in place at startup and after every applied
  change (through `RunOutcome.after_commit`), so the forty-odd readers kept
  their signatures. It depends on the single process of ADR 0002.
- **A `settings` owner and timer kind on the router.** Dashboard requests
  arrive as internal `settings` events and are applied under the run lock:
  settings changes (with held messages recomputed and the next check-in
  re-picked by a write that only replaces a still-pending timer), the
  Telegram link code, and the calendar connection. A pending timezone folds
  on a `settings` timer at the next local midnight.
- **The dashboard API** under `/api/dashboard` in the existing FastAPI app,
  with Supabase tokens verified by PyJWT against the JWKS; reads never take
  the run lock. The front end is a static export served by Caddy on the same
  origin.
- **Composio** replaces the Google OAuth code and the token cipher; the
  calendar port takes a connection reference.
- **The Octen fallback** lives in the researcher's search step: Exa first,
  Octen on an error or no hits, every provider call counted and logged,
  Octen hits judged by the model within a shared cap of 30.
- Every Phase 5 vendor is optional at startup (P5-AC-5).
- **The Should and Could items, built later the same day** (migration 0007,
  parameters 60 to 62): one health reader (`api/health.py`) behind `/health`
  and the dashboard's health strip; a settings preview that runs the
  worker's own re-pick over a read-only overlay; a read-only course log; a
  `search_calls` ledger counting provider calls for the health view; an
  in-memory short circuit that skips Exa for 10 minutes after 3 errors in a
  row; the slot picker able to move a check-in to a less busy day (off by
  default, because moves cost pace); and a learner's choice of busy
  calendars, stored as ids on the connection row.
- **Then, from an audit of the four plans:** a dev-only
  `WISER_DASHBOARD_FAKES` switch (refused in production) that gives the API a
  fixed-token verifier and a fake calendar for local development (dashboard
  M17); a startup line from each entrypoint saying whether the settings
  holder is shared by one process (`settings_record.record_single_process`);
  an injectable time source for the voice run budget; and secret scan rules
  that catch prefixed key names and unquoted `.env` lines. The test
  telemetry keeps unscrubbed properties (`MemoryTelemetry.raw`), so a
  content-free assertion can fail.

### What Phase 3 inherited

- A step machine that already spreads slow work across runs, which is what a
  grading or quiz flow will need.
- A read list whose text is stored, so a quiz can be written from the content
  that was verified rather than from a model's memory of it.
- A gateway with per-task model configuration and a ledger, so a new task is a
  new slot and an environment variable.
- LangGraph in the dependency tree and in use, with the durability question
  already settled: the Postgres record is authoritative and no framework state
  outlives a step.
- A markdown course file on a backed-up volume, which is where the Phase 3
  memory layer puts the narrative it accumulates.
