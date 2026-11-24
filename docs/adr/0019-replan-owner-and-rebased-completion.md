---
type: adr
id: 0019
status: accepted
supersedes: null
related_feature: weekly-replan
created: 2026-11-24
---

# 0019. The re-plan owner, reinforcement through reviews, and completion re-based on the latest approved plan

## Context

docs/plans/implementation_plan_weekly-replan_2.md requires a weekly summary
and a re-plan proposal, applied only after approval, plus a proposal after a
resume from a `missed` pause. The user decided on 2026-11-24 that completion
is measured against the end date and planned sessions of the latest approved
re-plan.

The survey of 2026-11-24 found that nothing can be re-planned today:

- Session rows are created lazily at each check-in. The remaining schedule
  exists only as `topics.scheduled_day`.
- No write op updates `scheduled_day`, `estimated_days`,
  `estimated_end_date` or `syllabus_version`. `CREATE_COURSE` ignores
  conflicts, and `_COURSE_STATE_COLUMNS` excludes these fields.
- `SUPERSEDE_SYLLABUS_VERSIONS` flips only `presented` rows.
- The course completes at `closed >= estimated_days`.
- There is no review session. Reviews ride inside sessions, capped per
  session by parameter 28.
- Session-engine M8 states the approved end date never changes.

## Options Considered

### A. Reinforce through existing reviews

A re-plan re-times the remaining topics, returns weak topics to the first
Leitner box, and raises the review cap. No new session kind.

### B. Add a review-day session kind

Matches weekly-replan v1 M4 as written, but touches the session machine,
parameter 27's mapping, and the completion count.

## Decision

**Option A**, chosen by the user on 2026-11-24. It narrows weekly-replan
M4, so that plan moves to version 2. The specifics below form part of the
decision.

1. **Owner.** `wiser.replan`, timer kind `replan` (purposes `weekly` and
   `reminder`), continuation owner `replan` (purposes `resumed`, `approve`
   and `generate`).
2. **Weekly clock.** Courses gain `next_weekly_at`, set at approval to 7
   days later. The weekly timer fires at a slot on that day. If the course is
   paused when it fires, it exits. On every resume the session engine queues
   a `resumed` continuation carrying the pause reason and length. The owner
   moves `next_weekly_at` back by the pause length and re-arms the timer.
   For a `missed` resume it also proposes a re-plan (decision 8).
3. **Summary.** Built from Postgres with no model call. A weak topic is one
   in the first Leitner box, or with a majority of wrong or partial answers
   that week. The definition is configuration and can be revisited in
   qa-mode.
4. **Proposal.** One structured call (task slot `replan`), validated before
   anything is shown:
   - The topic set and order are unchanged, and topics already taught are
     untouched. Only the study-day spans of the remaining topics change.
   - The new end date is at most parameter 41 (3 days) later than the first
     approval's end date, in total across every re-plan (decided by the
     user on 2026-11-24).
   - Reinforcement names only topics the summary marked weak.

   A proposal that fails validation is discarded and logged, and the summary
   goes alone.
5. **Proposals table.** `replan_proposals` holds course, trigger (`weekly`
   or `resume`), payload, status (`pending`, `approved`, `replaced`,
   `lapsed`, `discarded`), created time, reminder time and the syllabus
   version applied. A partial unique index allows one pending proposal per
   course. A pending proposal lapses on pause, completion or ending.
6. **Approval.** `/approve` is deterministic. Plain words go to the
   `approval_intent` classifier under ADR 0017 decisions 3 and 5, which
   returns approve, decline or nothing. Decline lapses the proposal.
   Parameter 42 sets the one reminder.
7. **Applying, in one commit.**
   - New write ops update the remaining topics' `scheduled_day`, and the
     course's `estimated_days`, `estimated_end_date` and `syllabus_version`.
   - A syllabus version row is written as approved, and a new op supersedes
     the previously approved row.
   - Weak topics' review state returns to box 1, due at the next session.
   - Courses gain `review_cap`, defaulting to parameter 28. An approved
     re-plan raises it to parameter 47 (3) for the rest of the course.
   - The course file entry is written by marker before the commit
     (ADR 0010).
   - An open session is not altered.
8. **Resume re-plan and merge.** A `missed` resume proposes a re-plan fitted
   to the remaining days. If `next_weekly_at` is within parameter 43
   (2 days), that week's message carries the summary only. No re-plan is
   proposed with fewer than parameter 44 (3) study days left.
9. **Completion re-based.** Courses gain `first_estimated_days` and
   `first_end_date`, written at approval and never changed. Completion uses
   the current `estimated_days`, so the course completes when the re-planned
   count is reached. The effective end date becomes the latest approved
   `estimated_end_date` plus spend pause days. `course_completed` gains the
   first values, so completion against the first approval can still be
   reported.

## Consequences

**Positive**

- No new session kind, and parameter 27's mapping still holds over the new
  spans.
- Every applied re-plan is a syllabus version with a log entry (PRD
  section 7.2).
- The first-approval figures survive every re-plan.

**Negative**

- Session-engine M8 no longer holds as written: an approved re-plan changes
  the end date. The plan is clarified in place on 2026-11-24.
- A `missed` pause earns no end-date credit, yet the resume re-plan can give
  back up to the 3-day cap. The cap bounds how much any pause or slip can be
  recovered in total.
- Plain-word approval can apply a re-plan on a misread (ADR 0017
  decision 5).

**Obligations this creates**

- Migration 0005: the new course columns and `replan_proposals`.
- qa-mode revisits the session-engine criteria and manual tests that assert
  the approved end date never moves: SE-AC-6, SE-AC-24, the arithmetic list
  in the session-engine QA section, and the `/status` and slide steps in
  docs/user_testing_documentation.md.
- metrics-mode updates the session-engine tracking plan's effective end
  date, `course_completed` properties and pause reasons.

## Amendment, 2026-11-24: the end date is fitted from today

Recorded during the Phase 4 implementation review, decided by the user on
the same day. Decisions 4 and 7 derived a re-plan's end date from the planned
session count measured from the course's original start date. That left a
learner who had fallen behind exactly as far behind after any re-plan:
adding sessions moved the end date later but added sessions to do, and
trimming sessions moved it earlier.

**Decision.** An approved re-plan's end date is where its remaining sessions
finish if they run from today: today plus the calendar length of the
proposal's planned sessions less those already closed (`rules.fitted_end`).
The total cap of decision 4 is unchanged: the end date may never be more than
parameter 41 (3 days) past the first approval's end date. Validation runs
against today's date when the proposal is made and again when it is applied,
and the end date applied is the one validated then.

**Consequences.** A re-plan can absorb up to 3 days of slip, or more by
trimming sessions, and completion is measured against a date the learner can
reach. The metric moves further than before, within the same cap, which the
tracking plans already report against the first approval. A proposal approved
days after it was made can now fail validation and lapse as stale, because
its fitted end date has moved.
