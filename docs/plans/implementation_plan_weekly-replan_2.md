---
type: implementation_plan
feature: weekly-replan
version: 2
status: approved
unplanned: false
linear_issue: null
created: 2026-11-24
updated: 2026-11-24
---

# Implementation Plan: Weekly Re-plan and Summary

**Version 2.** Phase 4 of Wiser, per PRD section 9.3 and roadmap milestone M4.
The second of three Phase 4 plans, after
docs/plans/implementation_plan_nudge-policy_1.md and before
docs/plans/implementation_plan_material-verifier_1.md. It reads quiz results
and Leitner state from the quiz engine, session outcomes from the session
engine, and writes syllabus versions under ADR 0010. It also owns the
re-plan proposed when a course resumes from an automatic `missed` pause.
Architecture: ADRs 0017 and 0019, and ADR 0006 Part 5.

**Changes from version 1**, decided by the user on 2026-11-24 in
architecture-mode. Version 1 is superseded.

1. **No review sessions.** The code has no session kind for them (reviews
   ride inside sessions). A re-plan reinforces weak topics through the
   existing reviews: they return to the first Leitner box, and the review
   cap per session rises for the rest of the course (M4, M10).
2. **The end-date shift is a total cap.** At most 3 days in all re-plans
   together, measured from the first approval's end date (M4, parameter 41).
3. **Plain-word approval is read by a model classifier**, as the planner's
   syllabus approval is, behind a gate. `/approve` stays the deterministic
   route. This reverses version 1 M8 (M8, ADR 0017 decision 5).
4. **The completion metric follows the latest approved re-plan**, decided on
   2026-11-24 and carried from version 1's clarification (M12).

## 1. Problem Statement

An approved syllabus never changes. If the learner falls behind or struggles
with a topic, the remaining schedule still assumes the original pace and
gives weak topics no extra attention. The learner also gets no periodic view
of progress: the only report is the closing message when the course ends.

PRD section 5.3 requires a re-plan generated automatically each week from
results and attendance, sent for approval, applied only after approval, with
the current plan continuing in the meantime and one reminder. Section 5.4
requires a weekly summary on Telegram: sessions completed, score trend, weak
topics.

## 2. Business Objective and End Goal

**Objective:** protect both business metrics. Re-pacing keeps the remaining
course achievable (completion), and reinforcing weak topics targets the quiz
score trend.

**End goal for this phase:** every 7 active days from approval, the learner
gets one message with a summary of the week and a proposed re-plan. Approving
it re-times the remaining topics, brings weak topics back into review, and
moves the end date within a total limit. Ignoring it changes nothing. After
an automatic pause, `/resume` brings a re-plan proposal that fits the days
left.

## 3. Users and UX

One learner, over Telegram.

1. **Weekly message.** Every 7 active days from course approval, at a slot
   from the slot picker on that day, one message:
   - **Summary:** sessions completed against planned this week and overall,
     average score this week against last, weak topics, and days missed.
   - **Proposed re-plan:** which remaining topics move, which weak topics
     come back into review, and the new end date. "Reply /approve to apply.
     Until then the current plan continues."
2. **Reminder.** If the proposal is neither approved nor replaced within 24
   hours, one reminder, which also names `/approve`.
3. **Approval.** `/approve` at any time, or a plain reply such as "looks
   good" when no check-in is waiting and no quiz question is open, applies
   the re-plan and lists exactly what changed. A plain "no thanks" declines
   it.
4. **After an automatic pause.** On `/resume` from a `missed` pause, the
   pending step comes back at the next slot, and a re-plan proposal fitted to
   the days remaining follows. It is approved the same way.

A default two-week course gets one weekly message with a re-plan, at the end
of week one. The course's closing message (session-engine M14) remains the
final report.

## 4. Functional Requirements

### Must

| ID | Requirement |
| :---- | :---- |
| M1 | **Weekly clock.** A weekly message is due 7 days after course approval and every 7 days after that, sent at a slot picker slot on its day. Time spent paused, for any reason, moves the due date back by the pause length, so a week always contains 7 active days. A due date reached while paused sends nothing. |
| M2 | **Summary.** Built deterministically from Postgres, with no model call: sessions completed against planned (this week and overall), the week's average quiz score against the previous week's, weak topics (a topic in the first Leitner box, or with a majority of wrong or partial answers that week; the definition is configuration), and the number of missed sessions. |
| M3 | **One message.** The summary and the re-plan proposal are sent together. When no re-plan is proposed (M6, M7, M11, a spend degrade, a validation failure), the summary goes alone with a line saying why. |
| M4 | **Re-plan scope.** A re-plan may only (a) change the study-day spans of the remaining topics, keeping their set and order and leaving topics already taught untouched, (b) return weak topics to the first Leitner box, due at the next session, and raise the review cap per session from parameter 28 to parameter 47 for the rest of the course, and (c) move the end date, by at most parameter 41 (3 days) in total across every re-plan, measured from the first approval's end date. Clarified 2026-11-24 (ADR 0019 amendment): the end date is fitted from today, where the remaining sessions finish if they run from today, so a re-plan can absorb a slip within the cap. It never adds, drops, replaces or reorders a topic and never runs new research. |
| M5 | **Generation.** One model call (task slot `replan`) proposes the re-plan as structured output from results, attendance and the remaining schedule. Every proposal is validated deterministically against M4 before it is shown. A proposal that fails validation is discarded and logged, and the summary goes alone. |
| M6 | **Minimum runway.** No re-plan is proposed when fewer than parameter 44 (3) study days remain. |
| M7 | **One pending proposal.** At most one re-plan proposal is pending per course. A new proposal replaces a pending one. A pending proposal also lapses when the course pauses, completes or is abandoned. |
| M8 | **Approval.** A proposal takes effect only after approval. `/approve` is matched deterministically. A plain reply goes to the `approval_intent` classifier only when a proposal is pending, the session is not waiting at its check-in step, no quiz question is open, and the reply is not a command (ADR 0017 decision 3). The classifier returns approve, decline or nothing. Approve applies the proposal, decline lapses it, and nothing routes the reply on as today. Every proposal and reminder names `/approve`. |
| M9 | **Unanswered proposal.** The current plan continues unchanged. One reminder is sent after parameter 42 (24 hours) if the proposal is still pending. No further reminders. |
| M10 | **Applying.** In one commit: the remaining topics' study-day spans, the course's planned session count, end date and syllabus version are updated; a new syllabus version is written as approved and the previous approved version superseded (ADR 0010); weak topics' review state returns to box 1; the course's review cap is raised; and the course file gets a log entry by marker before the commit. An open session is not altered. Changes take effect from the next session. One message lists exactly what changed. |
| M11 | **Re-plan on resume.** `/resume` from a `missed` pause triggers a re-plan proposal fitted to the remaining days. If the weekly message is due within parameter 43 (2 days), that week's message carries the summary only. Resumes from a learner or spend pause do not trigger a re-plan. The resume is never blocked on approval. |
| M12 | **Completion metric.** Decided by the user on 2026-11-24. An approved re-plan re-bases the completion metric: completion is measured against the end date the latest approved re-plan sets, extended by spend-pause days as before, and against that version's planned session count. The first approval's end date and planned count are kept on the course and reported alongside. Learner and `missed` pauses still earn no credit. |
| M13 | **Exactly-once.** Weekly timers, proposals, reminders and approvals follow the step machine's guarantees. A crash never sends a summary twice, applies a re-plan twice, or applies one without approval. |
| M14 | **Spend.** Generation and the approval classifier run on the course's run budget and check the ceiling first. At or over it, the summary goes alone and plain replies route on as today. A re-plan never pauses a course for spend (ADR 0017 decision 6). |
| M15 | **Telemetry.** Summary sent, re-plan proposed, reminded, approved (by command or classifier), declined, lapsed and discarded by validation, with the trigger (weekly or resume) and the cumulative end-date shift. Never message content. The taxonomy is owned by metrics-mode. |
| M16 | **Fakes.** The flow, across two weeks of fake clock, runs against the fake gateway, calendar and channel. |

### Should

| ID | Requirement |
| :---- | :---- |
| S1 | `/status` shows whether a re-plan proposal is pending, when the next weekly message is due, and how much of the 3-day shift remains. |
| S2 | A CLI command that generates a re-plan for a course against real vendors without sending it, for tuning the prompt. |

### Could

| ID | Requirement |
| :---- | :---- |
| C1 | `/replan` to request a proposal outside the weekly cycle. |

### Won't (this phase)

Adding, dropping, replacing or reordering topics. Review-only sessions. New
research. Applying a re-plan without approval. A summary on the dashboard
(Phase 5). Partial approval of a proposal.

## 5. Non-Functional Requirements

- **Cost:** at most one generation call per proposal, so one a week plus one
  per resume from a `missed` pause, and a small classifier call per gated
  plain reply. All on the run budget (ADR 0012 amendment of 2026-11-24).
- **Step budget:** summary building, generation and classification each fit
  inside one 120 second step.
- **Quiet hours:** weekly messages and reminders are never exempt. A reply to
  the learner's own approval is exempt under ADR 0014.
- **Auditability:** every applied re-plan is a syllabus version with a log
  entry, so the history of plan changes can be reconstructed (PRD
  section 7.2).

## 6. Inputs and Outputs

**Inputs:** session outcomes and dates, quiz results per topic and week,
Leitner boxes, missed flags, the current syllabus version and topic spans,
pause history, and the resume continuation from the session engine.

**Outputs:** weekly messages, reminders, proposal records, new syllabus
versions, updated topic spans and course plan fields, reset review state, a
raised review cap, course file log entries, and telemetry events.

## 7. Success Criteria

1. Seven active days after approval the learner receives one message with a
   summary and a re-plan proposal, outside quiet hours.
2. Approving it re-times the remaining topics, returns weak topics to the
   first Leitner box, raises the review cap, and writes a new syllabus
   version. The end date never ends up more than 3 days past the first
   approval's, and completion is then measured against the new end date and
   planned count, with the first values kept.
3. Ignoring it leaves the plan unchanged, and exactly one reminder is sent.
4. A proposal outside the M4 bounds is never shown.
5. `/resume` after an automatic pause restarts the course at once and is
   followed by a proposal. A weekly message due within 2 days goes as a
   summary only.
6. "yes" at a pending check-in starts the session even with a proposal
   pending, and a reply to an open quiz question is graded, never read as
   approval.

## 8. Failure Handling and Fallbacks

| Failure | Behaviour |
| :---- | :---- |
| Model call fails or the ceiling is reached | The summary goes alone with a line saying no re-plan this week. Logged. |
| Proposal fails validation | Discarded. The summary goes alone. Logged with the reason. |
| Classifier fails or the ceiling is reached | The reply routes on as today. `/approve` still works. |
| Calendar unavailable | Fixed slot for the weekly message. |
| Approval arrives after the proposal lapsed | Wiser says the proposal is no longer current. Nothing is applied. |
| Crash during apply | The commit is atomic. The course file entry is written by marker first, per ADR 0010, so a retry neither duplicates the entry nor leaves a half-applied plan. |

## 9. Non-Goals

Carried forward from PRD section 1: multiple users, more than one course at a
time, payments, long-running subjects, a native mobile app, and any component
from TheAgentic library. Also out of scope: topic changes, review-only
sessions, new research, and anything on the dashboard.

**Two trade-offs, recorded rather than glossed.** First, the user chose to
let a model classifier read plain-word approval, over a deterministic word
match. A misread can apply a re-plan the learner did not mean to accept. The
exposure is bounded: only a pending, validated proposal the learner has been
shown can be applied, within the 3-day cap, and the confirmation lists what
changed. Second, a `missed` pause earns no end-date credit, yet the resume
re-plan can give back up to the 3-day cap. The total cap bounds how much of
any slip or pause can be recovered.

## 10. Open Questions

None open. Resolved on 2026-11-24: which end date the completion metric uses
(M12), the weak topic definition (M2, as configuration), approval words (M8),
and the proposed parameters, now ADR 0006 parameters 41 to 44 and 47.

## 11. Chosen Approach

Decided in architecture-mode on 2026-11-24. ADR 0017 (owners, routing,
spend) and ADR 0019 (re-plan), with ADR 0006 Part 5.

- **Owner.** A new package, `wiser.replan`, with timer kind `replan`
  (`weekly`, `reminder`) and continuation owner `replan` (`resumed`,
  `approve`, `generate`).
- **Clock.** Courses gain `next_weekly_at`. On every resume the session
  engine queues a `resumed` continuation with the pause reason and length;
  the owner moves the due date and, for `missed`, proposes a re-plan.
- **Proposals.** A `replan_proposals` table, with one pending proposal per
  course enforced by a partial unique index.
- **Applying.** New write ops update `topics.scheduled_day`, the course's
  `estimated_days`, `estimated_end_date` and `syllabus_version`, and
  supersede the previously approved syllabus version row. Courses gain
  `review_cap`. Completion still fires at `closed >= estimated_days`, now
  against the re-planned count.
- **End date.** Fitted from today and capped at 3 days past the first
  approval in total (ADR 0019 amendment of 2026-11-24).
- **Metric.** Courses gain `first_estimated_days` and `first_end_date`,
  written at approval and never changed, and `course_completed` carries
  them.
- **Routing.** `/approve` joins the command table. Plain replies reach the
  `approval_intent` classifier through the gate in ADR 0017 decision 3 and
  hand back to the session engine when the classifier finds nothing.
- **Migration 0005** carries the new columns and table.

## 12. QA

Defined in qa-mode on 2026-11-24. Test strategy as in the nudge-policy plan:
fakes, Postgres, a temporary course directory and the injectable clock. The
shared Phase 4 criteria P4-AC-1 to P4-AC-9 in
docs/plans/implementation_plan_nudge-policy_1.md section 12 apply here too.

**One new test aid, decided by the user on 2026-11-24.** A dev-only command,
`wiser dev-seed-progress --course <id> --sessions <n> --band <correct|partial|wrong>`,
marks a course's next n sessions completed with graded answers in the given
band, on the n days before today, and back-dates the course's approval to
match. With n of 7 or more the weekly message falls due at once, so a weekly
message is reached manually without a week of real sessions and without a
clock offset jump, which would fire every check-in and nudge in between. Like the clock offset, it refuses to run when the environment is
production and logs a CRITICAL line when it runs. It writes through the same
repository ops as real sessions, so the summary reads seeded data exactly as
it would read real data.

**One new labelled set.** `backend/evals/approval_set.json`, about 30 plain
replies labelled approve, decline or unrelated, written to include near
misses ("ok but not the dates", "approved? what changes?", "yes" at a pending
check-in). A person confirms the labels before the gate runs.

### 12.1 Acceptance Criteria

| ID | Criterion | Pass condition |
| :---- | :---- | :---- |
| WR-AC-1 | The weekly clock counts active days | The first weekly message is due 7 days after approval, at a slot picker slot. A 2-day pause in week one moves it to day 9. A due date reached while paused sends nothing |
| WR-AC-2 | The summary is deterministic | On seeded data, the summary's completed and planned counts, weekly averages, weak topics and missed count match values computed directly from Postgres. The summary step makes zero gateway calls |
| WR-AC-3 | Summary and proposal arrive together | One message carries both. When no proposal is made (short runway, merge window, spend degrade, validation failure), the summary goes alone with a line naming the reason |
| WR-AC-4 | Out-of-bounds proposals are never shown | Proposals from a fake gateway that add, drop or reorder a topic, move a taught topic, reinforce a topic not marked weak, or exceed the 3-day total shift are discarded and logged, and the summary goes alone |
| WR-AC-5 | The 3-day cap is a total | After an approved re-plan that moved the end date 2 days, a second proposal moving it 2 more is discarded. The end date never ends up more than 3 days past the first approval's |
| WR-AC-6 | One proposal is pending at a time | A new proposal marks the pending one replaced. A pending proposal lapses on pause, completion and ending. The partial unique index rejects a second pending row |
| WR-AC-7 | Exactly one reminder | A proposal still pending after 24 hours gets one reminder naming `/approve`, and no other |
| WR-AC-8 | `/approve` is deterministic | `/approve` applies the pending proposal with zero model calls. With nothing pending, Wiser says so and changes nothing |
| WR-AC-9 | The approval gate holds | Plain replies reach the `approval_intent` classifier only with a proposal pending, no check-in waiting and no quiz question open. "yes" at a waiting check-in starts the session. An answer to an open question is graded. Approve applies, decline lapses, and nothing routes the reply on |
| WR-AC-10 | The classifier never approves by mistake | On the confirmed `approval_set.json`, zero replies labelled decline or unrelated are classified approve. Recall on approve labels is recorded |
| WR-AC-11 | Applying is one commit with every effect | After approval: the remaining topics' spans, `estimated_days`, `estimated_end_date` and `syllabus_version` are updated; a new approved syllabus version exists and the previous approved one is superseded; weak topics are in box 1, due at the next session; `review_cap` is 3; the course file has exactly one entry; an open session is unchanged; and the confirmation lists every change |
| WR-AC-12 | Completion follows the latest approved plan | A course with an approved re-plan completes when the re-planned count is reached. `course_completed` carries the latest and the first planned counts and end dates. The effective end date is the latest approved end date plus spend pause days |
| WR-AC-13 | The resume re-plan follows only a `missed` pause | `/resume` from `missed` restarts the course at once and is followed by a proposal. With the weekly message due within 2 days, that message is summary only. A learner or spend resume proposes nothing |
| WR-AC-14 | No re-plan near the end | With fewer than 3 study days left, the weekly message is summary only |
| WR-AC-15 | Weekly messages and applies happen once | With `crash_mid_step` at the generate and apply steps, one message is sent and one re-plan applied |
| WR-AC-16 | An approval racing a lapse applies once or not at all | `/approve` or a plain approval arriving as the proposal lapses or is replaced either applies that proposal once or applies nothing, and never applies the replacement. Blocking edge case |
| WR-AC-17 | Spend degrades, never pauses | At a lowered ceiling the summary goes alone, plain replies route on, `/approve` still applies a proposal already pending, and the course stays active |
| WR-AC-18 | Re-plan telemetry carries no content | Every re-plan event is in the taxonomy, with no topic names or message text |
| WR-AC-19 | The seed aid cannot reach production | With `WISER_ENVIRONMENT=production`, `wiser dev-seed-progress` refuses to run. In development it logs CRITICAL |
| WR-AC-20 | `/status` shows the re-plan state | A pending proposal, the next weekly due date and the shift remaining. Advisory |
| WR-AC-21 | A real proposal reads as sensible | Against the real gateway, the proposal targets the weak topics and its explanation matches what changed. Advisory, judged in manual test 31 |

### 12.2 Evaluation Criteria

- **Blocking:** WR-AC-1 to WR-AC-19. WR-AC-20 and WR-AC-21 are advisory.
- WR-AC-10 blocks on false approvals only, because a false approval changes
  the plan and the metric, while a missed approval costs one `/approve`.
- WR-AC-4, WR-AC-5 and WR-AC-11 are what make a model-generated re-plan safe
  to apply. A failure in any of them is a design defect.
- IDs are appended, never renumbered. Flakiness is failure.

### 12.3 Automated Test Cases

**Unit, fast, no I/O**

1. Weekly due date arithmetic with pauses of every reason (WR-AC-1)
2. Proposal validation against every bound, including the total cap after a previous re-plan (WR-AC-4, WR-AC-5)
3. The weak topic rule on constructed results (WR-AC-2)

**Integration, fakes plus Postgres plus a temporary directory**

4. Two weeks of fake clock with seeded sessions: a weekly message, a reminder, then `/approve` (WR-AC-1, WR-AC-3, WR-AC-7, WR-AC-8, WR-AC-11)
5. The summary against values computed in the test, with a zero gateway call assertion (WR-AC-2)
6. Replacement and lapse on pause, completion and ending (WR-AC-6)
7. The approval gate in every state (WR-AC-9)
8. Completion at the re-planned count, and the `course_completed` properties (WR-AC-12)
9. `/resume` from each pause reason, with and without a weekly message due within 2 days (WR-AC-13)
10. A course with 2 study days left at its weekly mark (WR-AC-14)
11. `crash_mid_step` at generate and apply (WR-AC-15)
12. Approval racing a lapse and a replacement (WR-AC-16)
13. A lowered ceiling across a weekly message (WR-AC-17)
14. The seed aid's production refusal (WR-AC-19)

**Eval**

15. `approval_set.json` through the real `approval_intent` slot when a key is present, skipped otherwise (WR-AC-10)

**Static**

16. Telemetry taxonomy and scrub list for every re-plan event (WR-AC-18)

### 12.4 Edge Cases to Handle

| Edge case | Required behaviour |
| :---- | :---- |
| The weekly slot falls while a session is open | The message is sent anyway. Plain-word approval waits until the session's check-in is answered; `/approve` works at once |
| The learner approves while a lesson is being written | Applied in its own commit. The lesson in progress is unchanged |
| No topic is weak | The proposal only re-times, or there is no proposal and the summary says the plan stands |
| The 3-day cap is already used | The proposal may still re-time within the current end date and reinforce weak topics |
| The course completes before the reminder | The proposal lapses and no reminder is sent |
| `/approve` during quiet hours | Applied. The confirmation is an exempt reply under ADR 0014 |
