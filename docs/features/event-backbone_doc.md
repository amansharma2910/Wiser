# Feature: Event Backbone

Phase 1 of Wiser. Implemented 2026-11-18 against
docs/plans/implementation_plan_event-backbone_4.md (v4, approved).

## What It Does

It is the substrate everything later sits on. A Telegram message or a fired
timer becomes a durable event, a worker claims a batch and processes it
exactly once, and any reply goes out through an outbox that will not send at
02:00 and will not send twice.

There is no learning content. The visible behaviour is an echo, a voice
message acknowledgement (only when no voice stage is built; since Phase 5 the
runtime always builds one, see docs/features/voice-answers_doc.md), and a `/timer <seconds>` command that schedules a
follow-up. That is enough to exercise every path the later phases depend on.

## Status Against the Plan

| Group | Count | Implemented |
| :---- | :---- | :---- |
| Must (M1 to M19) | 19 | 19 |
| Should (S1 to S5) | 5 | 5 |
| Could (C1) | 1 | 1 |
| Acceptance criteria (AC-1 to AC-24) | 24 | 23 verified. AC-20 by an executed restore drill. **AC-1 is not complete**: its automated half passes and `wiser verify-live` is ready to close the rest, but it needs a bot token that does not exist yet |
| Automated test cases (1 to 25) | 25 | 25, realised as 173 tests |

## Post-Ship Additions

Unplanned work applied after the phase shipped, recorded here because no
implementation plan covers it.

| Date | Change | Files |
| :---- | :---- | :---- |
| 2026-11-20 | `WISER_QUIET_HOURS_ENABLED`, a testing and debugging override that suppresses the quiet hours window | `config.py`, `runtime.py`, `run.py`, `api/app.py`, `.env.example` |

## Implementation Detail

### The transaction boundaries, which are the design

Three commits, in this order, and the order is the point:

1. **Ingest** commits on its own. In webhook mode the HTTP 200 follows the
   commit; in polling mode the stored offset moves inside the same
   transaction as the insert. Neither acknowledges an update it has not
   stored.
2. **The claim** commits on its own, with a lease. A crash here leaves the
   batch claimed rather than rolling the claim away, which is what makes
   recovery after lease expiry observable at all.
3. **The outcome** commits atomically: outbox rows, domain writes, follow-up
   timers, event completion and the run record together. Since Phase 3 the
   domain writes are applied before the timers, so a run that cancels a
   course's timers and sets a replacement keeps the replacement. A run that dies partway leaves no
   half-applied state, and the retry gets a fresh run ID, fresh idempotency
   keys, and produces exactly one outbound message in total.

### The single-run constraint

`pg_try_advisory_lock` on a fixed key, held on a dedicated pooled connection
for the duration of the run. Advisory locks are session scoped, so when the
process dies the connection dies and Postgres drops the lock. That is the
crash semantics M16 needs, and ADR 0001 rejected a lease table for this
purpose because it would need a timeout tuned against an unknown worst case.

The lock, not the lease, is what prevents concurrent runs. That is why ADR
0006 can call the five minute lease non-critical: a lease expiring under a
live run cannot cause double processing, because no second run can acquire
the lock.

### Quiet hours, computed twice

**One exception since Phase 3 (ADR 0014).** A reply queued within 15 minutes
of the learner's own message (`OutboundMessage.in_reply_to_at`) is sent
inside the window and flagged `quiet_hours_exempt` on its outbox row. The
sender claims only flagged rows while the window is open, and the post-send
assertion accepts them. Anything Wiser starts on its own, a check-in above
all, is still held.

The window is evaluated in the configured local timezone, so it follows the
wall clock across a DST change rather than drifting.

The gate runs at queue time, where a held message is assigned a paced slot
(`window_end + n * 20s`), and again at send time, because a retry backoff
computed outside the window can land inside it. Computing the pacing at queue
time rather than at send time means the spacing survives a restart.

`WISER_QUIET_HOURS_ENABLED=false` suppresses the window for testing and
debugging. It collapses `end` onto `start` inside `Settings.quiet_hours`,
which is what `QuietHours` already reads as disabled, so both gates and the
health endpoint inherit the answer and no call site branches on the flag. The
default is true, an app started with it false logs a CRITICAL line at startup
and reports `"quiet_hours": "disabled"` in the `wiser started` line, and
`/health` carries `quiet_hours.enabled`. Because pacing is computed at queue
time, the flag affects messages queued after it is set, not rows already
parked. See the operational notes in docs/Wiser/DOCUMENTATION.md.

### The ambiguous send

The one guarantee that is a policy rather than a mechanism. See the
Architectural Overview in docs/Wiser/DOCUMENTATION.md and ADR 0005.

## Key Files and Entry Points

| Concern | File |
| :---- | :---- |
| Ingest, shared by both transports | `backend/src/wiser/ingest.py` |
| Long polling | `backend/src/wiser/transport/polling.py` |
| Webhook receiver and health view | `backend/src/wiser/api/app.py` |
| Webhook drain (S5) | `backend/src/wiser/transport/drain.py` |
| Transport switching | `backend/src/wiser/transport/switch.py` |
| Batch claiming and the atomic commit | `backend/src/wiser/worker/service.py` |
| The placeholder handler, replaced in Phase 2 | `backend/src/wiser/worker/handler.py` |
| Timer tick and webhook health | `backend/src/wiser/scheduler/service.py` |
| Outbox draining, retries, the policy | `backend/src/wiser/sender/service.py` |
| Scheduler watchdog | `backend/src/wiser/api/watchdog.py` |
| Every SQL statement | `backend/src/wiser/repository.py` |
| Schema | `backend/migrations/versions/0001_event_backbone.py` |
| Assisted live verification | `backend/src/wiser/verify.py` |
| Deliberate crash points | `backend/src/wiser/faults.py` |

Entrypoints: `python -m wiser.api`, `python -m wiser.scheduler`,
`python -m wiser.worker`, `python -m wiser.sender`, and `python -m wiser.run`
for all four in one process.

## Interfaces and Contracts

### ChannelAdapter (`backend/src/wiser/channels/base.py`)

The M13 boundary. Adding WhatsApp means writing one more implementation.

```python
async def send(message: OutboundMessage) -> SendResult
def normalise(raw: dict) -> NormalisedUpdate | None
async def fetch_updates(*, offset: int | None, timeout: int) -> list[NormalisedUpdate]
async def set_webhook(url: str, *, secret_token: str | None = None) -> None
async def delete_webhook(*, drop_pending_updates: bool = False) -> None
async def transport_health() -> TransportHealth
async def download_voice(file_id: str) -> bytes  # Phase 5, ADR 0021; raises VoiceUnavailable
async def close() -> None
```

`transport_health` is Telegram's `getWebhookInfo` expressed in neutral terms,
so the scheduler's health poll stays inside the boundary.

### Telemetry (`backend/src/wiser/telemetry/base.py`)

`emit` is synchronous and never awaits a network call. That is how ADR 0004's
"a PostHog outage must have exactly zero effect on message delivery" is
enforced rather than merely intended.

### AlertSender (`backend/src/wiser/alerts/base.py`)

`send` returns an `AlertResult` rather than raising. A failure to alert is
logged, surfaced on the health endpoint, and never propagated.

### Handler (`backend/src/wiser/worker/handler.py`)

```python
def handle(events: list[EventRecord], *, clock: Clock) -> RunOutcome
```

A pure function of the claimed batch. Phase 2 replaces the body with a
LangGraph agent and changes nothing about the transaction boundaries.

## Traceability Matrix

### Requirements

| ID | Requirement | Implementation | Verified by |
| :---- | :---- | :---- | :---- |
| M1 | Two transports, one ingest path | `ingest.py`, `transport/polling.py`, `api/app.py`, `transport/switch.py` | cases 14, 20 |
| M2 | Allowlist by Telegram user ID | `config.is_allowlisted`, `ingest.classify` | cases 5, 8 |
| M3 | Dedup by `update_id` | partial unique index; `repository.insert_telegram_event` | case 6 |
| M4 | Single event inbox | `events` table, migration 0001 | cases 6 to 14 |
| M5 | Debounced batch claiming | `debounce.py`, `worker._ready_to_claim`, `repository.claim_batch` | cases 2, 9 |
| M6 | Timer store, open ended kinds | `timers` table, `repository.insert_timer` | cases 17, 18 |
| M7 | Scheduler claims and fires in one transaction | `scheduler.fire_due_timers`, `repository.claim_due_timers` | cases 17, 18 |
| M8 | Atomic outcome commit | `worker._commit` | case 11 |
| M9 | One run at a time | `db.advisory_lock`, `worker.run_once` | case 10, manual test 6 |
| M10 | Outbox with an idempotency key | `outbox` table, `ids.idempotency_key` | cases 3, 6 |
| M11 | Idempotent sending, with the stated exception | `sender/service.py` | cases 13, 16 |
| M12 | Quiet hours hold and release | `quiet_hours.py`, `worker._commit`, `sender._defer_due_messages` | cases 1, 15 |
| M13 | Channel adapter boundary | `channels/`, import contract | cases 20 to 23, 24 |
| M14 | Webhook health monitoring and email alert | `scheduler.check_transport_health`, `alerts/` | cases 19, 22; AC-18 tests |
| M15 | Every run logged | `runs` table, `repository.start_run`/`finish_run` | AC-1 tests |
| M16 | Lease recovery after a crash | `repository.claim_batch`, `worker` | cases 11, 12 |
| M17 | Compose, Postgres not internet reachable | `docker-compose.yml`, `backend/Dockerfile`, `infra/Caddyfile` | live stack check, 2026-11-18 |
| M18 | Fake channel adapter | `channels/fake.py` | every integration test |
| M19 | Transport equivalence | no transport column; one normaliser | case 14 (AC-24) |
| S1 | Voice `file_id` persisted | `events.voice_file_id` (and `voice_duration_secs` since Phase 5), `handler.VOICE_NOTE` when no voice stage is built | cases 14, 20 |
| S2 | Structured logs with a correlation ID | `logging.py`, `correlation_id` columns | manual test 1 |
| S3 | Daily backup, restore executed once | `backend/scripts/backup.sh`, `backend/scripts/restore.sh`, Compose profile | drill executed 2026-11-18 |
| S4 | Health endpoint | `api/app.py` `/health` | AC-22 tests |
| S5 | Documented and rehearsed drain | `transport/drain.py`, `wiser drain-webhook` | case 14 |
| C1 | Dead letter handling | `repository.dead_letter_exhausted_events`, `mark_outbox_dead`, health counts | cases 11, 16 |

### Acceptance criteria

| AC | Covered by |
| :---- | :---- |
| AC-1 | `test_end_to_end.py::test_ac1_*` (3), against the in-memory Bot API, plus `wiser verify-live`, which asserts the same chain against the real Bot API. **Open**: it needs a bot token, and the inbound half needs a person to send one message, because a bot cannot originate a message to itself |
| AC-2 | `test_ingest_cases.py::test_case6_*` (2) |
| AC-3 | `test_end_to_end.py::test_ac3_*` (4) |
| AC-4 | `test_ingest_cases.py::test_case7_a_failed_persist_is_not_acknowledged` |
| AC-5 | `test_ingest_cases.py::test_case8_*` (3) |
| AC-6 | `test_ingest_cases.py::test_case9_*` (3) |
| AC-7 | `test_worker_cases.py::test_case10_*` (3) |
| AC-8 | `test_worker_cases.py::test_case11_*` (3) |
| AC-9 | `test_worker_cases.py::test_case12_*` (2) |
| AC-10 | `test_worker_cases.py::test_case13_*` (3) |
| AC-11 | `test_transport_cases.py::test_case14_*` (6 drain tests) |
| AC-12 | `test_scheduler_cases.py::test_case17_*` (2) |
| AC-13 | `test_scheduler_cases.py::test_case18_*` (2) |
| AC-14 | `test_scheduler_cases.py::test_case19_*` (6) |
| AC-15 | `test_quiet_hours_cases.py::test_case15_no_message_is_ever_sent_inside_the_window` |
| AC-16 | `test_quiet_hours_cases.py::test_case15_a_message_queued_at_night_is_held_not_dropped` |
| AC-17 | `test_quiet_hours_cases.py::test_case15_five_held_messages_release_at_one_per_twenty_seconds` |
| AC-18 | `test_scheduler_cases.py::test_ac18_*` (2) |
| AC-19 | `test_sender_cases.py::test_case16_*` (6) |
| AC-20 | Restore drill executed 2026-11-18. Manual test 8 |
| AC-21 | `test_static_cases.py::test_case25_*` (4) and `test_unit_cases.py::TestSecretsNeverReachTheLog` (6) |
| AC-22 | `test_end_to_end.py::test_ac22_*` (3) |
| AC-23 | `test_static_cases.py::test_case24_*` (3), plus pre-commit and CI |
| AC-24 | `test_transport_cases.py::test_case14_both_transports_store_identical_rows` and the voice variant |

### Automated test cases

| Case | File | Tests |
| :---- | :---- | :---- |
| 1 to 5 | `backend/tests/unit/test_unit_cases.py` | 67 |
| 6 to 9 | `backend/tests/integration/test_ingest_cases.py` | 9 |
| 10 to 13 | `backend/tests/integration/test_worker_cases.py` | 11 |
| 14 | `backend/tests/integration/test_transport_cases.py` | 11 |
| 15 | `backend/tests/integration/test_quiet_hours_cases.py` | 6 |
| 16 | `backend/tests/integration/test_sender_cases.py` | 6 |
| 17 to 19, plus AC-18 | `backend/tests/integration/test_scheduler_cases.py` | 12 |
| 20 to 23 | `backend/tests/contract/test_contract_cases.py` | 27 |
| 24 to 25 | `backend/tests/static/test_static_cases.py` | 11 |
| AC-1, AC-3, AC-22 | `backend/tests/integration/test_end_to_end.py` | 13 |

173 tests total.

## Deviations From the Plan

All four are now resolved. They are retained with their resolutions, because
the reasoning for each is what a later phase will need if it meets the same
question.

### 1. A fifth table beyond ADR 0001's four

**Resolved 2026-11-18 by an amendment to ADR 0001.**

ADR 0001 fixes four backbone tables. The implementation adds `system_state`,
a key and value table holding operational cursors.

It is necessary. The polling offset cannot be derived from
`max(events.update_id)`, because AC-5 requires that an update from a
non-allowlisted sender is never written to `events`, so the cursor would
never move past it and Telegram would redeliver it forever. The scheduler
heartbeat and the alert transition flags have the same problem: they must
survive a restart and have nowhere else to live.

It is not a backbone table. It holds no events, no messages and no history,
and `pg_dump` covers it like everything else, so the S3 restore drill and
AC-20 are unaffected. ADR 0001 now records this as an amendment, with the
three options that were weighed, in the same style as its ADR 0004 and ADR
0005 amendments.

### 2. Test case text superseded by the acceptance criteria

**Resolved 2026-11-18 by qa-mode.** Both descriptions have been rewritten in
plan v4's QA section, in place, with a dated note saying what they used to
say. The acceptance criteria did not move.

Two of the 25 test case descriptions in QA section 12.3 predate ADR 0005 and
contradict the acceptance criteria they are meant to verify. The criteria
are authoritative and were implemented.

- **Case 5** says "including number format variations (with and without
  country code, spaces, plus prefix)". That is the WhatsApp phone number.
  AC-5 is about a numeric Telegram user ID. The implemented test covers the
  variations that still exist: whitespace, a stray plus prefix left over from
  the phone number era, and separator handling in the configured value.
- **Case 13** says "with the fake adapter configured to have already
  delivered, assert reconciliation produces no second send". Reconciliation
  was removed by ADR 0005, which established that a bot cannot read back its
  own sent messages. AC-10 says the opposite and says it deliberately: the
  message is re-sent, a duplicate is accepted, and the criterion explicitly
  does not assert exactly-once. The implemented test asserts AC-10.

The implemented behaviour did not change; only the descriptions did.

### 3. The AC-19 retry reading

**Resolved 2026-11-18 by qa-mode.** AC-19 now states the attempt count
explicitly, so the criterion no longer needs a reading.

AC-19 says "retried exactly 5 times following the 10s, 30s, 90s, 270s, 300s
schedule". ADR 0006 parameter 4 says "5 attempts, then dead letter", and
parameter 5 describes the schedule as spanning "roughly twelve minutes".

Those are only consistent one way. 10 + 30 + 90 + 270 + 300 is 700 seconds,
which is roughly twelve minutes and requires every delay to be used. That
means one initial attempt plus five retries: six sends, five waits. Reading
it as five total sends would use only four delays and span 400 seconds.

Implemented as six sends with the configuration named
`WISER_OUTBOX_MAX_RETRIES` so the semantics are unambiguous in the file a
person edits. `test_case16_a_failing_message_follows_the_schedule_then_dies`
asserts the schedule, the 700 second total, and the six send calls.

### 4. The event taxonomy counts eighteen, not seventeen

**Resolved 2026-11-18 by metrics-mode and an ADR 0004 correction.**

The tracking plan's table in section 5 has always listed eighteen events, and
all eighteen are implemented as the `Event` enum in
`backend/src/wiser/telemetry/base.py`. The miscount was in the prose that
described that table: ADR 0004's context section and two roadmap entries said
seventeen.

The tracking plan now states the count explicitly, names the implementation
call site for every event so drift between the two is visible, and records
what gates its flip from `draft` to `instrumented`. ADR 0004's context
sentence carries a dated correction. Nothing downstream depended on the
number.

### 5. One reply per message, not one per batch

**Resolved 2026-11-18 by qa-mode.**

The handler replies once per inbound message. Manual test 10 step 9 requires
exactly five replies for five drained messages, which a per-batch reply
cannot produce. Manual test 6 said "one reply covering the batch", though its
stated failure condition was a duplicate reply, which per-message replies do
not produce.

Manual test 6 now expects three replies for three messages and says so
explicitly, with a note that batching applies to runs rather than to replies.
That is what M5 and AC-6 actually require, and test 1 step 4 already checks
the single-run half.

## Closing AC-1 and the Manual Suite

A bot cannot send itself a message. The Bot API has no such method, so the
inbound half of AC-1 needs one human action and no amount of tooling removes
it. Everything around that action is now automated.

```bash
docker compose exec app wiser verify-live
```

It validates the token with `getMe`, asks for one message, then asserts
without further input: the event lands, a run completes, a reply is delivered
over the real Bot API, ten replays of that exact update change nothing, and a
live timer fires inside the target. It prints what it did not cover rather
than leaving the gap implicit.

What it cannot cover, and why:

| Not covered | Needs |
| :---- | :---- |
| Manual test 3, a non-allowlisted sender | A second Telegram account |
| Manual test 10, the webhook drain | A public HTTPS endpoint |
| Manual test 5, the 24 hour soak | 24 hours. Use `wiser seed-timers --count 50 --hours 24` then `wiser timer-report`. A 27 minute real-clock run on 2026-11-18 fired all 50 with a maximum lateness of 59.9 seconds, so the loop holds under real timing; the 24 hour version is what catches drift |

## Pointers for Developers

- **Start at** `backend/src/wiser/worker/service.py`. The transaction boundaries
  there explain more about this system than any other file.
- **Changing an operational parameter**: `backend/src/wiser/config.py` only. The
  tests assert the configured value, not a literal, so tuning a number does
  not mean rewriting tests.
- **Adding a channel**: implement the protocol in
  `backend/src/wiser/channels/base.py` and register it in `backend/src/wiser/factories.py`.
  Nothing else should need to change. If something does, the M13 boundary has
  a hole.
- **Adding a telemetry event**: add it to the `Event` enum in
  `backend/src/wiser/telemetry/base.py` and to the taxonomy in
  docs/metrics/event-backbone_tracking_plan.md in the same change. ADR 0004
  constraint 1 requires that every metric also be reconstructable in SQL, so
  check that it is before adding it.
- **The fake adapter is a mirror**, and mirrors drift. `backend/tests/contract/` is
  what keeps it honest, including a test that both normalisers agree.
- **Do not add work to the webhook path.** It validates, deduplicates,
  persists and returns. Anything else converts a retryable failure into a
  lost event.
- **`WISER_FAULT_INJECTION` kills the process on purpose.** It is off by
  default and shouts at startup when it is not. If a deployment behaves as if
  it is crashing for no reason, check that first.

## Real-Clock Timer Measurement, 2026-11-18

QA section 12.3 pairs the compressed clock in CI with a standing production
assertion, because a compressed clock proves the arithmetic while only a real
one proves the event loop.

A 27 minute run against the Compose stack, 50 timers seeded across the
window with `wiser seed-timers --count 50 --hours 0.45`:

| Measure | Result | Target |
| :---- | :---- | :---- |
| Timers fired | 50 of 50 | all |
| Still pending | 0 | 0 |
| Maximum lateness | 59.9s | under 300s |
| Minimum lateness | 1.1s | at or above 0, so never early |
| Distinct timers fired | 50 | 50, so none fired twice |
| Timer events in the inbox | 50 | one per timer |

Maximum lateness sits just under the 60 second tick, which is what the design
predicts: a timer becomes due at some point inside a tick interval and fires
on the next tick. It does not close success criterion 4, which asks for 24
hours. It does show that the single-process topology, which trades process
isolation for code discipline, is holding that discipline.

## Fault Injection Drill, 2026-11-18

The crash points were exercised end to end against the Compose stack, using a
one-off container so the restart policy did not re-arm them. A documented
hook that has never fired is the defect manual test 7 already had once.

**`crash_after_send`, the manual test 7 window.**

| Step | Observed |
| :---- | :---- |
| Startup | CRITICAL line: fault injection is armed |
| At the fault point | CRITICAL line, process gone, no cleanup |
| Immediately after | Outbox row left in `sending` with `sending_since` set |
| After a disarmed restart | Row reaches `sent`, and one log line records re-sending a message whose outcome is unknowable |

That is the ADR 0005 policy path running in production code: the send landed,
the process forgot, and the system chose redelivery over silent loss.

**`crash_before_commit`, the manual test 6 window.** Run with a 30 second
lease so the reclaim was observable without waiting five minutes.

| Step | Observed |
| :---- | :---- |
| At the fault point | Batch claimed, then the process gone |
| Immediately after | Event `claimed`, **0** outbox rows, run still `running`, and **0 advisory locks** |
| After a disarmed restart | Event `done`, **exactly 1** outbox row, runs read `failed, completed` |

Two things worth drawing out. The advisory lock count of zero is the QA 12.5
property proven a second way, independently of the SIGKILL drill. And exactly
one outbox row is AC-8 under a crash that landed precisely in the window the
automated test can only simulate in process: not zero, which would be a lost
message, and not two, which would be a duplicate.

## Known Gap, Closed

QA section 12.5 records that in-process fault injection cannot prove
`pg_try_advisory_lock` releases when the process dies, because that release
is an operating system level connection teardown rather than an application
event.

This was executed manually on 2026-11-18 against the Compose stack: a process
took the lock (`pg_locks` count 1), was killed with SIGKILL with no clean
shutdown, and Postgres released it (`pg_locks` count 0). It must be re-run
after any change to connection handling or pooling, which is the most likely
way to break lock release without noticing.
