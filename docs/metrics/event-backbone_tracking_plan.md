---
type: tracking_plan
feature: event-backbone
status: draft
review_due: null
linear_issue: null
created: 2026-11-18
updated: 2026-11-18
---

# Tracking Plan: Event Backbone

## 1. Objective Anchor

The plan's stated objective is "a durable event loop on which every later phase can be built without revisiting delivery guarantees."

This phase cannot move Wiser's product objectives (70% course completion, positive quiz trend) because no course exists yet. Those stay Not Started in the roadmap after this ships, and that is the correct reading rather than a gap. Every metric below traces to a delivery guarantee in plan v3, and anything that did not trace to one was left out.

Three things were deliberately rejected as vanity: total messages processed, uptime percentage, and events per day. At one user and roughly 10 to 30 events daily, volume measures nothing about whether the system is correct.

## 2. North Star

**Clean-day rate.** The proportion of days on which the backbone did not misbehave.

A day is clean when all of the following hold:

| Condition | Source |
| :---- | :---- |
| Zero quiet hours violations | `quiet_hours_violated` count is 0 |
| Zero dead letters | `dead_letter_created` count is 0 |
| Zero duplicate deliveries from defects | `duplicate_delivery_detected` count is 0. Policy-driven resends after an ambiguous send are counted separately and do not break a clean day, because preferring redelivery over loss is the intended behaviour |
| Zero unrecovered lost events | No update aged past Telegram's 24 hour retention without being drained |
| Maximum timer lateness under 300 seconds | `max(timer_fired.lateness_s)` |
| Run failure rate under 1% | `run_failed` over `run_started` |

Target: **100%**. Any value below it names a specific day and a specific breached condition, which is what makes this actionable rather than decorative.

A drained webhook backlog does **not** break a clean day. Telegram held the updates and the drain recovered them, which is the system working as designed. It is tracked separately as an early warning, because the 24 hour retention window is a real deadline.

Chosen over a per-event rate because at this volume a single bad event swings a percentage by several points, so the number would be noisy and untrendable. A daily binary verdict aggregates correctly at low volume.

## 3. Leading Indicators

| Indicator | Traces to | Target | Why it leads |
| :---- | :---- | :---- | :---- |
| Max timer lateness, daily | NFR timer accuracy, AC-12 | Under 300s | Degrades gradually before it breaches, so a rising trend warns before a check-in is actually missed |
| Webhook pending_update_count | S5, AC-11, AC-18 | Should return to 0 | A sustained backlog means webhook delivery is failing. Telegram holds updates for 24 hours, so this is an early warning with a hard deadline attached rather than an immediate loss |
| Run failure rate | M15, M16 | Under 1% | Failures that are retried successfully still indicate instability |
| Ambiguous send rate | M11, AC-10 | Tracked, expected near zero | The one case Telegram cannot make exactly-once. A rising rate means crashes are landing inside the send window more often than chance suggests, which points at a stability problem |

## 4. Guardrails

All hard zeros. Any non-zero value is a release blocker, not a trend to watch.

| Guardrail | Event | Note |
| :---- | :---- | :---- |
| Quiet hours violations | `quiet_hours_violated` | The one that protects the product from being muted |
| Duplicate outbound deliveries from defects | `duplicate_delivery_detected` | The failure mode ADR 0001 exists to prevent. Explicitly excludes the ambiguous-send policy case, which is intended behaviour, not a defect |
| Unrecovered lost events | derived from `webhook_drain_run` | An update that aged out of Telegram's 24 hour window undrained is a real loss |
| Ingestion p95 latency | `event_received.latency_ms` | Must stay low in both transports. A slow acknowledgement in webhook mode grows `pending_update_count`, which is the leading edge of a 24 hour clock |

## 5. Event Taxonomy

**Eighteen events.** The table below is authoritative. ADR 0004's context section and earlier roadmap entries describe this as a seventeen event taxonomy, which was a miscount of this same table; corrected 2026-11-18.

Naming is snake_case `object_action`. Properties list what must be captured. The implementation column was added on 2026-11-18 and names the module that emits each event, so a change to either side is visible as drift.

**Privacy constraint, binding on every event below: no message content and no raw Telegram user ID is ever emitted.** There is one user, so identity carries no analytical value. Message bodies carry real content and stay in Postgres.

| Event | Properties | Fires where | Implemented in |
| :---- | :---- | :---- | :---- |
| `event_received` | source (telegram, timer), kind (text, voice, timer), transport (polling, webhook), dedup_hit, latency_ms | Transport shim, after the event is committed and before the acknowledgement (2XX in webhook mode, offset advance in polling mode) | `ingest.Ingestor.report` |
| `event_rejected` | reason (not_allowlisted, malformed, unsupported) | Webhook receiver, before persist | `ingest.Ingestor.report` |
| `run_started` | run_id, batch_size, trigger (message, timer) | Worker, immediately after the advisory lock is acquired | `worker.service.Worker._run_locked` |
| `run_completed` | run_id, duration_ms, events_processed, messages_queued, timers_set, model, tokens_in, tokens_out, cost_usd | Worker, on successful commit. The last four are null in Phase 1 | `worker.service.Worker._execute` |
| `run_failed` | run_id, error_class, reclaimed | Worker exception path and the lease reclaim path | `worker.service.Worker._fail_run` and the reclaim path in `_run_locked` |
| `message_queued` | reason (reply, nudge, alert), held_for_quiet_hours | Outbox writer | `worker.service.Worker._commit` |
| `message_sent` | attempts, latency_ms, queued_duration_ms | Sender, on success | `sender.service.Sender._dispatch` |
| `message_failed` | attempts, error_class, dead_lettered | Sender, on failure | `sender.service.Sender._handle_failure` |
| `timer_scheduled` | kind, lead_time_s | Worker, when a follow-up timer is set | `worker.service.Worker._commit` |
| `timer_fired` | kind, lateness_s, catch_up | Scheduler, on claim. **The primary source for timer accuracy** | `scheduler.service.Scheduler.fire_due_timers` |
| `quiet_hours_held` | window_end | Outbox quiet hours gate | `worker.service.Worker._commit` and `sender.service.Sender._defer_due_messages` |
| `quiet_hours_violated` | sent_at_local | Post-send assertion. Should never fire | `sender.service.Sender._assert_not_quiet` |
| `duplicate_delivery_detected` | detected_by (constraint, manual) | Outbox unique constraint handler. **A bug signal, not the policy case.** Policy-driven resends after an ambiguous send are `ambiguous_send_resent` | `worker.service.Worker._commit` |
| `ambiguous_send_resent` | outbox_id, seconds_in_sending | Recovery path, when a row stuck in `sending` is re-sent per the ADR 0005 policy. May or may not produce a user-visible duplicate; that is unknowable | `sender.service.Sender.recover_ambiguous` |
| `webhook_drain_run` | pending_count_before, drained_count, trigger (manual, automatic) | Webhook drain procedure, per S5 | `transport.drain.WebhookDrain.run` |
| `webhook_health_changed` | pending_update_count, last_error_message, healthy | Health check, on transition only. Replaces session health, which no longer exists: bot tokens do not expire and there is no QR link to drop | `scheduler.service.Scheduler.check_transport_health` |
| `alert_raised` | alert_type, channel, delivered | Alert adapter | `alerts.service.Alerter.raise_alert` |
| `dead_letter_created` | object_type (event, message), attempts, error_class | Dead letter handler | `worker.service.Worker._sweep_dead_letters` and `sender.service.Sender` |

## 6. Unit Economics

Phase 1 has **zero inference cost**. No model is called. The concrete action is structural rather than measured:

- The `runs` table carries `model`, `tokens_in`, `tokens_out`, and `cost_usd` columns from the first migration, left null in this phase. PRD 7.2 requires every run logged with model, token usage, and cost. Adding those columns in Phase 2 would mean a migration over live history, and the backfilled rows would be permanently null anyway.
- `run_completed` carries the same four properties from day one, so the Phase 2 cost dashboard needs no event schema change.
- This also seeds the Phase 6 `cost-tracking` roadmap item rather than leaving it to start from nothing.

| Cost line | Phase 1 | Ceiling |
| :---- | :---- | :---- |
| Model inference | 0 USD | To be set in Phase 2, once real token counts exist. Inventing a ceiling now would be a guess presented as a budget |
| VPS | 6 to 12 USD per month | Unchanged |
| PostHog Cloud | 0 USD | Free tier covers 1M events per month. At roughly 30 events a day this is effectively unlimited. Alert if usage ever approaches 10% of it, which would indicate an emission loop |
| Telegram Bot API | 0 USD | Free with no quota relevant at this volume. The Unipile subscription in earlier versions of this plan is removed entirely by ADR 0005 |
| Transactional email for alerts | Low, free tier likely sufficient | Alert volume should be near zero in normal operation |

## 6a. Instrumentation Status, 2026-11-18

All eighteen events are implemented as the `Event` enum in
`backend/src/wiser/telemetry/base.py` and are emitted from the call sites
named in section 5, through the ADR 0004 telemetry adapter.

**This document stays `status: draft` regardless.** Instrumentation means
events arriving somewhere they can be read, and no PostHog project exists
yet, so no event has ever been received. Flipping the status now would record
a capability that has not been demonstrated.

What gates the flip, in order:

1. Create a PostHog project in the **US** region, which ADR 0006 fixed and
   which is irreversible once created.
2. Set `WISER_POSTHOG_API_KEY`. Emission is disabled without it by design, so
   the system runs end to end with no key at all.
3. Confirm at least one event arrives in PostHog.
4. metrics-mode then sets `status: instrumented`.

Until then, ADR 0004 constraint 1 is what keeps this from mattering: every
metric above is reconstructable in SQL against the events, timers, outbox and
runs tables, so nothing is lost while the key is absent.

## 7. Review Checkpoint

**Trigger: the first completed course, or 30 days after ship, whichever comes first.** release-mode writes the resolved date into `review_due` at ship time.

The backbone is only genuinely proven once it has carried a real course end to end, because that is what exercises timers, quiet hours, and nudges under real conditions. The 30 day cap exists so the review cannot be postponed indefinitely if the SIM, VPS, or Unipile dependencies slip.

At review, compare against:

1. Clean-day rate over the period, with every unclean day named and explained.
2. Whether any later phase had to revisit a delivery guarantee, which is the literal objective and is assessed by inspection rather than by a metric.
3. Baselines established for session uptime and timer lateness, which have no target yet because no prior data exists.

## 8. Implementation Notes

These are constraints on how instrumentation is built, not on what is measured.

1. **Emission goes through a telemetry adapter**, in the same spirit as the channel adapter in M13 and the alert adapter in ADR 0003. PostHog types must not leak into the worker.
2. **Fire and forget.** Emission is asynchronous and never blocks a run. A failed emit is logged and dropped. A PostHog outage must have zero effect on message delivery, exactly as ADR 0003 treats the Telegram path.
3. **Postgres remains the system of record.** PostHog holds derived, disposable analytics. Every metric in this plan must also be reconstructable by SQL against the existing tables, so losing the PostHog account loses dashboards, never history.
4. **No content, no identifiers.** See the constraint in section 5.
5. See ADR 0004 for the decision to introduce PostHog and what it amends in ADR 0001, and ADR 0005 for the channel change that reshaped this taxonomy on 2026-11-18.
