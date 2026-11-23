---
type: tracking_plan
feature: session-engine
status: draft
review_due: null
linear_issue: null
created: 2026-11-21
updated: 2026-11-24
---

# Tracking Plan: Session Engine

## 1. Objective Anchor

The plan's stated objective is to move the two business metrics for the first
time. This plan owns the first of them: **at least 70 percent of planned
sessions completed by the approved end date** (PRD decision 5, lowered from 80
percent on 2026-11-17). docs/metrics/quiz-engine_tracking_plan.md owns the
second.

**Amended 2026-11-24 for Phase 4.** "The approved end date" now means the end
date of the latest approved syllabus version, which an approved re-plan can
move by at most 3 days in total from the first approval (ADR 0019,
docs/plans/implementation_plan_weekly-replan_2.md M12, ADR 0006
parameter 41). Decided by the user on 2026-11-24.

Phases 1 and 2 could not move either objective, and the roadmap has recorded
both as Not Started for that reason. This is the first plan whose north star
is a business objective rather than a proxy for one.

Three things were rejected as vanity. **Messages exchanged per session**
rewards a chattier agent. **Check-ins sent** counts what Wiser does, not what
the learner does. **Session length** reads as engagement, but a long session
is as likely to mean confusion as interest.

## 2. North Star

**Course completion rate**, computed per course:

> sessions completed on or before the effective end date, divided by planned
> sessions

| Term | Definition |
| :---- | :---- |
| Planned sessions | The course's estimated study days in the latest approved syllabus version. Fixed between approvals; an approved re-plan can change it (amended 2026-11-24, ADR 0019) |
| Completed | A session closed as completed. A skipped session is not completed |
| Effective end date | The latest approved end date, plus the number of days the course spent paused for spend (ADR 0012). Learner pauses and `missed` pauses (ADR 0018) do not extend it. Decided in metrics-mode on 2026-11-21: a spend pause is the system's fault and must not count against the learner. Amended 2026-11-24: the base is the latest approved end date, not the first |
| First-approval values | `first_end_date` and `first_estimated_days`, written at the first approval and never changed (ADR 0019). They are the baseline for reporting completion against the original plan. Added 2026-11-24 |
| Abandoned course | A course ended with `/endcourse` (session-engine v2 M18) stays in the measure. Its planned sessions are unchanged and every session not completed by the ending counts as not completed. Decided on 2026-11-21 when `/endcourse` was added: excluding abandoned courses would hide the outcome the north star exists to catch |

Target: **at least 70 percent.**

Reported alongside, never instead: **eventual completion**, sessions completed
whenever they finished, divided by planned sessions. The gap between the two
is the cost of slippage, which open-until-answered makes possible.

Also reported alongside from 2026-11-24: **completion against the first
approval**, sessions completed by the first end date plus spend pause days,
divided by the first planned count. The gap between it and the north star is
how much approved re-plans moved the target, bounded by the 3-day cap.

This is a ratio rather than the binary verdict Phases 1 and 2 chose, because
the PRD states it as one. The denominator is small (about 14), so one session
moves it by about 7 points. The review reads it alongside the breakdown in
section 3 rather than as a bare number.

## 3. Leading Indicators

| Indicator | Traces to | Target | Why it leads |
| :---- | :---- | :---- | :---- |
| Same-day start rate | Completion | At least 70% of check-ins started within 3 hours of delivery | A check-in that waits past the evening is a session that slides. Owned jointly with the slot picker, which reports it by slot source |
| Slip days per course | Completion, M8 | Median 0 by the approved end date | Each slip day moves the projected end date past the approved one, and every session after the approved end date is lost to the north star. From 2026-11-24 "approved" is the latest approved end date; slip absorbed by a re-plan is visible as the gap to completion against the first approval |
| Skip rate | Completion | Under 15% of sessions | Skips count as not completed. A rising skip rate means topics or lessons are not landing |
| Abandoned-open sessions | The open-until-answered trade-off (plan section 9) | Zero sessions open for more than 48 hours | With no nudges until Phase 4, an unanswered check-in stops the course silently. This indicator is how the review learns whether that trade-off bit. Once Phase 4 ships, a session without progress for three days pauses the course with reason `missed` (ADR 0018), so this reads alongside `missed` pauses |
| Missed rate | Completion, and Phase 4's nudge policy | Tracked, no target until Phase 4 | The share of sessions whose `missed` flag is true (session-engine v2 M19). Phase 4 sets its nudge thresholds from this history |

## 4. Guardrails

| Guardrail | Value | Source |
| :---- | :---- | :---- |
| Non-exempt messages sent inside quiet hours | **Zero** | SE-AC-16, inherited from Phase 1 and narrowed only by ADR 0014 |
| Duplicate lessons, questions or feedback after a crash | **Zero** | SE-AC-5 |
| Courses ended without a confirmation reply | **Zero** | SE-AC-26 |
| Slash commands stored as answers | **Zero** | SE-AC-11 |
| Course or session state cleared by a reply | **Zero** | SE-AC-12, written against the restates-concept-wipes-intake defect |
| Events with no owner | **Zero** | SE-AC-10, ADR 0011 |
| Runs exceeding the step budget | **Zero** | SE-AC-14 |
| Session calls charged to the planning scope | **Zero** | SE-AC-15, ADR 0012 |

## 5. Event Taxonomy

Fifteen events, two of them existing Phase 2 events that gain one property each. `course_abandoned` and the `missed` property were added on 2026-11-21 with session-engine v2. **No property carries a lesson, a question, an answer, a
learner message or a URL.** The scrub list is the backstop, not the control.

| Event | Properties | Fires at |
| :---- | :---- | :---- |
| `checkin_sent` | `course_id`, `session_index`, `planned_date`, `slot_source` | When the check-in is queued to the outbox. Delivery time comes from Phase 1's `message_sent` |
| `checkin_held` | `course_id`, `session_index`, `open_session_index` | When a check-in timer fires while a session is open (M7) |
| `checkin_snoozed` | `course_id`, `session_index`, `moved_to` (`today` or `next_study_day`) | On `/later` |
| `session_started` | `course_id`, `session_index`, `start_latency_s`, `missed` | On the ready reply. `start_latency_s` is measured from check-in delivery, and same-day start rate is read from it |
| `lesson_sent` | `course_id`, `session_index`, `grounded`, `extract_truncated` | When the lesson is queued |
| `session_completed` | `course_id`, `session_index`, `planned_date`, `completed_date`, `slip_days`, `questions_answered`, `reviews_answered`, `missed` | In the commit that closes the session as completed. The north star is computed from this event |
| `session_skipped` | `course_id`, `session_index`, `planned_date`, `at_step`, `missed` | On `/skip` |
| `course_paused_by_learner` | `course_id`, `session_open` | On `/pause` |
| `course_paused_for_budget` | `course_id`, `step`, `budget` (`planning` or `run`) | Existing Phase 2 event, gaining the `budget` property. Emitted on a run budget breach |
| `course_resumed` | `course_id`, `paused_s`, `pause_reason` (`learner`, `spend` or `missed`) | Existing Phase 2 event, gaining `pause_reason`. Spend pause days for the effective end date are summed from it. `missed` added 2026-11-24 (ADR 0018); it earns no credit. The event for the `missed` pause itself belongs to the nudge-policy tracking plan, not yet written |
| `course_completed` | `course_id`, `planned_sessions`, `completed_by_end_date`, `completed_eventually`, `skipped`, `effective_end_date`, `approved_end_date`, `first_end_date`, `first_planned_sessions`, `replans_applied` | Once, in the commit that marks the course completed. `planned_sessions` and `approved_end_date` are the latest approved values; the three properties after them were added 2026-11-24 (ADR 0019) |
| `course_abandoned` | `course_id`, `planned_sessions`, `completed`, `skipped`, `last_session_index`, `session_open`, `first_planned_sessions` | Once, in the commit that marks the course abandoned after `/endcourse` is confirmed. The north star reads it for abandoned courses |
| `command_received` | `command`, `state` (`question_open`, `checkin_pending`, `idle` or `paused`) | When the router matches a slash command, `/endcourse` included. Never fires for free text. Declined end requests are counted from `/endcourse` commands without a matching `course_abandoned` |
| `freeform_question_answered` | `course_id`, `grounded` | When the answer is queued |
| `quiet_hours_exempted` | `inbound_age_s` | When a reply is flagged exempt at queue time (ADR 0014) |

A routing error is logged and alerted, not emitted as an event: it is a
defect signal, and the guardrail reads it from the log.

## 6. Unit Economics

| Measure | Definition | Target | Ceiling |
| :---- | :---- | :---- | :---- |
| Cost per session | Run-scope spend between `session_started` and `session_completed` or `session_skipped` | Median under **0.14 USD** uncached, under **0.08 USD** with the extract cached | None per session. Counts toward the run ceiling |
| Running cost per course | Total run-scope spend | Under **1.90 USD** | **3.00 USD**, enforced (ADR 0012, ADR 0006 parameter 23) |
| Model calls per session | Count of `model_call_completed` with the run scope, per session | About 6 to 8 | None |
| Lesson input tokens | Tokens in on the lesson call | Tracked, to confirm the extract dominates and caching pays | None |

Phase 4 calls (nudge lines, intent classifiers, re-plans and source
verification) also run on the run scope from 2026-11-24 (ADR 0012
amendment), estimated at 0.05 to 0.15 USD per two-week course. They are not
in the per-session figure above; the Phase 4 tracking plans will measure them.

The per-session estimate in ADR 0012 is reasoned, not measured. The first real
figure comes from manual test 18 step 18, and the review compares it here.

## 7. Review Checkpoint

**Seven days after the first course's approved end date, or 45 days after
ship, whichever is first.** release-mode sets `review_due` at ship time. The
grace week lets late sessions land; the 45 day cap stops the review waiting
forever on a course that stalled with a session open. Clarified 2026-11-24:
the anchor is the first course's **first** approved end date, which is known
when `review_due` is set and never moves. A re-plan can move the latest end
date by at most 3 days, which the grace week still covers.

The review answers:

1. Did the first course reach 70 percent completion by its effective end
   date? What was eventual completion, and how much did slippage cost? If a
   re-plan was applied, what was completion against the first approval?
2. Did the open-until-answered trade-off bite? Count sessions open for more
   than 48 hours, and report the missed rate.
3. Was any course ended with `/endcourse`? If so, at which session, and
   what did its completion rate read?
4. Was the measured cost per session inside ADR 0012's estimate? If not,
   amend the ADR.
5. Did any guardrail fire?

## 8. Instrumentation Gate

Held at `draft` on the gate shared with every earlier plan: a PostHog project
in the US region must exist and at least one event must have been received.

Every number above is computable from Postgres in the meantime. Session
records carry planned and completed dates, outcomes and pause history, and
the spend ledger carries the run scope. PostHog is a derived copy per ADR
0004.
