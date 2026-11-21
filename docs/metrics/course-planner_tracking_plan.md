---
type: tracking_plan
feature: course-planner
status: draft
review_due: null
linear_issue: null
created: 2026-11-20
updated: 2026-11-20
---

# Tracking Plan: Course Planner

## 1. Objective Anchor

The plan's stated objective is "a user can turn a concept into an approved course that the Phase 3 session engine can run."

This is the first feature in Wiser with user-facing value, and it is still one step short of the PRD's business objectives. Course completion at 70 percent and a positive quiz trend need a course that actually runs, which is milestone M3. They stay Not Started in the roadmap after Phase 2 ships, and that remains the correct reading rather than a gap.

What this plan measures is whether the thing handed to Phase 3 is worth running. A course that was approved but has three unsourced topics, cost 1.80 USD and took six revisions is technically a success and practically a warning.

Three things were rejected as vanity. **Courses created** is a count of one user's decisions, not a measure of quality. **Messages exchanged during intake** rewards a chattier agent. **Time to syllabus in isolation** is dominated by how many topics were researched, so it reads as a performance metric while actually measuring course size.

## 2. North Star

**Usable-course rate.** The proportion of planned courses that are usable, where usable is a single verdict per course rather than a percentage.

A course is usable when all of the following hold:

| Condition | Source |
| :---- | :---- |
| It was approved | `syllabus_approved` exists for it |
| Every topic has verified material, or the gap was named to the user | Grounded-topic rate at 100%, or each `topic_left_unsourced` appeared in the presented syllabus |
| It planned inside the cost target | Course spend under 1.00 USD |
| No step failed unrecovered | Zero `planner_step_failed` without a later success for the same step |
| No run exceeded the step budget | Every `runs.duration_ms` for the course under 120000 |
| The two stores agree | The markdown file and the Postgres spine match on every shared fact |

Target: **100%.**

This mirrors the clean-day verdict Phase 1 chose, and for the same reason. At one user planning a handful of courses, any ratio with a denominator in the low tens swings by tens of points on a single bad case, so a per-unit binary verdict that names its breached condition is more honest and more actionable than a percentage. A failing course names which of the six conditions broke.

Approval alone was rejected as the north star: a user who approves a thin syllabus because revising is tedious would show as a success, which is the opposite of what this metric is for.

## 3. Leading Indicators

| Indicator | Traces to | Target | Why it leads |
| :---- | :---- | :---- | :---- |
| First-pass approval rate | Syllabus quality | Above 50% | The clearest read on whether the planner's output is good enough to accept as written. A fall means prompts or research quality drifted, and it moves before the usable-course rate does |
| Revisions before approval | CP-AC-7, the cap of 3 | Median 0 or 1 | A median at 2 means the cap is close to binding and the first draft is routinely missing something |
| Intake completion rate | CP-AC-1 | Above 90% | Conversations abandoned mid-intake mean the questions are too many or too unclear. Every abandonment is a course that never existed to measure |
| Median step handoff gap | CP-AC-10, ADR 0007 | Under 10 seconds | The latency argument that chose continuation events over timers. A median near 30 seconds means handoff silently fell back to the scheduler tick, and the architecture's main claim stopped being true |

## 4. Guardrails

| Guardrail | Value | Why it is hard |
| :---- | :---- | :---- |
| Courses created without approval | **Zero** | CP-AC-5 and the approval gate. A course that exists without approval means the gate the whole phase is built around was bypassed |
| Ambiguous replies treated as approval | **Zero** | CP-AC-6. A guessed approval is worse than an extra question |
| Duplicate courses or duplicate syllabus messages after a crash | **Zero** | CP-AC-11 |
| Postgres and markdown disagreements | **Zero** | CP-AC-5 and ADR 0010 |
| Active courses above one | **Zero** | CP-AC-14 and PRD section 1 |
| Messages sent inside quiet hours | **Zero** | CP-AC-15, inherited unchanged from Phase 1 |
| Runs exceeding the step budget | **Zero** | CP-AC-8. One breach means the advisory lock was held longer than the design permits |

## 5. Event Taxonomy

Fourteen events. **No property carries the concept, the goal, the syllabus or any message text.** Intake fields are recorded by name, never by value, which is PRD 7.1 and the scrub list working together rather than relying on either alone.

| Event | Properties | Fires at |
| :---- | :---- | :---- |
| `intake_started` | `trigger` (`command` or `classified`) | On the first run that opens a setup conversation |
| `intake_field_captured` | `field`, `turn_index`, `stated` (active days only) | After a field is validated and persisted. The value is never a property. Since course-planner v2 (2026-11-21), `field` can be `active_days`: emitted with `stated` true when a reply states a count, or once with `stated` false when intake completes without one |
| `intake_abandoned` | `fields_captured`, `reason` (`user` or `expiry`) | On explicit cancellation or on expiry |
| `length_estimate_produced` | `estimated_weeks`, `over_threshold` | After the estimate step, before anything is presented |
| `length_warning_path_taken` | `path` (`narrow`, `split` or `proceed`) | When the user's choice is resolved. The only way to learn whether the three-week positioning is accepted or routinely overridden |
| `syllabus_presented` | `version`, `topic_count`, `subtopic_count`, `sourced_topic_count`, `unsourced_topic_count` | When the syllabus is queued to the outbox, not when it is delivered, so quiet hours do not distort the timeline |
| `reply_classified` | `intent`, `confidence_band`, `via` (`command` or `model`) | After classification, before acting on it |
| `syllabus_revision_requested` | `version`, `within_cap` | On a revision request, including the one that is refused |
| `syllabus_approved` | `version`, `revisions_before_approval`, `elapsed_s_from_intake_start` | On approval, before the course is committed |
| `course_created` | `course_id`, `topic_count`, `subtopic_count`, `planned_weeks`, `over_three_weeks_ack` | Inside the commit that creates the course |
| `course_paused_for_budget` | `course_id`, `step` | When a gateway ceiling refusal pauses the course |
| `course_resumed` | `course_id`, `paused_s` | On an explicit resume |
| `planner_step_completed` | `step`, `duration_ms`, `handoff_gap_s` | At the end of each step. `handoff_gap_s` is the gap since the previous step committed, and is what CP-AC-10 is read from |
| `planner_step_failed` | `step`, `error_class`, `attempt` | On a step failure, including vendor failures the handler absorbed |

`draft_reminder_sent` and `draft_expired` are deliberately omitted. CP-AC-17 is the one advisory criterion in this phase, and an event whose only consumer is an advisory criterion is not worth a line in the taxonomy. If the reminder behaviour becomes contentious, add them then.

## 6. Unit Economics

| Measure | Definition | Target | Ceiling |
| :---- | :---- | :---- | :---- |
| Cost per planned course | Full course scope, intake through approval | Median under **1.00 USD** | **2.00 USD**, enforced |
| Cost per revision | Between one `syllabus_presented` and the next | Tracked | Counts toward the course ceiling |
| Time to syllabus | `intake_started` to first `syllabus_presented` | Under 10 minutes | None |
| Planning steps per course | Count of `planner_step_completed` | Tracked | None |
| Scheduling overhead per course | Sum of `handoff_gap_s` | Under 60 seconds | None |

The last row is the one that holds ADR 0007 to account. A six step plan chained by timers would have accumulated roughly 200 seconds of pure scheduling latency, and the continuation event was chosen to make that number small. If the sum is not small, the decision did not deliver what it was chosen for, and that is worth knowing from the first course rather than from a vague sense that planning feels slow.

## 7. Review Checkpoint

**The third planned course, or 30 days after ship, whichever is first.** release-mode sets `review_due` at ship time.

The review answers four questions:

1. Is the usable-course rate at 100%, and if not, which of the six conditions broke?
2. Is the first-pass approval rate above 50%, which is the only quality signal this phase collects, since a CI quality gate was deliberately declined?
3. Did the three-week warning ever fire in real use, and which path was taken? A positioning that is always overridden is a positioning that is not working.
4. Is the median step handoff under 10 seconds?

## 8. Instrumentation Gate

Held at `draft` on the same gate as the other two Phase 2 plans. A PostHog project in the US region must exist and at least one event must have been received here. Instrumented means arriving somewhere readable, not merely emitted.

Every number above is computable from Postgres in the meantime, because the planner state, the syllabus versions, the course rows and the `runs` durations all live there. PostHog is a derived copy per ADR 0004, and Postgres stays the system of record per ADR 0001.
