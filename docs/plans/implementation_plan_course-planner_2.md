---
type: implementation_plan
feature: course-planner
version: 2
status: draft
unplanned: false
linear_issue: null
created: 2026-11-21
updated: 2026-11-21
---

# Implementation Plan: Course Planner, v2 (active days per week)

Supersedes docs/plans/implementation_plan_course-planner_1.md. This version is
a delta: every section of v1, including its chosen approach (section 11) and
QA (section 12), stands unchanged except where this file amends or adds to it.
Requirement IDs continue v1's numbering.

## 1. Problem Statement

The planner assumes every learner studies every day. It treats the model's
estimated length in days as calendar days: the end date is the start date plus
that many days, topics start on consecutive days, and the three-week warning
divides the day count by seven.

A learner who studies only on weekdays therefore receives a syllabus whose end
date is about 30% too early, and a course that will take them more than three
weeks on the calendar can pass the length check without a warning. Nothing in
intake asks or listens for this. When a learner volunteers it, it is dropped:
on 2026-11-21 a learner answered the minutes question with "1 hour a day. No
days off" and only the minutes were kept.

A related gap: the minutes fix (docs/fixes/fix_plan_minutes-natural-language.md)
refuses a weekly total such as "5 hours a week", because converting it to a
daily figure needs the number of days the learner studies.

## 2. Business Objective and End Goal

A syllabus the learner can trust on first read. The timeline they approve
should match the calendar they will live through, and what they tell the agent
about their schedule should visibly shape the plan rather than vanish.

End goal for this version: active days per week is captured without adding an
intake step, stored on the course, shown back to the learner, and used for
every calendar date and the length check. It is also the input the Phase 3
check-in scheduler will need, so it is captured once now rather than
retrofitted.

## 3. Users and UX

The single learner, over Telegram, during intake. No new question is asked.

- A learner who says nothing about days is treated as studying every day, and
  sees exactly what v1 shows today.
- A learner who mentions it in any intake reply ("1 hour a day, weekdays
  only", "3 days a week", "no days off") has it picked up silently.
- The syllabus summary and the course markdown state it alongside the daily
  time, for example "5 days a week, about 60 minutes a day", so the learner
  can see why the end date is where it is and correct it with `/revise` before
  approving.
- A weekly total in the minutes answer is understood: "5 hours a week,
  weekdays" becomes 60 minutes a day over 5 days.

## 4. Functional Requirements

### Must

| ID | Requirement |
| :---- | :---- |
| M17 | Active days per week is captured from intake replies without a dedicated question. It is a count from 1 to 7. "Weekdays" means 5, "weekends" means 2, and "no days off", "every day" and "daily" mean 7. It is set only when the learner states a count or one of these phrases; otherwise it is 7. If the learner states it more than once during intake, the latest statement wins. |
| M18 | A weekly total in the minutes answer is converted to a daily figure by dividing by active days per week (7 when none was stated), rounded to the nearest minute with halves rounded up, and then held to the existing 5 to 240 bounds. This replaces the minutes fix's rule that a weekly total is refused. |
| M19 | Calendar length is derived from the estimate: calendar days = estimated study days x 7 / active days per week, rounded up. At 7 days a week it equals the estimate, so v1 behaviour is unchanged for every learner who does not state otherwise. |

### Amended from v1

| ID | Amendment |
| :---- | :---- |
| M2 | The course record also holds active days per week. Courses created before this version read as 7. |
| M3 | Clarified on 2026-11-21, when the user resolved the conflict with Phase 3 (ADR 0011 amendment): a topic's `scheduled_day` stays a study-day index, the first study day of the topic, spread across the estimated study days. Calendar dates are derived from it for display, using the calendar length from M19, and are never stored as the topic's position, because the Phase 3 schedule slides. No specific weekdays are implied: with only a count stored, the plan does not claim which days of the week are study days. As first written, the position was a calendar day. |
| M4 | The course markdown states active days per week next to the daily time. |
| M5 | The length check measures calendar time from M19, not study days. The three-week threshold and the narrow, split and proceed paths are unchanged. The same estimate can therefore warn at 5 days a week and not at 7, which is intended: the warning is about how long the learner will be at it. |
| M6 | The syllabus summary states active days per week next to the daily time, and its end date and weeks figure come from M19. |
| M15 | Telemetry records that active days was captured, by field name and whether it was stated or defaulted, never the learner's wording. The taxonomy change is owned by metrics-mode. |

### Should

None added.

### Could

None added.

### Won't (this version)

Specific weekdays (Monday, Wednesday and Friday). Changing active days after
approval. Using active days for check-in or nudge timing, which belongs to the
Phase 3 slot picker and the Phase 4 nudge policy, both of which will read the
stored value. Telling the estimate prompt about active days, so the model
sizes in study sessions (considered and declined for this version: the
estimate prompt is untuned and one more input makes its quality harder to
judge).

## 5. Non-Functional Requirements

- No added model calls per course setup in the common case. Active days is
  read by the minutes call that already runs on every setup; whether
  detection in other replies needs anything more is open question 1.
- No change to any v1 guarantee: the step budget, retry safety, exactly-once
  persistence, and both stores agreeing on every shared fact (which now
  includes active days).
- The calendar arithmetic in M19 and M3 is pure and unit-testable, like the
  rest of `planner/state.py`, never asked of a model.
- Courses that already exist keep their dates. The schema change has a
  default of 7, so no backfill is needed and nothing existing moves.

## 6. Inputs and Outputs

Changes to v1 section 6 only.

| Direction | Item | Source or destination |
| :---- | :---- | :---- |
| In | Active days per week, inside any intake reply | Event inbox, from Phase 1 |
| In | Model completion: minutes reading, now also returning active days if stated | Model gateway |
| Out | Active days per week on the planner record and the course record | Postgres |
| Out | Active days per week in the syllabus summary and the course markdown | Outbox, filesystem |

## 7. Success Criteria

Each item is a test that must pass, in addition to v1's eleven.

1. "1 hour a day. No days off" stores 60 minutes and 7 active days.
2. "1 hour a day, weekdays only" stores 60 minutes and 5 active days, and a
   14 study day estimate produces a 20 calendar day course: an end date 19
   days after the start date, topic start days stored as study-day indexes
   across the 14 study days and displayed as dates across 20 calendar days
   (M3 as clarified on 2026-11-21), and a summary stating "5 days a week".
3. A learner who never mentions days gets 7, and the end date, topic schedule
   and length warning are identical to v1 for the same estimate.
4. "5 hours a week, weekdays" stores 60 minutes and 5 days. "5 hours a week"
   with no days stores 43 minutes and 7 days.
5. A 16 study day estimate at 5 days a week (23 calendar days) produces the
   three-week warning. At 7 days a week it does not.
6. Active days stated in a reply to an earlier question (for example the goal)
   is kept when the minutes answer does not mention it, and a later statement
   overrides an earlier one.
7. The course row and the course markdown agree on active days.
8. A course created before the migration reads as 7 active days, and its dates
   do not change.

## 8. Failure Handling and Fallbacks

| Failure | Behaviour |
| :---- | :---- |
| Active days stated out of range ("8 days a week", "0 days") | Ignored, and the current value (7 unless stated earlier) is kept. No re-ask, because no question was asked. Assumption, see open question 2. |
| Vague wording ("most days", "a few times a week") | Not a stated count, so the default stands. The learner sees "7 days a week" in the summary and can `/revise`. |
| The minutes reading fails | Unchanged from the minutes fix: the minutes question is asked again and nothing is stored, active days included. |
| A weekly total with no daily figure and no stated days | Divided by 7, per M18, and still held to 5 to 240. |

## 9. Non-Goals

- Choosing or storing specific weekdays.
- A dedicated intake question or confirmation message for active days.
- Changing active days once a course is approved.
- Calendar integration, check-in timing and nudge behaviour on off days.
- Re-estimating the course in study sessions inside the model.
- Re-dating courses created before this version.

## 10. Open Questions

1. **Detection outside the minutes reply.** Concept, level and goal replies of
   80 characters or fewer skip the model today (v1 deviation 4), so "weekdays
   only" inside a short goal reply would be missed. Options include a cheap
   keyword prefilter that sends such a reply to the model, or extending the
   short-reply rule. Architecture-mode decides, keeping the no-added-calls
   requirement for the common case.
2. **Out-of-range counts.** Ignoring "8 days a week" silently is the current
   assumption. The alternative is a one-line correction. Revisit only if
   manual testing shows learners say this.
3. **What `estimated_days` means.** The estimate prompt currently asks the
   model for "calendar days", which was equivalent to study days only because
   every learner studied daily. Under M19 the model's figure is study days and
   the calendar is derived. Architecture-mode decides whether the prompt
   wording, the `courses.estimated_days` column and the copy are renamed or
   reinterpreted, and records it.
4. **Ship sequencing. Resolved 2026-11-21:** course-planner, and with it
   Phase 2, ships with v2. The user chose this over shipping v1 first with
   active days as a follow-up, accepting a later ship date in exchange for
   one release with honest timelines.
