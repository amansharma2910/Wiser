---
type: implementation_plan
feature: event-backbone
version: 4
status: approved
unplanned: false
linear_issue: null
created: 2026-11-18
updated: 2026-11-18
---

# Implementation Plan: Event Backbone

**Version 4.** Supersedes version 3. Change from v3: the channel moves from WhatsApp through Unipile to the Telegram Bot API (ADR 0005). This rewrites M1, M2, M3, M11, M13, M14 and M17, adds M19, replaces S5, and moves the alert path to email.

Version history:

- v1: initial plan, 2026-11-17.
- v2: added a periodic reconciliation poll as a Should, as defence in depth against Unipile's bounded five webhook retries.
- v3: promoted the fake channel adapter from Could to Must as M18, because all 25 automated test cases depend on it.
- v4: channel changed to Telegram. The v2 reconciliation poll was removed, its rationale eliminated by Telegram's 24 hour server-side update retention. M11 weakened from a guarantee to a policy, because the Bot API cannot read back sent messages.

Phase 1 of Wiser, per PRD section 9.3. This plan covers the durable message and timer infrastructure only. No model calls, no learning content.

## 1. Problem Statement

Wiser is an always-on agent: it sleeps most of the time and wakes for short runs when a Telegram message arrives or a timer fires. Everything the product does later (planning a course, sending a session, grading an answer, nudging a quiet learner) depends on a substrate that can accept an event, survive a restart, process it exactly once, and send a reply without duplicating it.

Without that substrate, failures are silent and expensive. A webhook delivered twice sends the lesson twice. A worker killed mid-run loses the user's quiz answer. A timer that misses its window turns a check-in into a no-show that the nudge policy then punishes. A message sent at 02:00 because nothing gated it gets the agent muted.

This phase builds that substrate and proves it under failure, before any content exists to put on top of it.

## 2. Business Objective and End Goal

**Objective:** a durable event loop on which every later phase can be built without revisiting delivery guarantees.

**End goal for this phase:** a message sent from the user's Telegram account to the bot reaches the worker, produces a reply, and arrives back in Telegram. Duplicate updates, worker restarts, transport switching, and quiet hours all behave correctly under deliberate testing. Because polling mode needs no public endpoint, this goal is reachable on a laptop before any host is provisioned.

This is infrastructure, so it carries no direct user-facing value. It is sequenced first because the user selected the PRD's infra-first phasing, and because exactly-once event handling is far harder to retrofit than to build in.

## 3. Users and UX

One user, Aman Sharma, on one allowlisted Telegram user ID, talking to a bot created through BotFather. During this phase the only user-visible behavior is an echo: the agent acknowledges a received message. The real UX work begins in Phase 2.

The second user-facing surface in this phase is operational, not product: a health view showing inbox depth, outbox depth, pending timers, and last run time, so the state of the system is legible without reading the database.

## 4. Functional Requirements

### Must

| ID | Requirement |
| :---- | :---- |
| M1 | Updates are ingested through one transport interface with two implementations: long polling via `getUpdates` for development and `setWebhook` for production. The transport layer is a thin shim producing a normalised internal update; deduplication, persistence, batching and processing are a single shared code path. In webhook mode the endpoint persists the update and returns HTTP 200 before any processing. In polling mode the offset is advanced only after the update is committed, so the Telegram cursor is the acknowledgement. |
| M2 | Only updates from the allowlisted Telegram user ID are accepted. All others are logged with the reason and dropped before reaching the inbox. The ID is numeric and stable, which makes this a stricter check than phone number matching was. |
| M3 | Inbound events are deduplicated by Telegram `update_id`, which is unique per bot and monotonically increasing. An update delivered any number of times, by either transport, results in exactly one inbox event. |
| M4 | A single Postgres event inbox holds all events, both inbound Telegram updates and fired timers, with status, claim lease, attempt count, and raw payload. |
| M5 | Events arriving within a configurable window are claimed and processed together as one batch, so a burst of messages produces one run, not several. |
| M6 | A timer store holds scheduled work with due time, kind, payload, and status. Timer kinds are open-ended so later phases add check-ins, reviews, nudges, and re-plans without schema change. |
| M7 | A scheduler ticks every minute, claims timers that are due, writes a timer event into the inbox, and marks the timer fired in the same transaction. |
| M8 | An agent worker claims a batch, runs a placeholder handler, writes outbound messages to the outbox, sets follow-up timers, and marks the events done. The outbox write, timer write, and event completion commit atomically. |
| M9 | At most one worker run executes at a time across the system, enforced by a Postgres advisory lock, which releases on crash (see ADR 0001). |
| M10 | Outbound messages are queued in an outbox with an idempotency key, target, body, status, and attempt count. Nothing sends directly. |
| M11 | An outbox sender polls for queued messages and sends them through the channel adapter. Sending is idempotent for every failure mode except a process crash inside the send window itself. The Bot API provides no method for a bot to read back its own sent messages, so that window cannot be resolved by reconciliation. Policy, per ADR 0005: prefer redelivery over silent loss. A row stuck in `sending` past the recovery threshold is re-sent, accepting a rare duplicate rather than a lost session, because a missed session is escalated against the user by the nudge policy. The window is narrowed to one network round trip by committing `sending` immediately before the call and recording the returned `message_id` immediately after. |
| M12 | Messages whose send time falls inside quiet hours are held, not dropped, and released when the window ends. Default quiet hours are 22:00 to 08:00 local. |
| M13 | Channel access sits behind an adapter interface with a Telegram implementation. No Telegram-specific type crosses the adapter boundary, so WhatsApp through Unipile or the Meta Cloud API can be added later without touching the worker. |
| M14 | Webhook health is monitored via `getWebhookInfo`. A rising `pending_update_count` or a recent `last_error_date` raises an alert by email, which is the only alert path with no Telegram dependency (ADR 0003 as amended). There is no QR session to drop and bot tokens do not expire, so this replaces session health monitoring entirely. |
| M15 | Every worker run is logged with the events processed, duration, outcome, and messages produced. This is the foundation of the audit trail in PRD section 7.2. |
| M16 | A worker killed mid-run leaves its claimed events reclaimable after a lease timeout, with no event lost and none processed twice. |
| M17 | The system runs under Docker Compose with Postgres not reachable from the internet. A provisioned VPS behind a reverse proxy terminating TLS is required for webhook mode and for the Phase 5 dashboard, but not for polling mode, so M1 can be completed and demonstrated locally before any host exists. |
| M19 | The same update delivered by either transport produces identical rows in events. The transports differ only in how bytes arrive, never in what is stored. |
| M18 | A fake channel adapter implements the same interface as the Telegram adapter and records sent messages in memory for assertion, so the full loop runs without touching the Bot API. It supports simulating delivery success, failure, and the ambiguous case where a send succeeded but the response was lost. Promoted from C2 in v3 because every automated test in section 12 depends on it. |

### Should

| ID | Requirement |
| :---- | :---- |
| S1 | Voice messages are persisted with their `file_id` even though transcription does not exist until Phase 5, so no inbound content is lost in the interim. Telegram voice messages are natively supported, so ElevenLabs transcription in Phase 5 is unaffected by the channel change. |
| S2 | Structured logging with a correlation ID carried across webhook, inbox event, worker run, and outbox message. |
| S3 | Daily automated backup of Postgres, with a documented restore procedure that has been executed once. |
| S4 | A health endpoint reporting inbox depth, outbox depth, due timer count, last successful run, webhook `pending_update_count`, and `last_error_date`. |
| S5 | A documented and rehearsed webhook drain procedure: `getWebhookInfo` to confirm a backlog, `deleteWebhook` without `drop_pending_updates`, drain through `getUpdates`, then `setWebhook` to resume. This is the recovery path a webhook-only system does not have, and it is the operational justification for implementing both transports. |

### Could

| ID | Requirement |
| :---- | :---- |
| C1 | Dead letter handling: an event or outbound message that fails a bounded number of attempts moves to a dead state and appears on the health endpoint rather than retrying forever. |

### Won't (this phase)

Model calls and the OpenRouter gateway, course planning and syllabus approval, sessions and quizzes, grading, spaced repetition, Google Calendar, the slot picker, the Next.js dashboard, authentication, markdown memory files, mem0, voice transcription, the nudge policy module, and Exa or Octen search. Each belongs to a later phase and is registered on the roadmap.

## 5. Non-Functional Requirements

- **Timer accuracy:** timers fire within 5 minutes of due time, per PRD section 8.2. A one-minute tick leaves ample headroom.
- **Webhook latency:** the endpoint acknowledges within the provider timeout, which means persist-then-return, never process-then-return.
- **Quiet hours:** zero messages sent inside the quiet window, verifiable from the outbox log.
- **Durability:** no acknowledged inbound event is lost across a process restart or VPS reboot.
- **Secrets:** API keys live in environment configuration only. They never appear in the database, logs, or any file under version control.
- **Cost:** no model spend in this phase. Infrastructure cost is one VPS.
- **Footprint:** single VPS, Docker Compose, no orchestration platform.

## 6. Inputs and Outputs

| Direction | Item | Source or destination |
| :---- | :---- | :---- |
| In | Telegram text message update | Bot API, via polling or webhook |
| In | Telegram voice message update (file_id stored, not transcribed) | Bot API, via polling or webhook |
| In | Timer fire | Scheduler |
| Out | Telegram reply | Bot API, via outbox and channel adapter |
| Out | Follow-up timer | Timer store |
| Out | Run audit record | Postgres |
| Out | Health, webhook backlog, and last webhook error | Health endpoint |
| Out | Operational alert | Email, the only path with no Telegram dependency |

## 7. Success Criteria

Each item is a test that must pass before this phase is considered complete.

1. A message sent from the user's Telegram account to the bot produces a reply, end to end, over the real Bot API, in both polling and webhook mode.
2. Replaying the same update ten times produces exactly one inbox event and exactly one outbound message, by either transport.
3. The worker is killed mid-run and restarted. The batch completes exactly once: no event lost, no message duplicated.
4. Fifty timers scheduled across a 24-hour period all fire within 5 minutes of their due time, measured by comparing due time and fire time in the logs.
5. Messages queued during quiet hours are sent after the window closes. The outbox log shows zero sends inside the window.
6. A message from a non-allowlisted Telegram user ID is logged and dropped. Zero such messages reach the worker.
7. The host is rebooted. Overdue timers fire once each on catch-up, and no inbound update is lost, because Telegram retains undelivered updates for 24 hours.
8. Postgres is restored from a backup into a clean environment and the system resumes correctly.
9. A webhook left failing accumulates a backlog, and the drain procedure in S5 recovers every pending update with none lost and none duplicated.

## 8. Failure Handling and Fallbacks

| Failure | Handling |
| :---- | :---- |
| Webhook endpoint unreachable | Return a non-2XX status so Telegram retries. Updates are retained server-side for up to 24 hours and accumulate as `pending_update_count`, so a sustained outage queues rather than loses. Recovery is the S5 drain procedure. Deduplication by `update_id` makes redelivery safe. |
| Postgres unavailable | In webhook mode the endpoint returns non-2XX rather than acknowledging an update it cannot persist. In polling mode the offset is not advanced, so Telegram redelivers. Worker and scheduler back off and retry. |
| Outbound send fails | Retry 5 times on the 10s, 30s, 90s, 270s, 300s schedule with full jitter, then move to dead letter, surface on the health endpoint, and alert by email. |
| Ambiguous send (request sent, response lost) | **Unresolvable through the API.** A bot cannot read back its own sent messages, so there is no way to learn whether the send landed. Policy per ADR 0005: re-send, preferring a rare duplicate over a lost session that the nudge policy would then escalate against the user. |
| Webhook delivery failing | Detected via `getWebhookInfo`: a rising `pending_update_count` or a recent `last_error_date`. Alert raised by email, the only path with no Telegram dependency. Updates queue server-side for 24 hours; the S5 drain recovers them. |
| Bot token revoked or invalid | The Bot API returns 401. Alert by email. Nothing can be sent or received until a new token is issued, but no state is lost: queued messages stay queued and updates queue server-side for 24 hours. |
| Worker crashes mid-run | The 5 minute claim lease expires and the batch is reclaimed. The lease length is not safety-critical, because the advisory lock rather than the lease is what prevents concurrent runs. Because the outbox write, timer write, and event completion commit together, a partial run leaves no half-applied state. |
| Scheduler misses ticks (reboot, pause) | On the next tick the scheduler claims every overdue timer, each firing once. A long outage produces a catch-up burst rather than lost work. |
| Quiet hours release burst | Messages held overnight release at the window boundary, paced at one per 20 seconds so the user does not wake to a wall of notifications. |
| Host lost entirely | Daily backup plus a documented rebuild path. Recovery time is hours, which is acceptable for a single-user personal tool. Any updates sent during the outage survive for 24 hours and are drained on recovery. |

## 9. Non-Goals

Carried forward from PRD section 1: multiple users, more than one course at a time, payments, long-running subjects, a native mobile app, and any component from TheAgentic library.

Added in discovery: PDF or book ingestion, rich media or video lessons, streak and gamification mechanics, escalation to a human tutor, model cost optimization in v1, hosting or archiving source content (link out only), and repeating a course after completion.

Specific to this phase: no horizontal scaling, no multi-worker concurrency, and no message queue broker. One worker and one run at a time is a deliberate constraint, not a limitation to engineer around, because it is what keeps the markdown memory files in later phases free of write conflicts.

## 10. Open Questions

All four are now closed. Retained with their resolutions so the reasoning is not lost.

1. **Inbound delivery durability. Closed 2026-11-18, superseding the v2 answer.** The Unipile question is moot. Telegram retains undelivered updates server-side for up to 24 hours regardless of transport, and a failing webhook accumulates them as `pending_update_count` rather than dropping them. The v2 reconciliation poll was removed and replaced by the S5 drain procedure.
2. **Alert channel. Closed by ADR 0003 as amended on 2026-11-18.** Email through a transactional provider. Telegram was the original answer, but ADR 0005 made it the primary channel, so it no longer provides the independence the alert path exists for.
3. **Timezone source for quiet hours. Closed by ADR 0002.** An environment variable, superseded by the settings record when the dashboard ships in Phase 5.
4. **PRD synchronisation. Closed 2026-11-17.** PRD section 11 was restructured into 11.1 Resolved and 11.2 Still Open, and the document was bumped to version 1.3.

## 11. Chosen Approach

Settled in architecture-mode on 2026-11-17 and recorded in three ADRs.

| Decision | Choice | ADR |
| :---- | :---- | :---- |
| Event backbone | Postgres-only and hand-rolled. Four tables (events, timers, outbox, runs), claiming by `SELECT ... FOR UPDATE SKIP LOCKED` with a lease, single-run constraint by `pg_try_advisory_lock`, 60 second asyncio scheduler tick. No queue library, no execution engine. Amended on 2026-11-18 with a fifth, non-backbone table, `system_state`, for operational cursors that cannot be derived or held in memory. | 0001, amended |
| Stack and parameters | Python 3.13 with uv, GitHub Actions plus pre-commit, Resend for alert email, PostHog US. All seven operational thresholds given concrete default values. | 0006 |
| Deployment topology | Three Compose services: Caddy, Postgres, and one application container running the API, scheduler, worker, and sender as concurrent asyncio tasks. | 0002 |
| Channel | Telegram Bot API. Both transports implemented behind one interface: polling for development, webhook for production, with the drain procedure as the webhook recovery path. | 0005 |
| Out-of-band alerting | Email through a transactional provider. The only path with no Telegram dependency, now that Telegram is the primary channel. | 0003, amended |
| Analytics | PostHog Cloud on the free tier, emitting the taxonomy in docs/metrics/event-backbone_tracking_plan.md. Postgres stays the system of record; emission is fire and forget behind a telemetry adapter. | 0004 |

**Stack:** Python with FastAPI and uvicorn, asyncpg for the database, Alembic for migrations, Pydantic for payload validation, httpx for outbound HTTP. Caddy terminates TLS. Postgres is not published to the host network.

**Module boundary, binding.** The API, scheduler, worker, and sender are four independent modules with four independent entrypoints. One container runs them together, but no module imports another's internals or calls it in process. They communicate only through Postgres. This keeps a later split into separate containers a Compose change rather than a rewrite, and it is the constraint that makes the single-process topology safe.

**Telemetry.** Instrumentation is a Phase 1 obligation, not a follow-up. The `runs` table carries `model`, `tokens_in`, `tokens_out` and `cost_usd` columns from the first migration, null in this phase, because adding them in Phase 2 would mean migrating live history into permanently null rows. Emission never blocks a run.

**Operational parameters.** All seven thresholds are fixed in ADR 0006 and read from configuration rather than hard-coded: debounce 3s, claim lease 5m, ambiguous-send recovery 60s, 5 outbox attempts on a 10s/30s/90s/270s/300s jittered schedule, watchdog 3m, quiet hours release one per 20s. The watchdog threshold is deliberately coupled to the 5 minute timer accuracy target so the alert precedes the breach; if one moves, both move.

**Timer accuracy protections.** All I/O is strictly async, any synchronous or CPU-bound work runs in a thread pool executor, and a watchdog records the last completed scheduler tick and alerts when it falls behind. These exist because the single-process topology trades process isolation for code discipline.

**Outbound delivery, stated honestly.** The Bot API has no idempotency key and, more consequentially, no method for a bot to read back its own sent messages. ADR 0001 resolved an ambiguous send by reading the chat history; that is impossible here.

What this means in practice:

- Every failure mode except one is handled by the outbox state machine and `update_id` deduplication, which deliver exactly-once behaviour.
- The exception is a process crash between dispatching `sendMessage` and recording the returned `message_id`. That outcome is permanently unknowable.
- Policy: re-send. A duplicated lesson is mildly annoying; a lost lesson is a missed session that the nudge policy escalates against the user and that counts against course completion. The harm is asymmetric.
- The window spans one network round trip, so the case is rare rather than routine.

This is the single axis on which the Unipile design was stronger, and it is recorded rather than glossed.

**Inbound delivery.** Telegram retains undelivered updates for 24 hours regardless of transport. In polling mode the offset is the acknowledgement and is advanced only after commit. In webhook mode a failure queues server-side and is recovered by the S5 drain. No reconciliation poll is required.

## 12. QA

Defined in qa-mode on 2026-11-18. Test strategy confirmed with the user: a fake channel adapter plus recorded contract tests, in-process fault injection for crash cases, a compressed clock in CI plus a standing production assertion for timer accuracy, and a static import check for the ADR 0002 module boundary.

**Fault injection, added 2026-11-18.** Two manual procedures need the process to die at an exact moment that cannot be hand-timed. `WISER_FAULT_INJECTION` provides two crash points: `crash_after_send`, between `sendMessage` returning and the result being recorded, and `crash_before_commit`, between the claim commit and the outcome commit. Both call `os._exit`, which skips every cleanup path, so they are a fair stand-in for SIGKILL rather than a graceful shutdown in disguise. The process logs a CRITICAL line at startup when armed, and the default is off.

**Dependency note.** Every automated test below runs against the fake channel adapter, which is M18. It must support simulating a lost send response, because AC-10 cannot be tested otherwise: that case is specifically about a send whose outcome is unknown to us.

### 12.1 Acceptance Criteria

Each is individually testable and has a single observable pass condition.

| ID | Criterion | Pass condition |
| :---- | :---- | :---- |
| AC-1 | A message from the allowlisted user produces a reply | One inbound event recorded, one run logged, one outbound message delivered, end to end over the real Bot API |
| AC-2 | Duplicate update delivery is absorbed | The same `update_id` delivered 10 times yields exactly 1 row in events and exactly 1 row in outbox |
| AC-3 | Both transports acknowledge only after commit | Webhook mode returns 2XX only after the update is committed. Polling mode advances the offset only after commit. Neither acknowledges an update it has not stored |
| AC-4 | A failed persist is not acknowledged | With Postgres unavailable the endpoint returns a non-200 status. No event is reported as accepted that was not stored |
| AC-5 | The allowlist holds | A message from any other Telegram user ID is logged with a reason and produces 0 rows in events and 0 worker runs |
| AC-6 | Events are claimed in batches | 3 messages arriving inside the 3 second debounce window produce exactly 1 run, not 3. A 4th arriving after it produces a 2nd run |
| AC-7 | Only one run executes at a time | With two worker instances started concurrently, exactly 1 acquires the advisory lock and exactly 1 run row is created |
| AC-8 | A crashed run is recovered exactly once | After a fault injected between claim and completion, the batch is reprocessed and completes with 1 outbound message total, not 0 and not 2 |
| AC-9 | Leases expire and release work | Events claimed by a dead run are not claimable at 4m59s and are claimable at 5m01s, against the 5 minute lease |
| AC-10 | An ambiguous send follows the stated policy | A row left in `sending` for more than 60 seconds is re-sent rather than abandoned. The assertion is that the message is delivered, accepting a possible duplicate. **This criterion deliberately does not assert exactly-once**, because the Bot API cannot support that guarantee |
| AC-11 | A webhook backlog drains without loss | With the webhook failing, updates accumulate as `pending_update_count`. The S5 drain recovers every one, deduplicated by `update_id`, each processed exactly once |
| AC-12 | Timers fire on time | Across 50 timers spanning a simulated 24 hours, max(fire_time - due_time) is under 5 minutes |
| AC-13 | Timers survive a restart | After a restart with overdue timers pending, each fires exactly once on catch-up |
| AC-14 | A stalled scheduler is detected | After 3 minutes without a completed tick, the health endpoint reports it and one email alert is raised. The threshold sits inside the 5 minute accuracy target, so the alert precedes the breach |
| AC-15 | Quiet hours are absolute | Across a full simulated day, 0 outbound messages have a send timestamp inside the quiet window |
| AC-16 | Quiet hours hold rather than drop | A message queued at 02:00 is still queued at 07:59 and is delivered after the window opens |
| AC-17 | The overnight release is paced | 5 messages held overnight are delivered at roughly one per 20 seconds, spanning about 80 seconds, not as a single burst |
| AC-18 | A failing webhook is alerted | A rising `pending_update_count` or recent `last_error_date` raises an email alert and leaves all outbound messages queued, none failed |
| AC-19 | Dead letters are surfaced | An outbound message is attempted once and then retried exactly 5 times, waiting 10s, 30s, 90s, 270s and 300s between attempts, so six sends across roughly twelve minutes. It then moves to dead, appears on the health endpoint, and raises one email alert. Clarified 2026-11-18: the original wording left the attempt count ambiguous. ADR 0006 parameter 5 describes the schedule as spanning roughly twelve minutes, and 10 + 30 + 90 + 270 + 300 is 700 seconds only if every delay is used, which fixes the reading. |
| AC-20 | State restores cleanly | A pg_dump restored into an empty environment resumes processing with no duplicate sends and no lost events. **Restated 2026-11-20:** ADR 0010 adds markdown course files on their own volume, so from Phase 2 a complete restore is the database dump **and** the file archive, taken from the same run, with the restored files agreeing with the restored rows. The original wording would pass while the course narrative was silently lost. Manual test 8 was rewritten accordingly, and this criterion must be re-verified before Phase 2 ships |
| AC-21 | Secrets stay out of the repository and the logs | A scan of tracked files, log output, and database rows finds no API key, bot token, or password |
| AC-22 | The health endpoint tells the truth | Reported inbox depth, outbox depth, due timer count, and last run time match direct database queries |
| AC-23 | The module boundary holds | A static import check passes: no module among api, scheduler, worker, sender imports another |
| AC-24 | The transports are equivalent | The same update delivered by polling and by webhook produces byte-identical rows in events. This is the mitigation for running two transports |

### 12.2 Evaluation Criteria

- AC-1 through AC-11 are release blocking. They are the delivery guarantees ADR 0001 identifies as the only thing standing between this design and a subtle concurrency bug.
- AC-12 through AC-19 are release blocking. They protect commitments the user experiences directly: timeliness, quiet hours, and knowing when the system is broken.
- AC-20 through AC-23 are release blocking but may be verified manually for the first release.
- A test that passes because the fake adapter behaves differently from the real Bot API is a failed test. The contract tests exist to bound this, and a contract test failure blocks release even when every unit test passes.
- Flakiness is treated as failure. A concurrency test that passes 9 times in 10 has found a bug, not a flake.

### 12.3 Automated Test Cases

**Unit, fast, no I/O**

1. Quiet hours boundary arithmetic across midnight, including a window that spans the date change
2. Debounce window calculation with events arriving at the boundary
3. Idempotency key derivation is deterministic for the same logical message and distinct across runs
4. Nudge-free outbox state machine transitions, including every illegal transition being rejected
5. Allowlist matching on the numeric Telegram user ID, including the configuration format variations a person can produce when typing the value into an environment file: surrounding whitespace, a stray plus prefix left over from the phone number era, comma and semicolon separators, and empty entries. A non-numeric entry must fail loudly rather than silently producing an empty allowlist. Rewritten 2026-11-18: the original text described WhatsApp phone number formats, which ADR 0005 removed.

**Integration, fake adapter plus Postgres**

6. AC-2: replay the same webhook 10 times concurrently, assert single event and single outbox row
7. AC-4: drop the database connection, assert non-200 and no partial write
8. AC-5: post from a non-allowlisted number, assert 0 events and a log entry with a reason
9. AC-6: post 3 messages inside the debounce window, assert 1 run
10. AC-7: start two workers, assert exactly one acquires the lock
11. AC-8: inject a fault after claim and before completion, assert exactly-once completion
12. AC-9: inject a fault, advance the clock past the lease, assert reclaim; assert no reclaim before expiry
13. AC-10: inject a fault inside the sending window with the fake adapter configured to have already delivered, so the send landed but the outcome is unknown. Assert the row is left in `sending`, that nothing happens before the recovery threshold, that after it the row is re-sent, and that the fake adapter has now delivered twice. Assert exactly one `ambiguous_send_resent` emission. **This case deliberately asserts a duplicate**, per ADR 0005. Rewritten 2026-11-18: the original text asserted reconciliation produces no second send, which ADR 0005 made impossible when it established that a bot cannot read back its own sent messages.
14. AC-11 and AC-24: fail the webhook, accumulate a backlog, run the drain, assert every update recovered exactly once and identical to polling-mode rows
15. AC-16 and AC-17: queue messages during quiet hours, advance the clock, assert held then paced release
16. AC-19: force repeated send failures, assert dead letter plus exactly one alert

**Scheduler, compressed clock**

17. AC-12: 50 timers across a simulated 24 hours, assert maximum lateness under 5 minutes
18. AC-13: restart with overdue timers, assert each fires exactly once
19. AC-14: block the tick past threshold, assert health reports it and an alert fires

**Contract tests, recorded Bot API responses**

20. Inbound update shape, text and voice variants, parses into the expected event under both transports
21. `sendMessage` response shape yields a usable `message_id`
22. `getWebhookInfo` response parses, including `pending_update_count` and `last_error_date`
23. A changed or unexpected field fails loudly rather than being silently ignored

**Static analysis**

24. AC-23: import check across api, scheduler, worker, sender
25. AC-21: secret scan over tracked files

### 12.4 Edge Cases to Handle

| Edge case | Required behaviour |
| :---- | :---- |
| Webhook arrives while the worker holds the lock | Event is persisted and picked up by the next run. The webhook never waits on the worker. |
| Two timers due in the same tick | Both become events in the same batch and are handled in one run. |
| Timer due during quiet hours | The timer fires and the run executes. Only the outbound message is held. Internal state must not wait for the window. |
| Message arrives during quiet hours | Processed normally. The reply is held. The user is not left without a response once the window opens. |
| Clock change or DST transition inside the quiet window | Quiet hours are evaluated in the configured local timezone, so the window follows the wall clock rather than drifting. |
| Voice message received before Phase 5 | Persisted with its `file_id` per S1, acknowledged to the user as not yet supported, never silently dropped. Note that `file_id` references expire, so Phase 5 must handle a stale reference. |
| Telegram returns a `message_id` already recorded | Treated as a duplicate and ignored, not an error. |
| Transport switched while updates are pending | `setWebhook` disables `getUpdates` and vice versa, and Telegram returns 409 if both are attempted. The switch must drain cleanly in one direction before enabling the other, never run both. |
| Outbound message whose recipient is not the allowlisted user ID | Rejected before send. The system has exactly one legitimate recipient. |
| Database full or read-only | Webhook returns non-200, worker backs off, and an alert fires. The failure must be loud. |
| Email provider unreachable | The alert path is best effort. Failure to alert is logged and surfaced on the health endpoint, and must never crash the caller or block the run. |
| Extremely long inbound message | Stored in full. Any truncation happens at send time, not at ingest, so the audit record is complete. |

### 12.5 Known Gap

In-process fault injection cannot prove that `pg_try_advisory_lock` releases when the process dies, because that release is an operating system level connection teardown rather than an application event. The automated suite therefore proves the lock's behaviour but not its release on death, which is the exact property ADR 0001 relies on for M16.

This single case is covered by manual test 6 in docs/user_testing_documentation.md, which kills the container with SIGKILL and asserts that a new worker acquires the lock. It must be run before the first release and after any change to connection handling or pooling.

## Appendix: Decisions Resolved in Discovery

Recorded here so nothing is lost before the later phases are planned just in time. The phase column shows where each decision takes effect.

| PRD open decision | Resolution | Phase affected |
| :---- | :---- | :---- |
| 1. Source of the agent's messaging identity | **Superseded on 2026-11-18 by ADR 0005.** The original answer was a second physical SIM for WhatsApp. Telegram needs none: the bot is created through BotFather from an existing account and has no number of its own. The dependency is removed, not reduced. | 1 |
| 2. Dashboard login | No SMS provider. Dashboard login uses Supabase email OTP. After onboarding the user links their Telegram account once, verified by an OTP delivered through the bot, which proves control of the account at zero cost. Updated 2026-11-18 for the channel change; the mechanism is unchanged, only the channel. | 5 |
| 3. Default quiet hours | 22:00 to 08:00 local, applied until the user changes them on the dashboard. | 1 (enforcement), 5 (editing) |
| 4. Calendar unconnected or no free slot | Fall back to a fixed daily check-in slot from settings, outside quiet hours. The calendar is an optimization, never a hard dependency, so the course cannot silently stall. | 3 |
| 5. Success metric targets | Lowered from the PRD proposals for the first course: at least 70 percent of planned sessions completed by the approved end date, and a positive week-one to final-week trend in the rolling quiz average. Revisit once one course has run. | Metrics |
| 6. Source grading scale | A three-band verdict (worth reading, mixed, skip) with written justification, rather than numeric scores. Avoids false precision from a grader that cannot reliably distinguish adjacent points on a numeric scale. | 4 |
| 7. Handling of a skip-band source | Kept on the read list and marked not recommended, its quiz questions dropped, with confirmed alternatives added alongside. Preserves the audit trail and leaves the user free to disagree with the grader. A mixed verdict keeps the source fully active with the caveat noted in the report. | 4 |
| 8. Automatic grading before first suggestion | No. The light fetch-and-relevance check at ingest stays as specified in PRD 5.2, and the full verification report runs only on request. Avoids paying to grade sources the user never opens. | 2 (ingest check), 4 (full report) |
