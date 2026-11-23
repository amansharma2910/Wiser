---
type: implementation_plan
feature: weekly-replan
version: 1
status: superseded
unplanned: false
linear_issue: null
created: 2026-11-24
updated: 2026-11-24
---

# Implementation Plan: Weekly Re-plan and Summary

**Version 1.** Phase 4 of Wiser, per PRD section 9.3 and roadmap milestone M4.
The second of three Phase 4 plans, after
docs/plans/implementation_plan_nudge-policy_1.md and before
docs/plans/implementation_plan_material-verifier_1.md. It reads quiz results
and Leitner state from the quiz engine, session outcomes from the session
engine, and writes syllabus versions under ADR 0010. It also owns the
re-plan proposed when a course resumes from an automatic `missed` pause.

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

**End goal for this phase:** every 7 days from approval, the learner gets one
message with a summary of the week and a proposed re-plan. Approving it
re-times the remaining topics, adds review sessions for weak ones, and moves
the end date by no more than a set limit. Ignoring it changes nothing. After
an automatic pause, `/resume` brings a re-plan proposal that fits the days
left.

## 3. Users and UX

One learner, over Telegram.

1. **Weekly message.** Every 7 calendar days from course approval, at a slot
   from the slot picker on that day, one message:
   - **Summary:** sessions completed against planned this week and overall,
     average score this week against last, weak topics, and days missed.
   - **Proposed re-plan:** what moves, which review sessions are added, and
     the new projected end date. "Reply /approve to apply. Until then the
     current plan continues."
2. **Reminder.** If the proposal is neither approved nor replaced within 24
   hours, one reminder.
3. **Approval.** `/approve`, or "approve" or "yes" when no quiz question is
   open, applies the re-plan and confirms what changed.
4. **After an automatic pause.** On `/resume` from a `missed` pause, the
   course restarts at once and a re-plan proposal follows, fitted to the days
   remaining. It is approved the same way.

A default two-week course gets one weekly message with a re-plan, at the end
of week one. The course's closing message (session-engine M14) remains the
final report, so there is no summary in the last days of a course.

## 4. Functional Requirements

### Must

| ID | Requirement |
| :---- | :---- |
| M1 | **Weekly clock.** A weekly timer fires every 7 calendar days from course approval. The message goes out at a slot picker slot on that day (preferred window, fixed-slot fallback). While the course is paused for any reason the timer is cancelled. On resume it is rescheduled with the pause length added, so a week always contains 7 active days. |
| M2 | **Summary.** Built deterministically from Postgres, with no model call: sessions completed against planned (this week and overall), the week's average quiz score against the previous week's, weak topics (proposed: topics in the first Leitner box or with a majority of wrong or partial answers this week), and the number of missed sessions. |
| M3 | **One message.** The summary and the re-plan proposal are sent together. When no re-plan is proposed (M6, M7, M11), the summary goes alone with a line saying why. |
| M4 | **Re-plan scope.** A re-plan may only (a) re-time the remaining topics and subtopics, (b) add review sessions for weak topics, and (c) move the end date by at most a set number of days (proposed parameter 41). It never adds, drops or replaces a topic and never runs new research, so it makes no Exa or fetch calls and adds no reading. |
| M5 | **Generation.** One model call through the OpenRouter gateway proposes the re-plan as structured output from results, attendance and the remaining schedule. Every proposal is validated deterministically against M4 before it is shown. A proposal that fails validation is discarded and the summary goes alone, logged. |
| M6 | **Minimum runway.** No re-plan is proposed when fewer than a set number of study days remain (proposed parameter 44). |
| M7 | **One pending proposal.** At most one re-plan proposal is pending per course. A new proposal replaces a pending one, which lapses unapplied. A pending proposal also lapses when the course pauses, completes or is abandoned. |
| M8 | **Approval.** A proposal takes effect only after approval. `/approve` is matched deterministically in the command table. "approve" or "yes" counts as approval only when no quiz question is open and no other confirmation (`/endcourse`, a verifier confirmation) is pending. Otherwise it is routed as today (session-engine M13). No message is interpreted as approval by a model. |
| M9 | **Unanswered proposal.** The current plan continues unchanged. One reminder is sent after a set delay (proposed parameter 42) if the proposal is still pending. No further reminders. |
| M10 | **Applying.** In one commit: a new syllabus version is written (ADR 0010), the remaining sessions are re-mapped, added review sessions are created, session timers are rescheduled through the slot picker, and the course file gets a log entry by marker before the commit. An open session is not altered. Changes take effect from the next session. One message confirms what changed. |
| M11 | **Re-plan on resume.** `/resume` from a `missed` pause (nudge-policy M4, M5) triggers a re-plan proposal fitted to the remaining days. If the weekly message is due within a set window (proposed parameter 43, 2 days), that week's message is sent as a summary only. Resumes from a learner or spend pause do not trigger a re-plan. The resume is never blocked on approval. |
| M12 | **Completion metric.** Decided by the user on 2026-11-24. An approved re-plan re-bases the completion metric: completion is measured against the end date the re-plan sets, extended by spend-pause days as before, and against the planned sessions of that syllabus version, including added review sessions. Each applied re-plan records the end date and planned count it replaced, so completion against the first approval can still be reported alongside. Learner and `missed` pauses still earn no credit. |
| M13 | **Exactly-once.** Weekly timers, proposals, reminders and approvals follow the step machine's guarantees. A crash never sends a summary twice, applies a re-plan twice, or applies one without approval. ADR 0011 already anticipates the re-plan as a third owner on the event router rather than a change to either existing machine. |
| M14 | **Telemetry.** Summary sent, re-plan proposed, reminded, approved, lapsed and rejected by validation, with the trigger (weekly or resume) and the end-date shift. Never message content. The taxonomy is owned by metrics-mode. |
| M15 | **Fakes.** The flow, across two weeks of fake clock, runs against the fake gateway, calendar and channel. |

### Should

| ID | Requirement |
| :---- | :---- |
| S1 | `/status` shows whether a re-plan proposal is pending and when the next weekly message is due. |
| S2 | A CLI command that generates a re-plan for a course against real vendors without sending it, for tuning the prompt. |

### Could

| ID | Requirement |
| :---- | :---- |
| C1 | `/replan` to request a proposal outside the weekly cycle. |

### Won't (this phase)

Adding, dropping or replacing topics. New research. Applying a re-plan
without approval. A summary on the dashboard (Phase 5). Partial approval of a
proposal.

## 5. Non-Functional Requirements

- **Cost:** at most one model call per proposal, so one a week plus one per
  resume from a `missed` pause. Charged to the run budget (ADR 0012) unless
  architecture-mode decides otherwise.
- **Step budget:** summary building and proposal generation each fit inside
  one 120 second step.
- **Quiet hours:** weekly messages and reminders are never exempt. A reply to
  `/approve` is a reply to the learner's own message and is exempt under
  ADR 0014.
- **Auditability:** every applied re-plan is a syllabus version with a log
  entry, so the history of plan changes can be reconstructed (PRD
  section 7.2).

## 6. Inputs and Outputs

**Inputs:** session outcomes and dates, quiz results per topic and week,
Leitner boxes, missed flags, the current syllabus version, pause history, and
the resume signal from nudge-policy.

**Outputs:** weekly messages, reminders, a pending proposal record, new
syllabus versions, re-mapped and added sessions, course file log entries, and
telemetry events.

## 7. Success Criteria

1. Seven days after approval the learner receives one message with a summary
   and a re-plan proposal, outside quiet hours.
2. Approving it re-times the remaining sessions, adds review sessions for
   weak topics, and writes a new syllabus version. The end date moves by no
   more than the limit, and completion is then measured against the new end
   date and planned count, with the replaced values kept.
3. Ignoring it leaves the plan unchanged, and exactly one reminder is sent.
4. A proposal outside the M4 bounds is never shown.
5. `/resume` after an automatic pause restarts the course at once and is
   followed by a proposal. A weekly message due within 2 days goes as a
   summary only.
6. "yes" while a quiz question is open is graded as an answer, not taken as
   approval.

## 8. Failure Handling and Fallbacks

| Failure | Behaviour |
| :---- | :---- |
| Model call fails or would breach the ceiling | The summary goes alone with a line saying no re-plan this week. Logged. |
| Proposal fails validation | Discarded. The summary goes alone. Logged with the reason. |
| Calendar unavailable | Fixed slot for the weekly message. |
| Approval arrives after the proposal lapsed | Wiser says the proposal is no longer current. Nothing is applied. |
| Crash during apply | The commit is atomic. The course file entry is written by marker first, per ADR 0010, so a retry neither duplicates the entry nor leaves a half-applied plan. |

## 9. Non-Goals

Carried forward from PRD section 1: multiple users, more than one course at a
time, payments, long-running subjects, a native mobile app, and any component
from TheAgentic library. Also out of scope: topic changes, new research, and
anything on the dashboard.

## 10. Open Questions

1. **Resolved 2026-11-24: the metric follows the re-plan (M12).** The user
   chose to measure completion against the end date an approved re-plan
   sets, over keeping the first approval's baseline. The trade-off: a
   re-plan can move the target the metric is judged against. Two limits
   bound that: every re-plan needs the learner's approval, and each one moves
   the end date by at most parameter 41. Consequences outside this plan:
   session-engine M8 ("the approved end date never changes") now means "never
   changes except by an approved re-plan", and the session-engine tracking
   plan's effective end date must follow the latest approved syllabus
   version. Neither file is edited by this mode. Architecture-mode records
   the session-engine change, and metrics-mode updates the tracking plan.
2. **Weak topic definition.** M2 proposes first Leitner box, or a majority of
   wrong or partial answers in the week. Confirm or replace.
3. **Approval words.** M8 accepts "approve" and "yes" when nothing else is
   open. The planner's syllabus approval already has a convention.
   Architecture-mode aligns the two.
4. **Proposed parameters for ADR 0006.** 41: maximum end-date shift per
   re-plan, 3 days. 42: reminder delay, 24 hours. 43: resume merge window,
   2 days. 44: minimum study days remaining for a re-plan, 3.
