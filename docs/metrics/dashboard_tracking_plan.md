---
type: tracking_plan
feature: dashboard
status: draft
review_due: null
linear_issue: null
created: 2026-11-25
updated: 2026-11-25
---

# Tracking Plan: Dashboard

Every choice in this plan is a metrics-mode recommendation, accepted by the
user on 2026-11-25 under a standing delegation ("go ahead with your
recommendations"). Each is open to revision at the review checkpoint.

## 1. Objective Anchor

docs/plans/implementation_plan_dashboard_1.md supports **course completion**
and the **quiz score trend** by making progress visible, and removes the
operator steps between the learner and their own settings and calendar.

The dashboard is an enabling surface, so its north star measures the one
thing it now owns that directly affects completion: keeping check-ins timed
to the learner's real day. With ADR 0023, the dashboard is the only way to
connect, repair or disconnect the calendar, and a lost connection silently
degrades every check-in to the fixed slot.

Rejected as vanity: **page views** and **sessions per week** as a north
star, which measure attention, not outcome. Weekly use is kept as a leading
indicator, because progress no one looks at cannot help.

## 2. North Star

**Calendar-connected study days:**

> study days on which the check-in pick came from a live calendar connection,
> divided by study days since the calendar was first connected in the course

| Term | Definition |
| :---- | :---- |
| Study day | A day with a `slot_picked` event of purpose `first` or `next` |
| From a live connection | `source` = `calendar`, or `source` = `fixed` with `fallback_reason` = `no_free_fit` (the calendar answered; the day was full) |
| Not live | `fallback_reason` of `not_connected`, `connection_invalid`, `error` or `timeout` |

Target: **at least 90 percent**, provisional. Courses where the calendar was
never connected are reported separately and excluded, since the learner chose
the fixed slot.

Reported alongside: the slot-picker plan's same-day start rate by source, so
the review can see whether calendar picks actually help.

## 3. Leading Indicators

| Indicator | Traces to | Target | Why it leads |
| :---- | :---- | :---- | :---- |
| Reconnect turnaround | North star | Under 24 hours from the reconnect message to `calendar_connected` | Every hour disconnected is a fixed-slot pick |
| Weekly progress check | Completion, score trend | The dashboard opened at least once in 70% of study weeks | Visibility only helps if it is looked at |
| Settings refusal rate | Self-service | Under 25% of submissions | A high rate means validation messages are unclear, so the learner gives up on settings |
| Settings apply latency | Self-service | p95 under 10 seconds from submit to applied | The inbox path's pending state must feel immediate |

## 4. Guardrails

| Guardrail | Value | Source |
| :---- | :---- | :---- |
| Sign-ins accepted for any identity other than the configured email | **Zero** | DA-AC-1 |
| Course or settings data served before the Telegram link | **Zero** | DA-AC-4 |
| Link codes accepted after expiry, reuse or lockout | **Zero** | DA-AC-3 |
| Non-exempt messages sent inside quiet hours after a settings change | **Zero**, from the outbox log | DA-AC-7, PRD section 8.2 |
| Duplicate check-ins after a settings change | **Zero** | DA-AC-9 |
| Google tokens or Composio account responses stored or logged | **Zero** | SP-AC-10 (v2) |
| Dashboard API 5XX responses | **Under 1%** of requests | Operational |

## 5. Event Taxonomy

Nine new events, and a tenth, `calendars_chosen`, added 2026-11-25. Two calendar events already exist in the slot-picker plan
(amended for v2 on 2026-11-25) and are reused, not redefined. **No property
carries an email, a token, a link code, a setting's value or any course
content.** Settings changes name fields, never values.

| Event | Properties | Fires at |
| :---- | :---- | :---- |
| `dashboard_signin_checked` | `outcome` (`ok`, `refused`, `invalid_token`, `expired`) | In the API's token check, once per new browser session, not per request |
| `telegram_link_requested` | none | When the worker queues a link code |
| `telegram_link_completed` | `attempts` | When a code is accepted |
| `telegram_link_failed` | `reason` (`wrong`, `expired`, `reused`, `locked`) | When a code is refused |
| `dashboard_view_opened` | `view` (`overview`, `mastery`, `trend`, `history`, `read_list`, `timers`, `nudges`, `past_courses`, `settings`, and `course_log` since 2026-11-25) | When the API serves a view route, at most once per view per hour. The health strip and settings preview (S1, S3) emit nothing, and preview picks never emit `slot_picked` |
| `settings_change_submitted` | `fields`, `outcome` (`accepted` or `refused`), `refusal` (`timezone`, `slot_outside_window`, `window_overlaps_quiet_hours`, or none) | In the API, after validation |
| `settings_change_applied` | `fields`, `apply_latency_ms`, `checkin_repicked`, `held_recomputed`, `timezone_deferred` | In the worker commit that applies the change |
| `calendar_connect_started` | none | When the API returns the Composio redirect |
| `calendar_connect_failed` | `status` (`failed`, `expired`, `inactive`, `revoked`) | When the status poll sees a terminal status |
| `calendar_connected`, `calendar_disconnected`, `calendar_reconnect_requested`, `slot_picked` | as in the slot-picker plan | Reused |
| `calendars_chosen` | `count`, `primary_included` | When the worker applies a choice of busy calendars (slot-picker C2, added 2026-11-25). Never a calendar id or name |

## 6. Unit Economics

| Measure | Definition | Target | Ceiling |
| :---- | :---- | :---- | :---- |
| Model cost | Model spend attributable to the dashboard | **Zero**. No dashboard route calls a model | None |
| Composio calls per month | Free and busy executions | About 60 (2 per study day) | 20,000 managed-app calls on the free plan |
| JWKS fetches | Supabase key fetches | At most one per 10 minutes of use (parameter 57) | Supabase free tier |
| Hosting | Added services | **Zero** new processes; static files in the Caddy image | The existing VPS |

## 7. Review Checkpoint

**Shared by the three Phase 5 plans: seven days after the first approved end
date of the first course run with Phase 5, or 45 days after ship, whichever
is first.** release-mode sets `review_due` at ship time.

The review answers:

1. What share of study days had a live calendar, and why was it lost when it
   was?
2. Did the Composio connection survive the course, confirming the 8-day
   release gate in the field?
3. Was the dashboard looked at weekly, and which views?
4. Were settings refused often, and for which reason?
5. Did any guardrail fire?

## 8. Instrumentation Gate

Held at `draft` on the shared PostHog gate. `settings_changes`,
`telegram_link`, `calendar_connections`, the outbox and the slot picker's
`slot_source` on sessions let every number above be computed from Postgres
in the meantime, except dashboard view counts, which need PostHog.
