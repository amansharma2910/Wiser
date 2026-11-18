---
type: implementation_plan
feature: event-backbone
version: 1
status: superseded
unplanned: false
linear_issue: null
created: 2026-11-17
updated: 2026-11-18
---

# Implementation Plan: Event Backbone

**Superseded by version 2 on 2026-11-18.** See docs/plans/implementation_plan_event-backbone_2.md.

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

### Should

| ID | Requirement |
| :---- | :---- |
| S1 | Voice note webhooks are persisted with their media reference even though transcription does not exist until Phase 5, so no inbound content is lost in the interim. |
| S2 | Structured logging with a correlation ID carried across webhook, inbox event, worker run, and outbox message. |
| S3 | Daily automated backup of Postgres, with a documented restore procedure that has been executed once. |
| S4 | A health endpoint reporting inbox depth, outbox depth, due timer count, last successful run, and Unipile session status. |

### Could

| ID | Requirement |
| :---- | :---- |
| C1 | Dead letter handling: an event or outbound message that fails a bounded number of attempts moves to a dead state and appears on the health endpoint rather than retrying forever. |
| C2 | A fake channel adapter that writes to stdout, so the full loop can be exercised locally without a live Unipile session. |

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
| Webhook endpoint unreachable | Return a failure status so the provider retries. Deduplication makes retried delivery safe. See Open Questions on Unipile retry policy. |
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

**Stack:** Python with FastAPI and uvicorn, asyncpg for the database, Alembic for migrations, Pydantic for payload validation, httpx for outbound HTTP. Caddy terminates TLS. Postgres is not published to the host network.

**Module boundary, binding.** The API, scheduler, worker, and sender are four independent modules with four independent entrypoints. One container runs them together, but no module imports another's internals or calls it in process. They communicate only through Postgres. This keeps a later split into separate containers a Compose change rather than a rewrite, and it is the constraint that makes the single-process topology safe.

**Timer accuracy protections.** All I/O is strictly async, any synchronous or CPU-bound work runs in a thread pool executor, and a watchdog records the last completed scheduler tick and alerts when it falls behind. These exist because the single-process topology trades process isolation for code discipline.

**Scope confirmation.** The reconciliation routine, which compares the Unipile message list against our records, ships in this phase. It is required to satisfy M11 for the ambiguous-send case, because Unipile's send API offers no idempotency key, and it covers the bounded inbound retry gap at no extra cost. This is a mechanism for an existing Must, not added scope, so the plan version is unchanged.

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
