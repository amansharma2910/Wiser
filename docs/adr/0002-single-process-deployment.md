---
type: adr
id: 0002
status: accepted
supersedes: null
related_feature: event-backbone
created: 2026-11-17
---

# 0002. Single application process, three Compose services

## Context

ADR 0001 settles what the backbone is. This decision settles how it is deployed.

The architecture diagram (docs/wiser-architecture.mermaid) draws the API, scheduler, worker, and outbox sender as four separate boxes. That is a logical decomposition, not necessarily a process decomposition. PRD section 9.1 fixes the target as a single VPS running Docker Compose.

The requirement under pressure is the 5 minute timer accuracy target in the plan's non-functional requirements, measured by comparing due time against fire time. Anything that can delay the scheduler's 60 second tick threatens it, and Phase 3 introduces model calls inside worker runs that may take tens of seconds.

## Options Considered

### A. Five services

Caddy for TLS, Postgres, api, worker, and a ticker combining the scheduler and outbox sender. Isolates the scheduler from the worker, so a long agent run cannot delay a tick. Five containers on a small VPS.

### B. Three services, one application process

Caddy, Postgres, and a single app container running the API, scheduler, worker, and sender as concurrent asyncio tasks. Fewest moving parts, lowest memory footprint, one log stream, one deploy unit. The risk is that a single blocking call anywhere in the process starves the timer tick, and Phase 3 will supply plenty of candidates.

### C. Six services

Every box in the diagram as its own container. Maximum failure isolation and an exact mapping to the mermaid file, at the cost of six containers to deploy, monitor, and debug for one user.

## Decision

**Option B, three services**, chosen by the user on 2026-11-17 over the recommendation of option A.

The choice is sound on footprint and operational simplicity grounds. It is made safe by one binding constraint:

**The API, scheduler, worker, and sender are built as four independent modules with four independent entrypoints. The single container runs them together as asyncio tasks, but no module may import another's internals or call it in-process.** They communicate only through Postgres, exactly as they would across container boundaries.

The consequence is that moving to option A or C later is a Compose file change and an entrypoint change, not a rewrite. This preserves the escape hatch at effectively zero cost today.

Three further constraints protect the timer accuracy target:

1. All I/O is strictly async: asyncpg for the database, httpx for HTTP. No synchronous client libraries in the process.
2. Any CPU-bound or unavoidably synchronous work runs in a thread pool executor, never on the event loop.
3. A watchdog records the timestamp of the last completed scheduler tick. If it falls further behind than a configured threshold, the condition is reported on the health endpoint and alerted through the channel in ADR 0003. This converts a silent accuracy failure into a visible one.

### Configuration

This decision also fixes where configuration lives, which closes PRD open item 11.2.3. The user's local timezone, used to enforce quiet hours from Phase 1, is read from an environment variable. It is superseded by the settings record when the dashboard ships in Phase 5. Quiet hours themselves default to 22:00 to 08:00 local, per PRD decision 3.

All secrets live in environment variables only, per the plan's non-functional requirements. The repository has no `.gitignore` and zero commits, so one must exist before the first commit.

## Consequences

**Positive**

- One container to build, deploy, restart, and read logs from.
- Lowest memory footprint, which matters on a VPS sized for a personal tool.
- The module boundary constraint means the diagram stays an accurate description of the system even though the process topology differs from it.

**Negative**

- A crash takes down the API, the scheduler, and the worker together. For a single-user tool with automatic container restart this is acceptable, but it is a real reduction in isolation compared to option A.
- The discipline against in-process calls between modules has to be maintained deliberately. It is the kind of boundary that erodes quietly, and once eroded the escape hatch is gone.
- Timer accuracy now depends on code discipline (strict async) rather than on process isolation. The watchdog exists because of this, and it is not optional.

## Note, 2026-11-25: the settings record

The settings record anticipated above arrives with ADR 0022. Timezone, quiet
hours, the check-in window and the fixed slot move from the environment to a
Postgres row, and the environment values become its seed. ADR 0022's live
settings holder depends on this ADR's single process; splitting the process
requires revisiting that decision.
