---
type: adr
id: 0007
status: accepted
supersedes: null
related_feature: course-planner
created: 2026-11-20
---

# 0007. Planner execution: a Postgres step machine, not a framework checkpointer

## Context

Phase 2 puts work inside the agent run that Phase 1 never contemplated. Planning a course means several model calls and several page retrievals, and the syllabus approval is a deferred action: the run ends while waiting and resumes when the user replies, possibly days later.

Phase 1 was built around the opposite assumption. `worker/handler.py` is a pure synchronous function and says so in its docstring: "No I/O, so the worker's transaction boundaries stay obvious." A survey of the execution seam established six facts that constrain every option below.

1. **The advisory lock spans the whole run.** It is taken before the batch is claimed and released after the commit, so nothing else runs while the handler is calling a vendor. The lock, not the lease, is what prevents concurrent runs, which is the reason ADR 0006 can call the lease length non-critical.
2. **A timer is not a prompt handoff.** A timer row written by a run becomes an inbox event only on the next scheduler tick, which is a fixed 60 second sleep with no early wake. With the 3 second debounce and the 1 second worker poll, a due-now timer costs 0 to 64 seconds, about 34 on average. A six step plan chained this way spends roughly three and a half minutes waiting on the clock before any model time. The one existing test for follow-up timers calls `fire_due_timers` directly and advances the debounce by hand, so this latency had never been observed.
3. **The event retry path has no backoff.** A failed run releases its events without touching `created_at`, so the next 1 second poll reclaims them and increments `attempts`. Five attempts dead-letters the event. With a pure handler this is nearly unreachable. With a vendor call inside it, a thirty second provider outage burns the entire attempt budget in about five seconds and dead-letters the user's message.
4. **`RunOutcome` carries only messages and timers.** The M8 single-transaction guarantee consumes exactly those two lists. A course row, a topic row or planner state has no route into that transaction.
5. **`claim_batch` claims everything claimable, with no limit.** A continuation event and an unrelated user message arrive in the same batch and the same handler call.
6. **Nothing in `src/wiser/` writes to the filesystem**, and the app container declares no volumes.

ADR 0001 anticipated a different answer. It twice recorded that LangGraph's Postgres checkpointer would arrive in Phase 2 and deliver resumable approval waits, once as part of the argument for rejecting Temporal, and once in its consequences as "nothing contends with LangGraph's Postgres checkpointer when it arrives in Phase 2". That expectation was formed before any step machine existed. This ADR revisits it against the facts above and against ADR 0001's own stated principle that two durability layers contending over the same state is worse than one.

Two external facts were established before deciding. The official Postgres checkpointer is built on psycopg rather than asyncpg, so adopting it adds a second database driver and a second connection pool to a process that ADR 0002 restricted to strictly async asyncpg. An asyncpg implementation exists as a contributed pull request, not as the shipped default. Second, the checkpointer commits on its own schedule, independent of the transaction the worker opens, so a run would have two commit authorities.

## Options Considered

### A. Postgres step machine, LangGraph deferred to Phase 3

Planner state in Postgres, one bounded step per run, plain async orchestration. LangGraph arrives in Phase 3, where the session and quiz flow genuinely branches.

- **Blast radius:** the handler seam goes async, `RunOutcome` is extended, new tables, new event source.
- **Complexity:** lowest. Every mechanism is one the codebase already has.
- **New dependencies:** none beyond the OpenRouter and Exa HTTP adapters, which are raw `httpx` like the three existing vendor integrations.
- **Build vs buy:** build, consistent with ADR 0001's decision to hand-roll the backbone.
- **Cost:** no effect on inference spend, which is driven by prompts rather than by who schedules them.
- **Risks:** LangGraph arrives in Phase 3 against code that did not anticipate it, so some rework.

### B. LangGraph's Postgres checkpointer owns planner durability

The planner is a graph, `interrupt()` holds the approval wait, the checkpointer persists after each node, and the worker resumes with the user's reply.

- **Blast radius:** all of A, plus a second connection pool, checkpoint tables outside Alembic, and a second commit authority inside every run.
- **Complexity:** highest. Every crash point has to be reasoned about twice.
- **New dependencies:** langgraph, langgraph-checkpoint-postgres, psycopg.
- **Build vs buy:** buy the execution model, which is what ADR 0001 rejected when it rejected Temporal.
- **Risks:** checkpoint state and domain state can disagree after a crash. psycopg contradicts ADR 0002's async discipline. Framework tables sit outside our migrations and outside the S3 restore drill, weakening ADR 0001's single-datastore claim in a way that is easy to miss because the tables are in the same database.

### C. Postgres step machine owns durability, LangGraph orchestrates inside a step

Durability, recovery and the approval wait are exactly as in A. LangGraph is adopted now, with no checkpointer, as the orchestrator within a single step.

- **Blast radius:** A plus one dependency and its transitive tree.
- **Complexity:** medium.
- **Risks:** stated plainly, LangGraph does very little in Phase 2 under this arrangement. The planner is largely linear and a research fan-out is `asyncio.gather`. The dependency is paid for now to position Phase 3.

## Decision

**Option C**, chosen by the user on 2026-11-20 over the least-impact option A.

The reasoning for preferring C to A is that the Phase 2 LangGraph adoption was already decided during requirements discovery, and C delivers it without creating the second durability layer. The reasoning for rejecting B is that the step machine now does the job ADR 0001 expected the checkpointer to do, with one commit authority instead of two.

Eight specifics form part of this decision rather than being left to implementation.

1. **Planner state lives in Postgres**, and one worker run executes exactly one bounded step. The step budget is a configured value that stays well inside the five minute claim lease and does not breach the three minute watchdog threshold.

2. **Steps hand off by a self-enqueued continuation event**, not by a timer. A run writes its continuation directly into the inbox, and the worker's existing one second poll picks it up, costing roughly four seconds per step instead of thirty-four. This requires migration 0002 to widen the `events.source` check constraint with a third value, `internal`. It introduces one genuinely new pattern, a run writing to its own inbox, and that is recorded here rather than left to be discovered.

3. **LangGraph runs inside a step with no checkpointer.** The graph is constructed per step from the Postgres planner record and discarded at the end of it. No framework state outlives a step, so the planner record is the only source of truth and the restore drill continues to cover everything.

4. **The handler seam becomes async.** The conversion is all or nothing across eleven call sites and the two injected test handlers, because `filterwarnings = ["error::RuntimeWarning"]` turns an un-awaited coroutine into a test failure. That setting makes a partial conversion impossible to land silently, which is the reason the change is safe to make in one pass.

5. **`RunOutcome` gains a third list, for domain writes**, so course rows, topic rows and planner state commit inside the existing M8 transaction alongside messages and timers. The rejected alternative was handing the handler a connection, which would let a planner write escape the boundary that makes a partial run impossible.

6. **Vendor failures never propagate out of the handler.** They are caught, recorded on the planner state, and retried on the planner's own schedule, so the event completes normally and the attempt budget is untouched. Separately, and independently useful, the worker's event retry path gains backoff mirroring the outbox schedule, so any future handler fault is also protected rather than consuming five attempts in five seconds.

7. **Timer cancellation is implemented.** `TimerStatus.CANCELLED` exists in the model and in the check constraint, but nothing has ever written it. The planner's abandon path needs it.

8. **A mixed batch is normal.** Because `claim_batch` takes everything claimable, a continuation event and a user message can arrive together. The handler is written for that case rather than against it, which is also what makes the user's message answered promptly during planning.

## Consequences

**Positive**

- One durability layer. The planner record is authoritative, `pg_dump` still captures the entire system, and the S3 restore drill keeps its meaning.
- Step latency drops from roughly 34 seconds to roughly 4, without touching the scheduler tick that ADR 0006 tuned against the five minute timer accuracy target.
- The advisory lock is held for one bounded step rather than for an entire plan, so the system stays responsive to the user while planning.
- Two latent Phase 1 weaknesses are fixed rather than inherited: the backoff-free retry path and the unimplemented timer cancellation.
- The M8 single-transaction guarantee extends to domain state instead of being bypassed by it.

**Negative**

- A run writing to its own inbox is a new pattern, and the `internal` source makes the inbox no longer purely a record of things that happened outside the system.
- LangGraph is a framework-scale dependency that does little this phase. If Phase 3 does not adopt it as expected, it was paid for and not used.
- The async handler seam retires a documented Phase 1 property. `handler.py` says the purity keeps the transaction boundaries obvious, and `docs/Wiser/DOCUMENTATION.md` states that replacing the handler with a LangGraph agent changes nothing about those boundaries. The boundaries do not move, but what sits between them now includes network I/O that can fail, so both statements need correcting when documentation-mode next runs.
- The handler has no unit tests at all today and all of its coverage is integration coverage that skips without a database. The seam is being changed where the safety net is thinnest.

**Obligations this creates**

- The step budget, the worker retry backoff schedule and the continuation latency are configured values, recorded in the ADR 0006 amendment, never hard-coded.
- A test must assert that no run exceeds the step budget, measured from the `runs` table across a full planning session, and a test must assert that a user message sent during planning is answered without waiting for the plan to finish.
- The import-linter contracts gain the new shared packages as source modules, or the new code falls outside every contract silently. The M13-style contract gains the model and search vendor modules as forbidden imports.
- `tests/conftest.py` truncates a hard-coded list of five tables. Every new Phase 2 table must be added there, and nothing detects the omission.
- ADR 0006 parameter 2 says the claim lease is revisited in Phase 3 when real model-call durations exist. Those durations now appear in Phase 2, so the revisit moves forward with them.
