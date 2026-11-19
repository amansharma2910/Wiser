---
type: adr
id: 0004
status: accepted
supersedes: null
related_feature: event-backbone
created: 2026-11-18
---

# 0004. PostHog Cloud for product analytics

Amends a recorded consequence of ADR 0001. Does not supersede it.

## Context

metrics-mode on 2026-11-18 produced a tracking plan for event-backbone: a clean-day rate north star, four leading indicators, four hard-zero guardrails, and an eighteen event taxonomy. (Corrected on 2026-11-18: this sentence originally said seventeen, which was a miscount of the tracking plan's own table. The table never changed.) The remaining question was where those events are computed and read, which is what "instrumented" means in the definition of done.

ADR 0001 recorded as a positive consequence that "one datastore holds the entire system state, so the restore drill required by S3 is a single `pg_dump` restore rather than a multi-system recovery procedure." Any dedicated analytics tool with its own store weakens that claim, so the decision cannot be made inside a tracking plan without amending the ADR that stated it.

One constraint was established during the discussion: self-hosting PostHog is not viable on this deployment. Its standard stack requires ClickHouse and Kafka alongside the application, which is sized for a dedicated host, not for a VPS already running Postgres, Caddy, and Wiser.

## Options Considered

### A. SQL views over Postgres, surfaced on the dashboard

Every metric in the tracking plan is derivable from the events, timers, outbox, and runs tables. Define views now, read them from the Phase 5 dashboard, query by psql until then.

- **Blast radius:** none. No new component.
- **Complexity:** low.
- **New dependencies:** none.
- **Build vs buy:** build, but there is very little to build.
- **Cost:** zero.
- **Risks:** no funnels, cohorts, or retention analysis, which Phase 3 product metrics will want. Dashboards must be built by hand.

### B. Grafana or Metabase self-hosted over Postgres

A real analytics UI with dashboards, alerting, and ad-hoc querying, reading the existing tables rather than a parallel event store.

- **Blast radius:** one additional container. Postgres stays the only datastore.
- **Complexity:** low to medium.
- **New dependencies:** one self-hosted service.
- **Build vs buy:** buy the visualisation layer.
- **Cost:** memory on the VPS, no licence.
- **Risks:** a visualisation layer rather than an event pipeline. Product analytics questions in Phase 3 would be written as SQL rather than explored.

### C. PostHog Cloud, free tier

Explicit event emission to a hosted product analytics service.

- **Blast radius:** a telemetry call site in every module that emits. No VPS footprint.
- **Complexity:** low to build, with an ongoing obligation to keep emission non-blocking.
- **New dependencies:** the PostHog client library and an external service.
- **Build vs buy:** buy.
- **Cost:** zero. The free tier covers one million events per month against an expected volume near 900.
- **Risks:** event data leaves the VPS to a third party. A second system holds state. The backbone acquires a dependency on an external service being reachable, which must be neutralised rather than accepted.

### D. Self-hosted PostHog on a separate host

Named for completeness. Full capability and complete data residency, at the price of a second larger VPS running ClickHouse and Kafka to analyse one person's learning data. Rejected on proportionality.

## Decision

**Option C, PostHog Cloud on the free tier**, chosen by the user on 2026-11-18 over the recommendation of option B.

The reasoning that makes it defensible: Phase 3 introduces genuine product analytics questions (where in a session does the user drop off, which quiz formats correlate with retention, does a nudge cadence change behaviour) that are funnel and cohort shaped. Those are expensive to answer in SQL and cheap to answer in PostHog. Paying that setup cost now, while the event taxonomy is being designed anyway, is cheaper than retrofitting it in Phase 3.

Four constraints make it safe, and they are binding rather than advisory:

1. **Postgres remains the system of record.** PostHog holds derived, disposable analytics. Every metric in the tracking plan must also be reconstructable by SQL against the existing tables. Losing the PostHog account must lose dashboards, never history.
2. **Emission is fire and forget.** Asynchronous, never blocking a run. A failed emit is logged and dropped. A PostHog outage must have exactly zero effect on message delivery, the same treatment ADR 0003 gives the Telegram alert path.
3. **Emission goes through a telemetry adapter**, in the same spirit as the channel adapter in M13. No PostHog type appears outside it, so the vendor stays replaceable.
4. **No message content and no raw phone number is ever emitted.** There is one user, so identity carries no analytical value, and message bodies carry real content. Both stay in Postgres.

## Consequences

**Amendment to ADR 0001**

ADR 0001's claim that one datastore holds the entire system state is no longer literally true. The amended claim: **Postgres holds the entire authoritative system state, and a `pg_dump` restore recovers everything needed to operate.** PostHog holds a derived copy of analytics events only. The S3 restore drill is unchanged, and AC-20 still passes against Postgres alone.

**Corrected 2026-11-20.** The second half of that amended claim did not survive Phase 2. ADR 0010 adds markdown course files on their own volume, which are authoritative for the course narrative, so a `pg_dump` restore alone no longer recovers everything needed to operate. Nothing about this ADR's reasoning changes: PostHog still holds only a derived copy and still contributes nothing to recovery. What changed is that the recovery procedure now has two artifacts rather than one, and ADR 0001 carries the restated claim. What is lost in a total PostHog failure is historical dashboards, not the ability to run Wiser or to reconstruct any metric.

**Positive**

- Funnel, cohort, and retention analysis is available from the moment Phase 3 needs it, with no retrofit and no event schema migration.
- Zero infrastructure on the VPS and zero cost at this volume.
- Designing the taxonomy against a real analytics tool tends to produce better event design than designing it against SQL views.

**Negative**

- A second vendor holds project data, and a third system can now be unavailable. Constraint 2 is what keeps that from mattering, and it has to actually be implemented, not merely written down.
- The obligation in constraint 1, that every metric stay reconstructable in SQL, is ongoing. It is easy to add a PostHog-only metric by accident and discover later that it has no durable source.
- Instrumentation now has two homes: the Postgres tables that must support reconstruction, and the emitted events. They can drift.

**Monitoring this decision**

The tracking plan sets an alert if PostHog usage ever approaches 10% of the free tier. At an expected 900 events per month against a one million ceiling, any approach to that threshold means an emission loop, not growth.
