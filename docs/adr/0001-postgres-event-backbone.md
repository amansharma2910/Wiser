---
type: adr
id: 0001
status: accepted
supersedes: null
related_feature: event-backbone
created: 2026-11-17
---

# 0001. Postgres-only event backbone, hand-rolled

## Context

Wiser follows the always-on agent pattern described in PRD section 5.3: the agent sleeps and wakes for short runs when a WhatsApp message arrives or a timer fires. The approved Phase 1 plan (docs/plans/implementation_plan_event-backbone_1.md) requires a durable event inbox, a timer store, an outbox with idempotent sending, and a worker that processes at most one run at a time.

The repository is greenfield: zero commits, no dependency manifest, no schema. Nothing constrains the choice except the requirements themselves and the deployment target, which PRD section 9.1 fixes as a single VPS running Docker Compose for a single user.

Four requirements shape the decision more than the rest:

- **M5** requires claiming a *batch* of events, so a burst of messages produces one run with full context, not several runs that each see a fragment.
- **M9** requires at most one worker run at a time, which is what keeps the Phase 3 markdown memory files free of write conflicts.
- **M11** requires that a retried send never produces a duplicate WhatsApp message.
- **M16** requires that a worker killed mid-run loses nothing and duplicates nothing.

Two external facts were established before deciding, both of which bear directly on the options:

- Unipile retries a failed webhook delivery five times with incremental delay, and treats only HTTP 200 returned within 30 seconds as success. Inbound delivery is therefore at-least-once with a bounded retry budget, not best-effort, and not guaranteed indefinitely.
- Unipile's send API documents no client-supplied idempotency key. M11 cannot be delegated to the provider.

## Options Considered

### A. Postgres-only, hand-rolled

Four tables (events, timers, outbox, runs). Events claimed with `SELECT ... FOR UPDATE SKIP LOCKED` plus a lease column. The single-run constraint enforced by a Postgres advisory lock. Scheduler as a plain asyncio loop on a 60 second tick.

- **Locks in:** a schema we own, which every later phase reads and writes directly.
- **Complexity:** medium, roughly 600 to 900 lines for the backbone.
- **New dependencies:** fastapi, uvicorn, asyncpg, alembic, pydantic, httpx. No new infrastructure services.
- **Build vs buy:** build. The mechanics are well understood and the requirements are unusually specific.
- **Cost:** one VPS, roughly 6 to 12 USD per month. No inference cost in this phase.
- **Risks:** we own the correctness of lease expiry and retry. The classic failure modes are lease races and at-least-once semantics leaking into duplicate sends.

### B. Postgres-backed job queue library

Delegate claiming, leasing, retry, and periodic scheduling to a maintained library such as procrastinate or pgqueuer. Still Postgres, still a single datastore, no Redis.

- **Locks in:** the library's job model. Phases 2 to 6 would express all work as its tasks.
- **Complexity:** low for the queue mechanics, medium for the misfit described below.
- **New dependencies:** the above plus procrastinate.
- **Build vs buy:** buy the queue, build the rest.
- **Cost:** identical to A.
- **Risks:** grain mismatch. Queue libraries hand out one job at a time and are engineered to maximise concurrency. M5 wants batch claiming and M9 wants strict serialisation. We would spend effort suppressing the library's principal feature, and the inbox is not really a queue: it is an event log the worker reads in batches with conversational context.

### C. Temporal durable execution

Durable timers, retries, and resumable workflows as a managed execution model.

- **Locks in:** workflow-as-code. The agent loop becomes a Temporal workflow.
- **Complexity:** low in application code, high operationally.
- **New dependencies:** a Temporal server, its own database, and several sidecar services.
- **Build vs buy:** buy the entire execution model.
- **Cost:** self-hosting needs 2 to 4 GB of RAM realistically, so a larger VPS. Temporal Cloud introduces a paid external dependency in the core loop.
- **Risks:** operational weight out of all proportion to one user on one VPS. Its strongest argument here would be resumable approval waits for PRD 5.3's deferred actions, but LangGraph ships a Postgres checkpointer with interrupt support, which delivers that in Phase 2 without a second durability system. Two durability layers contending over the same state is worse than one.

## Decision

**Option A.** The backbone is built directly on Postgres with no queue library and no execution engine.

Specifics that form part of this decision rather than being left to implementation:

1. **Schema:** four tables. `events` (the inbox, covering both inbound messages and fired timers), `timers`, `outbox`, and `runs` (the audit log required by PRD 7.2). Managed with Alembic migrations from the first commit. **Amended by implementation on 2026-11-18:** a fifth table, `system_state`, holds operational cursors. It is not a backbone table and the amendment below explains why it is unavoidable.
2. **Claiming:** `SELECT ... FOR UPDATE SKIP LOCKED` with a lease column recording the owning run and an expiry. A crashed run's events become reclaimable when the lease expires.
3. **Single-run constraint:** `pg_try_advisory_lock` on a fixed key, held on a dedicated session-scoped connection for the duration of the run. Advisory locks release automatically when the connection dies, which is precisely the crash semantics M16 needs. A lease table was rejected for this purpose because it requires a timeout tuned against an unknown worst-case run duration, and Phase 3 grading runs will make that worst case both longer and less predictable.
4. **Batching window:** claim every pending event, with a short debounce of 3 to 5 seconds after the newest event, so three rapid messages produce one run rather than three.
5. **Idempotent sending:** because Unipile offers no idempotency key, the outbox carries an explicit `queued` to `sending` to `sent` state machine, recording the provider's returned message ID on success. A crash inside the `sending` window is genuinely ambiguous and is resolved by reading the Unipile chat history back before retrying.
6. **Reconciliation routine:** a single routine that compares the Unipile message list against our records. It is required to satisfy M11 for the ambiguous-send case, and it covers the bounded inbound retry gap at no additional cost.
7. **Webhook contract:** the receiver persists the event and returns HTTP 200 within the 30 second budget. Processing never happens before the response. **Superseded by ADR 0005 on 2026-11-18:** the channel is now Telegram, with two transports. The persist-then-acknowledge principle survives unchanged; the specific 30 second Unipile budget does not apply.
8. **Scheduler:** a 60 second asyncio tick, which leaves ample headroom against the 5 minute timer accuracy target.

## Amendment, 2026-11-18: the system_state table

Implementation surfaced a requirement this ADR did not anticipate. Three pieces of state must survive a restart and have nowhere to live among the four tables:

- **The polling offset.** The obvious derivation, `max(events.update_id) + 1`, does not work. AC-5 requires that an update from a non-allowlisted sender is never written to `events`. Its update_id would therefore never raise the derived offset, Telegram would redeliver it on every poll, and a single message from a stranger would wedge the cursor permanently. The offset has to be stored independently of what was accepted.
- **The scheduler heartbeat.** The ADR 0002 watchdog compares the last completed tick against a threshold. Holding that in memory makes the watchdog useless across exactly the restarts it exists to detect.
- **Alert transition flags.** AC-14 and AC-18 both assert that one email is raised, not one per check. That requires remembering whether the condition was already true, and a condition can outlive a process.

Three options were weighed during implementation:

- **A. Columns on an existing table.** Rejected: none of these values belongs to an event, a timer, a message or a run, and a singleton row on a log table is a worse lie than a new table.
- **B. A file on disk.** Rejected: it breaks the ADR 0004 claim that a `pg_dump` restore recovers everything needed to operate, and it introduces a second thing to back up.
- **C. A key and value table.** Chosen.

**Decision: a fifth table, `system_state`, with `key`, `value` as jsonb, and `updated_at`.**

It is deliberately not a backbone table. It holds no events, no messages and no history, nothing queries it in aggregate, and no later phase builds on its shape. It is the smallest durable place to keep three cursors.

The consequences recorded below are unaffected. `pg_dump` covers it like everything else, so the S3 restore drill and AC-20 still pass against Postgres alone, and the count that matters for the single-datastore claim is still one database.

Key names are collected in `backend/src/wiser/state_keys.py` rather than scattered as literals, which also keeps the four modules from importing one another to share a string and so preserves AC-23.

## Consequences

**Positive**

- One datastore holds the entire system state, so the restore drill required by S3 is a single `pg_dump` restore rather than a multi-system recovery procedure. **Amended by ADR 0004 on 2026-11-18:** PostHog Cloud now holds a derived copy of analytics events. Postgres remains the sole authoritative store, and PostHog holds nothing needed to operate. **Amended again by ADR 0010 on 2026-11-20, and this one is a real reduction:** Phase 2 adds markdown course files on their own volume, holding the course narrative and the update log. They are authoritative for what they hold, so a `pg_dump` restore alone no longer recovers everything needed to operate. The restated claim: **Postgres holds all structured state and is the point of record; a complete restore is the database dump plus the file archive, taken from the same run.** AC-20 is restated accordingly in the Phase 1 plan, and manual test 8 was rewritten to cover both artifacts. The objection raised against a file on disk in the `system_state` amendment below still stands; ADR 0010 accepts it knowingly rather than refuting it.
- No infrastructure service beyond Postgres, which keeps the VPS small and the Compose file legible.
- The schema is ours, so Phase 3's spaced repetition and Phase 4's nudge policy can query it directly without translating through a job abstraction.
- Nothing contends with LangGraph's Postgres checkpointer when it arrives in Phase 2.

**Negative**

- We own the correctness of claiming, leasing, and retry. These are solved problems elsewhere, and we are re-solving them.
- The eight success criteria in the plan are the only thing standing between this and a subtle concurrency bug. They are not optional, and they must be executable rather than prose.

**Obligations this creates**

- The reconciliation routine ships in Phase 1. It is load-bearing for M11, not a nice-to-have.
- The inbound webhook handler must do nothing beyond validating, deduplicating, and persisting. Any work added to that path risks the 30 second budget and converts a retryable failure into a lost event.
- Every claim path must be covered by a test that kills the process mid-run, per success criterion 3.
