---
type: implementation_plan
feature: event-backbone
version: 3
status: superseded
unplanned: false
linear_issue: null
created: 2026-11-18
updated: 2026-11-18
---

# Implementation Plan: Event Backbone

**Superseded by version 4 on 2026-11-18.** See docs/plans/implementation_plan_event-backbone_4.md.

**Version 3.** Supersedes version 2. Change from v2: the fake channel adapter is promoted from C2 (Could) to M18 (Must). The QA strategy agreed on 2026-11-18 runs every one of the 25 automated test cases against it, so it is a prerequisite for the test suite rather than a convenience. Leaving it as a Could would have meant the acceptance criteria depended on work nothing required.

Version history:

- v1: initial plan, 2026-11-17.
- v2: added S5, a periodic reconciliation poll, as a Should. Version 1 closed its Open Question 1 by establishing that Unipile does retry, concluding no poll was needed. The poll was added anyway as defence in depth, because those retries are bounded at five and an outage longer than that window loses events silently.
- v3: promoted the fake channel adapter from Could to Must as M18.

Phase 1 of Wiser, per PRD section 9.3. This plan covers the durable message and timer infrastructure only. No model calls, no learning content.

## 1. Problem Statement

Wiser is an always-on agent: it sleeps most of the time and wakes for short runs when a WhatsApp message arrives or a timer fires. Everything the product does later (planning a course, sending a session, grading an answer, nudging a quiet learner) depends on a substrate that can accept an event, survive a restart, process it exactly once, and send a reply without duplicating it.

Without that substrate, failures are silent and expensive. A webhook delivered twice sends the lesson twice. A worker killed mid-run loses the user's quiz answer. A timer that misses its window turns a check-in into a no-show that the nudge policy then punishes. A message sent at 02:00 because nothing gated it gets the agent muted.

This phase builds that substrate and proves it under failure, before any content exists to put on top of it.

## 2. Business Objective and End Goal

**Objective:** a durable event loop on which every later phase can be built without revisiting delivery guarantees.

**End goal for this phase:** a message sent from the user's personal WhatsApp to the agent's number reaches a worker running on the VPS, produces a reply, and arrives back on WhatsApp. Duplicate webhooks, worker restarts, and quiet hours all behave correctly under deliberate testing.

This is infrastructure, so it carries no direct user-facing value. It is sequenced first because the user selected the PRD's infra-first phasing, and because exactly-once event handling is far harder to retrofit than to build in.

## 3. Users and UX

One user, Aman Sharma, on one allowlisted WhatsApp number. During this phase the only user-visible behavior is an echo: the agent acknowledges a received message. The real UX work begins in Phase 2.

The second user-facing surface in this phase is operational, not product: a health view showing inbox depth, outbox depth, pending timers, and last run time, so the state of the system is legible without reading the database.

## 4. Functional Requirements

### Must

| ID | Requirement |
| :---- | :---- |
| M1 | A public HTTPS webhook endpoint accepts Unipile inbound message events. It persists the event durably and returns a success response before any processing begins. |
| M2 | Only messages from the allowlisted WhatsApp number are accepted. All others are logged with the reason and dropped before reaching the inbox. |
| M3 | Inbound events are deduplicated by provider message ID. A webhook replayed any number of times results in exactly one inbox event. |
| M4 | A single Postgres event inbox holds all events, both inbound WhatsApp messages and fired timers, with status, claim lease, attempt count, and raw payload. |
| M5 | Events arriving within a configurable window are claimed and processed together as one batch, so a burst of messages produces one run, not several. |
| M6 | A timer store holds scheduled work with due time, kind, payload, and status. Timer kinds are open-ended so later phases add check-ins, reviews, nudges, and re-plans without schema change. |
| M7 | A scheduler ticks every minute, claims timers that are due, writes a timer event into the inbox, and marks the timer fired in the same transaction. |
| M8 | An agent worker claims a batch, runs a placeholder handler, writes outbound messages to the outbox, sets follow-up timers, and marks the events done. The outbox write, timer write, and event completion commit atomically. |
| M9 | At most one worker run executes at a time across the system, enforced by a Postgres advisory lock, which releases on crash (see ADR 0001). |
| M10 | Outbound messages are queued in an outbox with an idempotency key, target, body, status, and attempt count. Nothing sends directly. |
| M11 | An outbox sender polls for queued messages and sends them through the channel adapter. Sending is idempotent: a retry after an ambiguous failure never produces a duplicate WhatsApp message. |
| M12 | Messages whose send time falls inside quiet hours are held, not dropped, and released when the window ends. Default quiet hours are 22:00 to 08:00 local. |
| M13 | WhatsApp access sits behind a channel adapter interface with a Unipile implementation. No Unipile-specific type crosses the adapter boundary, so the Meta Cloud API can replace it later. |
| M14 | A dropped Unipile WhatsApp session is detected and raises an alert through a channel that does not depend on WhatsApp. |
| M15 | Every worker run is logged with the events processed, duration, outcome, and messages produced. This is the foundation of the audit trail in PRD section 7.2. |
| M16 | A worker killed mid-run leaves its claimed events reclaimable after a lease timeout, with no event lost and none processed twice. |
| M17 | The system runs on a provisioned VPS under Docker Compose, behind a reverse proxy terminating TLS, with Postgres not reachable from the internet. |
| M18 | A fake channel adapter implements the same interface as the Unipile adapter and records sent messages in memory for assertion, so the full loop runs without a live Unipile session. It supports simulating delivery success, failure, and the ambiguous case where a send succeeded but the response was lost. Promoted from C2 in v3 because every automated test in section 12 depends on it. |

### Should

| ID | Requirement |
| :---- | :---- |
| S1 | Voice note webhooks are persisted with their media reference even though transcription does not exist until Phase 5, so no inbound content is lost in the interim. |
| S2 | Structured logging with a correlation ID carried across webhook, inbox event, worker run, and outbox message. |
| S3 | Daily automated backup of Postgres, with a documented restore procedure that has been executed once. |
| S4 | A health endpoint reporting inbox depth, outbox depth, due timer count, last successful run, and Unipile session status. |
| S5 | A periodic reconciliation poll compares the Unipile message list against the events table and backfills any inbound message that never arrived by webhook. It is idempotent by provider message ID, so a backfilled event is indistinguishable from a webhook-delivered one and cannot double-process. Distinct from the ambiguous-send lookup in M11, which is on-demand rather than periodic, though both share one routine. |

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
| In | WhatsApp text message webhook | Unipile |
| In | WhatsApp voice note webhook (stored, not transcribed) | Unipile |
| In | Timer fire | Scheduler |
| Out | WhatsApp reply | Unipile, via outbox and channel adapter |
| Out | Follow-up timer | Timer store |
| Out | Run audit record | Postgres |
| Out | Health and session status | Health endpoint |
| Out | Session drop alert | Non-WhatsApp channel, see Open Questions |

## 7. Success Criteria

Each item is a test that must pass before this phase is considered complete.

1. A message sent from the user's personal WhatsApp to the agent number produces a reply on the VPS, end to end, over the real Unipile link.
2. Replaying the same webhook payload ten times produces exactly one inbox event and exactly one outbound message.
3. The worker is killed mid-run and restarted. The batch completes exactly once: no event lost, no message duplicated.
4. Fifty timers scheduled across a 24-hour period all fire within 5 minutes of their due time, measured by comparing due time and fire time in the logs.
5. Messages queued during quiet hours are sent after the window closes. The outbox log shows zero sends inside the window.
6. A message from a non-allowlisted number is logged and dropped. Zero such messages reach the worker.
7. The VPS is rebooted. Overdue timers fire once each on catch-up, and no inbound event is lost.
8. Postgres is restored from a backup into a clean environment and the system resumes correctly.

## 8. Failure Handling and Fallbacks

| Failure | Handling |
| :---- | :---- |
| Webhook endpoint unreachable | Return a failure status so Unipile retries. It makes five attempts with incremental delay, and deduplication by provider message ID makes retried delivery safe. An outage outliving the retry budget is caught by the S5 reconciliation poll rather than lost. |
| Postgres unavailable | The webhook returns a failure status rather than acknowledging an event it cannot persist. Worker and scheduler back off and retry. |
| Outbound send fails | Retry with exponential backoff up to a bounded attempt count, then move to dead letter and surface on the health endpoint. |
| Ambiguous send (request sent, response lost) | The idempotency key prevents a duplicate on retry. |
| Unipile session dropped | Detected by the health check. Alert raised on a non-WhatsApp channel, since WhatsApp is the thing that is broken. All outbound messages stay queued and flush on reconnection. |
| Worker crashes mid-run | The claim lease expires and the batch is reclaimed. Because the outbox write, timer write, and event completion commit together, a partial run leaves no half-applied state. |
| Scheduler misses ticks (reboot, pause) | On the next tick the scheduler claims every overdue timer, each firing once. A long outage produces a catch-up burst rather than lost work. |
| Quiet hours release burst | Messages held overnight release at the window boundary. Release is rate-limited so the user does not wake to a wall of messages. |
| VPS lost entirely | Daily backup plus a documented rebuild path. Recovery time is hours, which is acceptable for a single-user personal tool. |

## 9. Non-Goals

Carried forward from PRD section 1: multiple users, more than one course at a time, payments, long-running subjects, a native mobile app, and any component from TheAgentic library.

Added in discovery: PDF or book ingestion, rich media or video lessons, streak and gamification mechanics, escalation to a human tutor, model cost optimization in v1, hosting or archiving source content (link out only), and repeating a course after completion.

Specific to this phase: no horizontal scaling, no multi-worker concurrency, and no message queue broker. One worker and one run at a time is a deliberate constraint, not a limitation to engineer around, because it is what keeps the markdown memory files in later phases free of write conflicts.

## 10. Open Questions

All four are now closed. Retained with their resolutions so the reasoning is not lost.

1. **Unipile webhook retry policy. Closed 2026-11-17.** Unipile retries a failed delivery five times with incremental delay, and treats only HTTP 200 returned within 30 seconds as success. Inbound delivery is at-least-once with a bounded budget. No reconciliation poll was required as added scope, because the routine ADR 0001 mandates for ambiguous sends also covers this gap.
2. **Secondary alert channel. Closed by ADR 0003.** A Telegram bot, outbound only.
3. **Timezone source for quiet hours. Closed by ADR 0002.** An environment variable, superseded by the settings record when the dashboard ships in Phase 5.
4. **PRD synchronisation. Closed 2026-11-17.** PRD section 11 was restructured into 11.1 Resolved and 11.2 Still Open, and the document was bumped to version 1.3.

## 11. Chosen Approach

Settled in architecture-mode on 2026-11-17 and recorded in three ADRs.

| Decision | Choice | ADR |
| :---- | :---- | :---- |
| Event backbone | Postgres-only and hand-rolled. Four tables (events, timers, outbox, runs), claiming by `SELECT ... FOR UPDATE SKIP LOCKED` with a lease, single-run constraint by `pg_try_advisory_lock`, 60 second asyncio scheduler tick. No queue library, no execution engine. | 0001 |
| Deployment topology | Three Compose services: Caddy, Postgres, and one application container running the API, scheduler, worker, and sender as concurrent asyncio tasks. | 0002 |
| Out-of-band alerting | A Telegram bot, outbound only. Independent of WhatsApp, which is the property M14 actually requires. | 0003 |
| Analytics | PostHog Cloud on the free tier, emitting the taxonomy in docs/metrics/event-backbone_tracking_plan.md. Postgres stays the system of record; emission is fire and forget behind a telemetry adapter. | 0004 |

**Stack:** Python with FastAPI and uvicorn, asyncpg for the database, Alembic for migrations, Pydantic for payload validation, httpx for outbound HTTP. Caddy terminates TLS. Postgres is not published to the host network.

**Module boundary, binding.** The API, scheduler, worker, and sender are four independent modules with four independent entrypoints. One container runs them together, but no module imports another's internals or calls it in process. They communicate only through Postgres. This keeps a later split into separate containers a Compose change rather than a rewrite, and it is the constraint that makes the single-process topology safe.

**Telemetry.** Instrumentation is a Phase 1 obligation, not a follow-up. The `runs` table carries `model`, `tokens_in`, `tokens_out` and `cost_usd` columns from the first migration, null in this phase, because adding them in Phase 2 would mean migrating live history into permanently null rows. Emission never blocks a run.

**Timer accuracy protections.** All I/O is strictly async, any synchronous or CPU-bound work runs in a thread pool executor, and a watchdog records the last completed scheduler tick and alerts when it falls behind. These exist because the single-process topology trades process isolation for code discipline.

**Reconciliation, two uses of one routine.** Unipile's send API offers no idempotency key, so M11 cannot be delegated to the provider. The routine that reads the Unipile message list back therefore serves two purposes that should not be confused:

- **On demand, required by M11.** When a crash leaves an outbox row in `sending`, the outcome is genuinely unknown. The routine resolves it before any retry. This is the mechanism for a Must and is not optional.
- **Periodically, as S5.** Unipile's retry budget is five attempts. An outage outliving that window loses inbound events with no trace. The poll sweeps for them and backfills. This is the Should added in v2.

Both paths deduplicate on provider message ID, so a backfilled event behaves exactly like a webhook-delivered one.

## 12. QA

Defined in qa-mode on 2026-11-18. Test strategy confirmed with the user: a fake channel adapter plus recorded contract tests, in-process fault injection for crash cases, a compressed clock in CI plus a standing production assertion for timer accuracy, and a static import check for the ADR 0002 module boundary.

**Dependency note.** Every automated test below runs against the fake channel adapter, which is M18. It must support simulating a lost send response, because AC-10 cannot be tested otherwise: that case is specifically about a send whose outcome is unknown to us.

### 12.1 Acceptance Criteria

Each is individually testable and has a single observable pass condition.

| ID | Criterion | Pass condition |
| :---- | :---- | :---- |
| AC-1 | A message from the allowlisted number produces a reply | One inbound event recorded, one run logged, one outbound message delivered, end to end over the real Unipile link |
| AC-2 | Duplicate webhook delivery is absorbed | The same payload posted 10 times yields exactly 1 row in events and exactly 1 row in outbox |
| AC-3 | The webhook contract is honoured | The endpoint returns HTTP 200, not merely 2xx, in under 30 seconds, with the event already committed before the response is written |
| AC-4 | A failed persist is not acknowledged | With Postgres unavailable the endpoint returns a non-200 status. No event is reported as accepted that was not stored |
| AC-5 | The allowlist holds | A message from any other number is logged with a reason and produces 0 rows in events and 0 worker runs |
| AC-6 | Events are claimed in batches | 3 messages arriving inside the debounce window produce exactly 1 run, not 3 |
| AC-7 | Only one run executes at a time | With two worker instances started concurrently, exactly 1 acquires the advisory lock and exactly 1 run row is created |
| AC-8 | A crashed run is recovered exactly once | After a fault injected between claim and completion, the batch is reprocessed and completes with 1 outbound message total, not 0 and not 2 |
| AC-9 | Leases expire and release work | Events claimed by a dead run become claimable again after the lease window, and are not claimable before it |
| AC-10 | An ambiguous send is resolved, not guessed | After a fault inside the sending window, reconciliation reads the Unipile history and the final state is exactly 1 delivered message, whether or not the original send succeeded |
| AC-11 | The reconciliation poll backfills losses | An inbound message present in the Unipile list but absent from events is backfilled by S5, deduplicated by provider message ID, and processed exactly once |
| AC-12 | Timers fire on time | Across 50 timers spanning a simulated 24 hours, max(fire_time - due_time) is under 5 minutes |
| AC-13 | Timers survive a restart | After a restart with overdue timers pending, each fires exactly once on catch-up |
| AC-14 | A stalled scheduler is detected | When the tick is blocked past the threshold, the health endpoint reports it and a Telegram alert is raised |
| AC-15 | Quiet hours are absolute | Across a full simulated day, 0 outbound messages have a send timestamp inside the quiet window |
| AC-16 | Quiet hours hold rather than drop | A message queued at 02:00 is still queued at 07:59 and is delivered after the window opens |
| AC-17 | The overnight release is paced | Messages released at the window boundary are rate limited, not delivered as a single burst |
| AC-18 | A dropped session is alerted | Simulating a disconnected Unipile session raises a Telegram alert and leaves all outbound messages queued, none failed |
| AC-19 | Dead letters are surfaced | An outbound message exceeding its attempt budget moves to dead, appears on the health endpoint, and raises one alert |
| AC-20 | State restores cleanly | A pg_dump restored into an empty environment resumes processing with no duplicate sends and no lost events |
| AC-21 | Secrets stay out of the repository and the logs | A scan of tracked files, log output, and database rows finds no API key, bot token, or password |
| AC-22 | The health endpoint tells the truth | Reported inbox depth, outbox depth, due timer count, and last run time match direct database queries |
| AC-23 | The module boundary holds | A static import check passes: no module among api, scheduler, worker, sender imports another |

### 12.2 Evaluation Criteria

- AC-1 through AC-11 are release blocking. They are the delivery guarantees ADR 0001 identifies as the only thing standing between this design and a subtle concurrency bug.
- AC-12 through AC-19 are release blocking. They protect commitments the user experiences directly: timeliness, quiet hours, and knowing when the system is broken.
- AC-20 through AC-23 are release blocking but may be verified manually for the first release.
- A test that passes because the fake adapter behaves differently from Unipile is a failed test. The contract tests exist to bound this, and a contract test failure blocks release even when every unit test passes.
- Flakiness is treated as failure. A concurrency test that passes 9 times in 10 has found a bug, not a flake.

### 12.3 Automated Test Cases

**Unit, fast, no I/O**

1. Quiet hours boundary arithmetic across midnight, including a window that spans the date change
2. Debounce window calculation with events arriving at the boundary
3. Idempotency key derivation is deterministic for the same logical message and distinct across runs
4. Nudge-free outbox state machine transitions, including every illegal transition being rejected
5. Allowlist matching, including number format variations (with and without country code, spaces, plus prefix)

**Integration, fake adapter plus Postgres**

6. AC-2: replay the same webhook 10 times concurrently, assert single event and single outbox row
7. AC-4: drop the database connection, assert non-200 and no partial write
8. AC-5: post from a non-allowlisted number, assert 0 events and a log entry with a reason
9. AC-6: post 3 messages inside the debounce window, assert 1 run
10. AC-7: start two workers, assert exactly one acquires the lock
11. AC-8: inject a fault after claim and before completion, assert exactly-once completion
12. AC-9: inject a fault, advance the clock past the lease, assert reclaim; assert no reclaim before expiry
13. AC-10: inject a fault inside the sending window with the fake adapter configured to have already delivered, assert reconciliation produces no second send
14. AC-11: seed the fake Unipile list with a message absent from events, run the poll, assert single backfill and single processing
15. AC-16 and AC-17: queue messages during quiet hours, advance the clock, assert held then paced release
16. AC-19: force repeated send failures, assert dead letter plus exactly one alert

**Scheduler, compressed clock**

17. AC-12: 50 timers across a simulated 24 hours, assert maximum lateness under 5 minutes
18. AC-13: restart with overdue timers, assert each fires exactly once
19. AC-14: block the tick past threshold, assert health reports it and an alert fires

**Contract tests, recorded Unipile responses**

20. Inbound webhook payload shape, text and voice note variants, parses into the expected event
21. Send response shape yields a usable provider message ID
22. Message list response parses for reconciliation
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
| Voice note received before Phase 5 | Persisted with its media reference per S1, acknowledged to the user as not yet supported, never silently dropped. |
| Unipile returns a message ID already recorded | Treated as a duplicate and ignored, not an error. |
| Reconciliation poll finds a message mid-flight | Deduplication by provider message ID makes the overlap harmless. The poll must not race the webhook into a double insert. |
| Outbound message whose recipient is not the allowlisted number | Rejected before send. The system has exactly one legitimate recipient. |
| Database full or read-only | Webhook returns non-200, worker backs off, and an alert fires. The failure must be loud. |
| Telegram itself unreachable | The alert path is best effort. Failure to alert is logged and surfaced on the health endpoint, and must never crash the caller or block the run. |
| Extremely long inbound message | Stored in full. Any truncation happens at send time, not at ingest, so the audit record is complete. |

### 12.5 Known Gap

In-process fault injection cannot prove that `pg_try_advisory_lock` releases when the process dies, because that release is an operating system level connection teardown rather than an application event. The automated suite therefore proves the lock's behaviour but not its release on death, which is the exact property ADR 0001 relies on for M16.

This single case is covered by manual test 6 in docs/user_testing_documentation.md, which kills the container with SIGKILL and asserts that a new worker acquires the lock. It must be run before the first release and after any change to connection handling or pooling.

## Appendix: Decisions Resolved in Discovery

Recorded here so nothing is lost before the later phases are planned just in time. The phase column shows where each decision takes effect.

| PRD open decision | Resolution | Phase affected |
| :---- | :---- | :---- |
| 1. Source of the agent's WhatsApp number | A second physical SIM in a spare or dual-SIM handset. Most reliable for registration and for re-linking after a session drop. | 1 |
| 2. SMS provider for dashboard login | No SMS provider. Dashboard login uses Supabase email OTP. After onboarding, the user enters their WhatsApp number and verifies it once with an OTP delivered over WhatsApp, which proves control of the number at zero cost. | 5 |
| 3. Default quiet hours | 22:00 to 08:00 local, applied until the user changes them on the dashboard. | 1 (enforcement), 5 (editing) |
| 4. Calendar unconnected or no free slot | Fall back to a fixed daily check-in slot from settings, outside quiet hours. The calendar is an optimization, never a hard dependency, so the course cannot silently stall. | 3 |
| 5. Success metric targets | Lowered from the PRD proposals for the first course: at least 70 percent of planned sessions completed by the approved end date, and a positive week-one to final-week trend in the rolling quiz average. Revisit once one course has run. | Metrics |
| 6. Source grading scale | A three-band verdict (worth reading, mixed, skip) with written justification, rather than numeric scores. Avoids false precision from a grader that cannot reliably distinguish adjacent points on a numeric scale. | 4 |
| 7. Handling of a skip-band source | Kept on the read list and marked not recommended, its quiz questions dropped, with confirmed alternatives added alongside. Preserves the audit trail and leaves the user free to disagree with the grader. A mixed verdict keeps the source fully active with the caveat noted in the report. | 4 |
| 8. Automatic grading before first suggestion | No. The light fetch-and-relevance check at ingest stays as specified in PRD 5.2, and the full verification report runs only on request. Avoids paying to grade sources the user never opens. | 2 (ingest check), 4 (full report) |
