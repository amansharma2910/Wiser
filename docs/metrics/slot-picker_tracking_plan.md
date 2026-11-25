---
type: tracking_plan
feature: slot-picker
status: draft
review_due: null
linear_issue: null
created: 2026-11-21
updated: 2026-11-25
---

# Tracking Plan: Slot Picker

## 1. Objective Anchor

The plan's stated objective is that check-ins arrive when the learner can act
on them, which is the cheapest lever on course completion (business goal 1).

The question this plan exists to answer is whether the calendar earns its
place. PRD decision 4 already treats it as an optimisation over a fixed slot.
If calendar-picked check-ins are started no sooner than fixed-slot ones, the
Google integration is cost without benefit.

Two things were rejected as vanity. **Calendar calls made** counts plumbing.
**Picks from the calendar** rises simply because the calendar is connected,
not because it helps.

## 2. North Star

**Same-day start rate by slot source**: the share of check-ins whose session
is started within 3 hours of delivery, reported separately for calendar picks
and fixed-slot picks.

Target: **at least 70 percent overall**, and calendar picks **no worse** than
fixed-slot picks. Both are provisional until a course has run.

The overall rate is shared with the session engine as a leading indicator of
completion. The split by source is this plan's own measure.

## 3. Leading Indicators

| Indicator | Traces to | Target | Why it leads |
| :---- | :---- | :---- | :---- |
| Fallback rate by reason | SP-AC-3, SP-AC-4, SP-AC-5 | Tracked by reason | Separates a busy calendar (no free fit, expected) from a broken connection (error, timeout, invalid token, which should be zero) |
| Calendar connection uptime | ADR 0023 | No interruption over a two-week course | Proves Composio's managed grant does not lapse. An interruption around day 7 means it is subject to Google's Testing-status expiry, which Composio does not document (amended 2026-11-25) |
| Snooze rate | SE-AC-8 | Under 20% of check-ins | Frequent snoozing means the window or the fixed slot is wrong for the learner |
| Re-check move rate | SP-AC-15 | Tracked | The share of check-ins the fire-time re-check moved. High means picks a day ahead go stale often, which would argue for picking on the day |

## 4. Guardrails

| Guardrail | Value | Source |
| :---- | :---- | :---- |
| Picks inside quiet hours | **Zero** | SP-AC-6 |
| Composio account response or token field in a log, telemetry property or dump | **Zero** | SP-AC-10 (v2) |
| Composio tools called other than the free and busy query | **Zero** | SP-AC-11 (v2, replacing the freebusy-only scope guardrail, which ADR 0023 retired) |
| Reconnect messages beyond one per connection failure | **Zero** | SP-AC-5 |
| Check-ins delayed by a calendar call | **Zero** | SP-AC-4 and the 5 second timeout |

## 5. Event Taxonomy

Six events (`calendars_chosen` added 2026-11-25). **No property carries an event title, attendee, description or
time range from the calendar.**

| Event | Properties | Fires at |
| :---- | :---- | :---- |
| `slot_picked` | `course_id`, `purpose` (`first`, `next`, `resume`, `snooze` or `recheck`), `source` (`calendar` or `fixed`), `fallback_reason` (`none`, `not_connected`, `no_free_fit`, `error`, `timeout` or `connection_invalid`, renamed from `token_invalid` in v2), `moved`, `deferred_days` (since 2026-11-25) | When the slot picker returns a time. `moved` is true only for a fire-time re-check that moved the check-in. `deferred_days` is how many days C1 moved a next check-in to a less busy day, 0 otherwise |
| `calendar_call_failed` | `error_class`, `latency_ms` | On a calendar error or timeout |
| `calendar_connected` | `provider` (`composio`) | When the worker records an `ACTIVE` Composio connection (v2; `user_type` retired with ADR 0015's OAuth app) |
| `calendar_disconnected` | `reason` (`dashboard`, `revoked` or `migrated`) | On a dashboard disconnect, a revoked or expired connection, or a v1 token dropped by migration 0006 (v2) |
| `calendar_reconnect_requested` | `reason` | When the one reconnect message is queued |
| `calendars_chosen` | `count`, `primary_included` | When the worker applies the learner's choice of busy calendars (C2, added 2026-11-25). Never an id or name |

## 6. Unit Economics

| Measure | Definition | Target | Ceiling |
| :---- | :---- | :---- | :---- |
| Calendar calls per study day | Composio free and busy tool calls | 2: the pick, plus the fire-time re-check (S1, a Must since 2026-11-21). 3 when C1 looks across candidate days before the pick (one call for all of them, added 2026-11-25) | Composio's free plan, 20,000 managed-app calls a month, far above this (v2) |
| Model cost | Model spend attributable to slot picking | **Zero**. Slot choice is a pure function | None |

## 7. Review Checkpoint

Shared with the session engine: **seven days after the first course's
approved end date, or 45 days after ship, whichever is first.**

The review answers:

1. Were calendar-picked check-ins started within 3 hours at least as often as
   fixed-slot ones? If not, is the calendar worth keeping?
2. Did the connection survive the whole course?
3. What share of fallbacks were a busy calendar, and what share a fault?
4. Added 2026-11-25: how often did C1 move a check-in (`deferred_days` above 0), and were moved check-ins started within 3 hours at least as often as the rest? Parameter 62 is off by default (user, 2026-11-25), so this applies only if it was turned on; if moved check-ins were not started more often, turn it off again.

## 8. Instrumentation Gate

The same PostHog gate as every earlier plan. Each pick's source and reason can
also be recorded on the session record, so the north star is computable from
Postgres with delivery times from the outbox.
