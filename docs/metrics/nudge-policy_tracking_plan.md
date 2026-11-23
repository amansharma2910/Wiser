---
type: tracking_plan
feature: nudge-policy
status: draft
review_due: null
linear_issue: null
created: 2026-11-24
updated: 2026-11-24
---

# Tracking Plan: Nudge Policy

## 1. Objective Anchor

docs/plans/implementation_plan_nudge-policy_1.md exists to protect **course
completion** (at least 70 percent of planned sessions completed by the
approved end date, owned by docs/metrics/session-engine_tracking_plan.md)
from its most damaging failure: a check-in or a half-finished session that
stops the course silently. Nudges do not move completion on their own; they
move the learner back to the session, and completion follows.

Rejected as vanity: **nudges sent**, which counts what Wiser does and would
rise if nudges got worse; **reply rate to nudges**, because a reply that is
not progress (chatter, a command) is not what the nudge is for.

## 2. North Star

**Stall recovery rate**, decided by the user on 2026-11-24:

> stalls that end in progress before the end of their day 3, divided by all
> stalls that ended

| Term | Definition |
| :---- | :---- |
| Stall | A cadence whose nudge 1 fell due, whether sent or dropped (ADR 0018). A session answered within 2 hours of its anchor never becomes a stall, so the measure counts only the cases nudges exist for |
| Recovered | The stall ended with progress: a ready reply, an answer or `/skip` (plan M1) |
| Not recovered | The stall ended in a `missed` pause |
| Excluded | Stalls ended by a learner or spend pause, `/endcourse`, or course completion. They are reported as counts, never folded into either side |

Target: **at least 60 percent**, provisional. Nothing has measured this
before, so the target is a starting line for the first review, not a
calibrated value.

Reported alongside: recovery **by the level of the last nudge sent** before
progress. If almost all recovery happens after nudge 1, nudges 2 and 3 are
candidates for Phase 6 experiments.

## 3. Leading Indicators

| Indicator | Traces to | Target | Why it leads |
| :---- | :---- | :---- | :---- |
| Hours from nudge to progress | Recovery | Median under 3 hours after nudge 1 | A nudge that works should work the same evening. Long gaps mean the nudge was read late or ignored |
| Nudge 1 drop rate | Recovery | Under 20% of stalls | A dropped nudge 1 leaves a stall with two nudges. A high rate means check-ins land too late for parameter 38 |
| Stalled mid-quiz share | Completion | Tracked, no target | The share of stalls that began after the session started. The user chose to nudge these; this shows how often it matters |
| Model line fallback rate | Copy quality | Under 5% outside spend degrades | A rising rate means the gateway or the prompt is failing, and nudges are going out as bare templates |

## 4. Guardrails

| Guardrail | Value | Source |
| :---- | :---- | :---- |
| Nudges sent inside quiet hours | **Zero** | NP-AC-7 |
| Nudges sent after recorded progress | **Zero** | NP-AC-3, NP-AC-13 |
| Nudges sent while paused, snoozed, completed or abandoned | **Zero** | NP-AC-9 |
| Duplicate nudges or pauses after a crash | **Zero** | NP-AC-11 |
| Courses paused for spend by a nudge | **Zero** | P4-AC-4 |
| `/pause` or `/endcourse` within 2 hours of a nudge | **Tracked, every case read at review** | The one signal that a nudge felt hostile. No target until a course has run |

## 5. Event Taxonomy

Five events. **No property carries a message, a topic name or a model
line.** `course_resumed` gains the pause reason `missed` in
docs/metrics/session-engine_tracking_plan.md and is not repeated here.

| Event | Properties | Fires at |
| :---- | :---- | :---- |
| `nudge_sent` | `course_id`, `session_index`, `stall_id`, `policy_id`, `level`, `anchor_kind` (`unstarted` or `stalled`), `model_line_used`, `fallback_reason` | In the nudge owner's send step, when the nudge is queued to the outbox |
| `nudge_dropped` | `course_id`, `session_index`, `stall_id`, `policy_id`, `level`, `reason` (`no_room_before_quiet_hours` or `no_slot`) | In the nudge owner, when the policy's due time cannot be honoured |
| `stall_ended` | `course_id`, `session_index`, `stall_id`, `policy_id`, `outcome` (`progress`, `missed_pause`, `learner_pause`, `spend_pause`, `ended`, `completed`), `nudges_sent`, `last_level`, `hours_to_outcome` | Once per stall: in the session engine's progress write through the `wiser.nudge` scheduling function, or in the pause or ending commit. The north star is computed from this event |
| `course_paused_for_missed` | `course_id`, `session_index`, `policy_id`, `nudges_sent` | In the commit that applies the `missed` pause |
| `nudge_guard_exited` | `course_id`, `reason` (`progress`, `paused`, `snoozed`, `closed`) | When a `nudge` timer fires and the guard exits without effect. Expected and frequent; its absence after progress would mean the guard is not running |

`stall_id` is the id of the stall's first nudge timer, so every event of one
stall joins without a separate table.

## 6. Unit Economics

| Measure | Definition | Target | Ceiling |
| :---- | :---- | :---- | :---- |
| Cost per nudge | Run-scope spend on the `nudge_line` slot per sent nudge | About **0.001 USD** (about 300 tokens in, 40 out, at the ADR 0012 prices) | None per call. Counts toward the 3 USD run ceiling |
| Nudge cost per course | Total `nudge_line` spend | Under **0.02 USD** | Same |
| Model calls per stall | `nudge_line` calls per stall | At most 3 | Enforced by the policy |

## 7. Review Checkpoint

**Shared by the three Phase 4 plans, decided by the user on 2026-11-24:
seven days after the first approved end date of the first course run with
Phase 4, or 45 days after ship, whichever is first.** release-mode sets
`review_due` at ship time. The anchor is the course's `first_end_date`, so a
re-plan cannot move the review.

The review answers:

1. What was the stall recovery rate, and at which level did recovery happen?
2. How many stalls ended in a `missed` pause, and did `/resume` bring the
   course back?
3. Did any guardrail fire? Read every `/pause` or `/endcourse` that followed
   a nudge within 2 hours.
4. Is the 60 percent target right, and is a second policy worth an
   experiment in Phase 6?

## 8. Instrumentation Gate

Held at `draft` on the gate shared with every earlier plan: a PostHog project
in the US region must exist and at least one event must have been received.
The `nudges` table holds every nudge and drop, so the north star and the
guardrails can be computed from Postgres in the meantime.
