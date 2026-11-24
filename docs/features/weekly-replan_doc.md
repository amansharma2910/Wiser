# Weekly Re-plan and Summary

Plan: docs/plans/implementation_plan_weekly-replan_2.md (v2, approved). ADRs
0017 and 0019, ADR 0006 Part 5 (parameters 41 to 44, 47). Built 2026-11-24
on `feat/accountability`, unshipped, and not yet run against the real
vendors.

## What It Does

Every 7 active days from approval, one message carries a summary of the week
(sessions completed against planned, this week's average score against last
week's, weak topics, days missed) and, when one is allowed, a proposed
re-plan. A re-plan only re-times the remaining topics, returns weak topics
that have finished being taught to the first Leitner box, raises the review
cap to 3, and sets a new end date within the total cap. It applies only on
approval: `/approve`, or a plain reply read by a classifier. One reminder
follows after 24 hours. A resume from a `missed` pause brings a proposal of
its own, and a weekly message due within 2 days of it carries the summary
only.

## Status Against the Plan

| Group | Count | Implemented |
| :---- | :---- | :---- |
| Must (M1 to M16) | 16 | 16 |
| Should (S1, S2) | 2 | 0. `/status` does not show the proposal or the shift left; there is no CLI that generates a re-plan without sending it |
| Could (C1) | 1 | 0 |
| Acceptance criteria WR-AC-1 to 21 | 21 | 14 automated. Not automated: WR-AC-6's replacement path (lapse on pause and ending is), WR-AC-10's gate (no labelled `approval_set.json` and no eval command yet, so manual test 35 cannot run), WR-AC-12's completion at the re-planned count (first values are asserted; completion itself is not), WR-AC-13's merge window, WR-AC-15 (crash exactly-once), WR-AC-18 (taxonomy for re-plan events), and WR-AC-20 and 21, which are advisory |

## Implementation Detail

- **The clock.** The session engine queues a `started` continuation to the
  re-plan owner at approval, which sets `courses.next_weekly_at` and a
  `replan` timer at a slot on that day. Every resume queues a `resumed`
  continuation with the pause reason and length; the owner moves the due
  date back by it. A weekly timer whose `due` no longer matches, or that
  fires while paused, does nothing.
- **The summary** is built from Postgres with no model call (`rules.py`).
- **The proposal.** One structured call (`replan`), then `rules.validate`
  checks every bound in code: the topic set and order unchanged, nothing
  moved into days already taught, no topic after the end, reinforcement only
  of weak topics, the end date within 3 days of the first approval's, and an
  explanation. A failure is discarded, logged with the rule, and the summary
  goes alone. The proposal id is allocated from its sequence, so the
  reminder timer and telemetry can name it in the same run.
- **Approval.** `/approve` makes no model call. A plain reply reaches the
  `approval_intent` classifier only when a proposal is pending, no check-in
  is waiting and no quiz question is open; approve applies, decline lapses,
  anything else is handed back to the session engine once.
- **Applying** re-validates against the course as it is now, then
  `APPLY_REPLAN` claims the proposal in SQL and, in one commit, updates the
  topics' `scheduled_day`, the course's `estimated_days`,
  `estimated_end_date`, `syllabus_version` and `review_cap`, writes a new
  approved syllabus version, supersedes the previous approved one, and resets
  reinforced topics to box 1. The course file entry is written first, by
  marker. An open session is not touched.
- **The end date** is fitted from today: where the remaining sessions finish
  if they run from now, capped at 3 days past the first approval in total
  (ADR 0019 amendment, decided 2026-11-24).
- **Completion** uses the re-planned `estimated_days`; `first_estimated_days`
  and `first_end_date` never change, and `course_completed` carries both.

## Key Files and Entry Points

| File | Holds |
| :---- | :---- |
| `backend/src/wiser/replan/rules.py` | `Summary`, `weak_topics`, `average`, `Proposal`, `validate`, `fitted_end` |
| `backend/src/wiser/replan/service.py` | `Replanner`: the clock, proposals, approval, the classifier, reminders, applying |
| `backend/src/wiser/dev_seed.py` | `seed_progress`, behind `wiser dev-seed-progress` (dev only) |
| `backend/src/wiser/repository.py` | `SAVE_REPLAN_PROPOSAL`, `SET_REPLAN_STATUS`, `LAPSE_REPLAN_PROPOSALS`, `APPLY_REPLAN` and the reads they need |

## Interfaces and Contracts

- **Timer kind `replan`**, purposes `weekly` (payload `due`) and `reminder`
  (payload `proposal_id`). **Continuations** owned `replan`: `started`,
  `resumed` (with `reason` and `paused_s`) and `classify`.
- **Table `replan_proposals`**, one pending per course by partial unique
  index; statuses `pending`, `approved`, `replaced`, `lapsed`, `discarded`.
- **Command** `/approve` during a live course. **CLI**
  `wiser dev-seed-progress --sessions N --band wrong`, refused in production.
- **Settings**: `WISER_REPLAN_MAX_TOTAL_SHIFT_DAYS` (3),
  `WISER_REPLAN_REMINDER_HOURS` (24), `WISER_REPLAN_MERGE_WINDOW_DAYS` (2),
  `WISER_REPLAN_MIN_RUNWAY_DAYS` (3), `WISER_REPLAN_REVIEW_CAP` (3),
  `WISER_REPLAN_INTERVAL_DAYS` (7).
- **Telemetry**: `weekly_summary_sent`, `replan_proposed`, `replan_discarded`,
  `replan_reminded`, `replan_approved`, `replan_lapsed`, `topic_reinforced`.

## Deviations From the Plan

- Generation runs inside the weekly timer's run or the `resumed`
  continuation's run, each with the step deadline, rather than as a separate
  `generate` continuation as ADR 0019 decision 1 lists.
- Weak topics are limited to topics whose last session has closed (ADR 0006
  parameter 30), which the plan's M2 definition did not say.

## Known Limits

- A pending proposal stays pending until it is approved, declined, replaced
  by the next weekly message, or lapses on a pause or ending. While it is
  pending, plain replies outside a check-in or a quiz question go to the
  approval classifier first, so plain-language verify requests are not
  recognised until it is resolved; `/verify` still works.

## Pointers

Start at `Replanner._weekly`, then `rules.validate`, then `_apply`. The
cases in `backend/tests/integration/test_replan_cases.py` use the seed aid
exactly as manual test 31 does.
