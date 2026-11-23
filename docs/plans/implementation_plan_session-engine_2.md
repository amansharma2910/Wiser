---
type: implementation_plan
feature: session-engine
version: 2
status: approved
unplanned: false
linear_issue: null
created: 2026-11-21
updated: 2026-11-24
---

# Implementation Plan: Session Engine

**Version 2.** Phase 3 of Wiser, per PRD section 9.3 and roadmap milestone M3.
The first of four Phase 3 plans, and the spine the other three plug into. It
consumes docs/plans/implementation_plan_quiz-engine_1.md for questions and
grading, docs/plans/implementation_plan_memory-layer_1.md for narrative and
learner facts, and docs/plans/implementation_plan_slot-picker_1.md for every
check-in time. It reads the course that
docs/plans/implementation_plan_course-planner_2.md produces.

**Changes from version 1**, decided by the user on 2026-11-21 after QA and
metrics were defined. Version 1 is superseded.

1. **`/endcourse` ends a live course early, after a confirmation reply**
   (M18). Version 1 had no way to end a course, so a learner who gave up
   could not start another. ADR 0011 amendment, ADR 0006 parameter 37.
2. **A `missed` flag is recorded on every session** (M19), defining "missed"
   now instead of leaving it to Phase 4. Chosen over the recommendation to
   defer. ADR 0011 amendment, ADR 0006 parameter 36.
3. **Sequencing is decided.** Course-planner v2 (roadmap item 12) is built
   first, then Phase 2's real-vendor tests (item 8) run against it, then
   Phase 3 implementation begins.
4. **`scheduled_day` stays the study-day index**, resolving the conflict with
   course-planner v2.
5. **All three Should requirements are committed to the Phase 3 build.**

## 1. Problem Statement

An approved course currently does nothing. Approval records a start date, but
no check-in is scheduled, and the only `checkin` timer kind in the system is
the Phase 1 placeholder in `worker/handler.py`, which sends a fixed message.
The syllabus, the topic spine with its scheduled days, and the stored reading
are all in place, and nothing reads them.

PRD section 5.3 defines a session as a short lesson or reading followed by a
small set of questions that mixes formats, delivered at a check-in the agent
schedules. This feature turns that definition into a conversation on
Telegram, and records the outcome of every session so that course completion
can be measured at all.

## 2. Business Objective and End Goal

**Objective:** move the two business metrics for the first time. Course
completion (at least 70 percent of planned sessions completed by the approved
end date) and a positive quiz score trend both require a course that runs.
Phases 1 and 2 cannot move either.

**End goal for this phase:** after approving a syllabus, the learner receives
a check-in on each study day, works through a lesson and three questions one
step at a time, and gets feedback after every answer. Every session ends with
a recorded outcome, and the course ends with a closing message once every
planned session is completed or skipped, or when the learner ends it early.

## 3. Users and UX

One learner, over Telegram. A session reads like this:

1. **Check-in.** "Day 3 of 14: Gradient descent. About 30 minutes. Ready when
   you are." Nothing more is sent until the learner replies.
2. **Lesson.** On a ready reply, a short primer written from the topic's
   stored reading, with the link to the source. If the topic has no verified
   reading, a generated lesson that says plainly it is not drawn from a
   verified source.
3. **Questions, one at a time.** Today's three questions (multiple choice,
   explain it back, applied), then any reviews that are due. Feedback follows
   each answer before the next question is asked.
4. **Close.** The session's result, and when the next check-in will be.

Controls available at any time during a course:

- `/pause` and `/resume`. While paused, no check-ins are sent and every later
  date moves back by the length of the pause.
- `/later` snoozes the current check-in to the next free slot today, or to
  the next study day if none is left.
- `/skip` marks today's topic skipped and moves on. A skipped session counts
  as not completed.
- A free-form question about the topic, asked outside an open quiz question,
  gets an answer grounded in the stored reading.
- `/endcourse` ends the course early. Wiser says what will end and asks for a
  "yes" within 10 minutes. Anything else leaves the course running.

**Sessions stay open until answered.** There is no expiry. If the next
check-in falls due while a session is open, it is held, and the schedule
slides. See section 9 for the trade-off this carries.

## 4. Functional Requirements

### Must

| ID | Requirement |
| :---- | :---- |
| M1 | Approval schedules the first check-in, on the course start date, at a time chosen by the slot picker. The planned session count is the course's estimated study days. |
| M2 | Each session maps to the part of the topic spine scheduled for that study day, using the `scheduled_day` positions course-planner v2 writes. The exact mapping from study day to topic and subtopic is open question 1. |
| M3 | A check-in names the day, the topic and the expected time, and waits for the learner. The lesson is not sent until the learner signals they are ready. |
| M4 | The lesson is reading-led. When the topic has stored reading, a short primer is generated from the stored extract and the link is included. When it has none, a generated lesson is sent, labelled as not drawn from a verified source. A truncated extract is used as stored and never refetched. This discharges the Phase 2 obligation that a session must handle an absent reading (material-researcher plan section 12.4). |
| M5 | Questions are asked one at a time. The next question is sent only after feedback on the previous answer. Questions, grading, and which reviews are due come from the quiz engine. |
| M6 | Session state lives in Postgres and advances one bounded step per run within the 120 second step budget (ADR 0006 parameter 8). A crash at any point resumes at the same step without re-sending a message, re-asking a question, or re-grading an answer. This is the planner's exactly-once guarantee extended to sessions. |
| M7 | A session opens when its check-in is sent and stays open until the learner completes or skips it. A check-in that was never answered is an open session at its first step, not a separate state. While one is open, the next check-in is held. On completion or skip, the next check-in is scheduled for the next study day through the slot picker, so every later date moves back. |
| M8 | Each session records its planned date from the approved schedule and its actual completion date. The approved end date never changes. A projected end date is recalculated whenever the schedule slides and is shown in the closing message of each session. **Clarified 2026-11-24 for Phase 4:** the approved end date changes only when the learner approves a re-plan, and then within a total of 3 days from the first approval's end date (ADR 0019, ADR 0006 parameter 41). The first approval's end date and planned count are kept on the course. Phase 3 behaviour is unchanged: nothing in this plan moves the approved end date. |
| M9 | `/pause` stops check-ins and leaves any open session open. `/resume` asks the slot picker for the next slot and restarts the schedule. The pause length is recorded, so it can be told apart from slippage. **Clarified 2026-11-24 for Phase 4:** a course can also be paused automatically with reason `missed` after three days without progress (ADR 0018). `/resume` from that pause also re-sends the pending step, the check-in or the open question with the S2 recap, at the next slot. Learner and spend resumes are unchanged. |
| M10 | `/later` snoozes a pending check-in to the next free slot today from the slot picker, or to the next study day if none remains. It does not close the session or count it as skipped. The missed flag follows M19, and a snooze does not move its cutoff. |
| M11 | `/skip` closes the current session as skipped, asks none of its remaining questions, and advances to the next topic. Due reviews are carried to the next session. |
| M12 | A free-form question about the course, asked when no quiz question is open, is answered from the stored reading of the relevant topic. When no reading covers it, the answer says it is not from a verified source. Answering a question does not change session state. |
| M13 | Inbound routing during a course is safe by construction. Slash commands are matched deterministically and never pass through a model. A misread reply must never clear or rewind session or course state. This lesson comes directly from the open restates-concept-wipes-intake defect in course-planner. |
| M14 | When every planned session is completed or skipped, the course is marked complete and a closing message reports sessions completed against planned, the average score, and each topic's standing. A course ended by `/endcourse` closes under M18 instead. |
| M15 | Every outbound message goes through the existing outbox and quiet hours check. A check-in is never sent during quiet hours. A reply to the learner's own message, queued within 15 minutes of it, is exempt (ADR 0014). |
| M16 | Telemetry for check-in sent, session started, completed, skipped, held, snoozed, paused, resumed, course completed and course abandoned, with planned and actual dates and the missed flag. Never message content. The taxonomy is owned by metrics-mode. |
| M17 | The whole session flow runs against the fake gateway, a fake memory adapter, and a fake calendar adapter, so the automated suite needs no keys and makes no network calls. |
| M18 | Added in version 2. `/endcourse` during a live course, active or paused, asks for a "yes" within the confirmation window (ADR 0006 parameter 37). On confirmation, in one commit: the course is marked abandoned, any open session closes as abandoned, every session timer for the course is cancelled, due reviews are dropped, and one closing message reports sessions completed against planned. Any other reply cancels the request. Learner facts are kept. A new course can then be planned. `/stop`, `/cancel` and `/abandon` never end a course. |
| M19 | Added in version 2. Each session records a `missed` flag, set when it leaves its first step (started, skipped or abandoned): true if that is after the end of the local day on which its check-in was first delivered (ADR 0006 parameter 36). An open session never started carries no value. Nothing in Phase 3 acts on the flag. |

### Should

| ID | Requirement |
| :---- | :---- |
| S1 | `/status` reports today's study day, any open session, the next check-in time, and the projected end date against the approved one. |
| S2 | When the learner returns to a session left open for more than a few hours, a one-line recap of where they were comes before the pending step. |
| S3 | A CLI command that drives one session end to end against real vendors when keys are present, as `wiser plan-course` does for planning, so lesson and question prompts can be tuned without Telegram. |

All three are committed to the Phase 3 build (decided 2026-11-21). They stay
Should requirements: committing to build one does not make its acceptance
criterion release blocking, because the Phase 2 rule classifies criteria by
what they protect, not by priority.

### Could

| ID | Requirement |
| :---- | :---- |
| C1 | A closing review session for reviews still due after the last planned session. |
| C2 | Lesson length scaled to the learner's minutes per day. |

### Won't (this phase)

Nudges, the escalating cadence, and the automatic pause after three missed
days (Phase 4, `nudge-policy`). The weekly summary and re-plan (Phase 4,
`weekly-replan`). Voice answers (Phase 5, `voice-answers`). The dashboard
(Phase 5). Changing the syllabus mid-course. Specific weekdays as study days.
More than one session open at a time.

## 5. Non-Functional Requirements

- **Step budget:** every run, including lesson generation and grading,
  finishes within 120 seconds. Slow work is split across steps rather than
  stretched. ADR 0002 names Phase 3 model calls as the main threat to the
  60 second scheduler tick, so nothing in a session may block it.
- **Responsiveness:** feedback on an answer reaches the learner within 30
  seconds at the 90th percentile. This value is provisional until real model
  latencies exist.
- **Branching flow:** the session flow branches on readiness, answer, command
  and question at every step. ADR 0007 brought LangGraph into the tree for
  exactly this phase, under the rule that the Postgres record is authoritative
  and no framework state outlives a step. Whether and how LangGraph carries
  this flow is decided in architecture-mode.
- **Cost:** a session costs a bounded number of model calls (lesson, question
  generation, two rubric grades, and reviews). The per-course ceiling in
  ADR 0006 parameter 12 was sized for planning alone. See open question 3.
- **Single run:** the existing advisory lock keeps one run at a time, which
  also keeps the markdown course file to one writer.

## 6. Inputs and Outputs

| Direction | Item | Source or destination |
| :---- | :---- | :---- |
| In | Approved course, topic spine, scheduled days, active days per week | Postgres, from course-planner v2 |
| In | Stored reading extract per topic | Postgres, from material-researcher |
| In | Check-in times | Slot picker |
| In | Questions, grades, due reviews | Quiz engine |
| In | Recalled learner facts | Memory layer |
| In | Learner replies and commands | Event inbox |
| Out | Check-in, lesson, question, feedback and closing messages | Outbox |
| Out | Session records with planned date, actual date and outcome | Postgres |
| Out | Session narrative entries | Memory layer, markdown course file |
| Out | Check-in timers | Timer store |
| Out | Telemetry events | PostHog, through the ADR 0004 adapter |

## 7. Success Criteria

1. Approving a syllabus schedules exactly one check-in, on the start date,
   inside the slot picker's chosen slot.
2. A scripted course of three study days runs end to end against fakes: three
   check-ins, three lessons, nine questions with feedback, and a closing
   message.
3. A topic with no stored reading produces a lesson labelled as unverified
   and a full set of questions, not an error.
4. A crash injected at each step of a session resumes with no duplicate
   message, question or grade.
5. An unanswered check-in holds the next one. Completing it a day late moves
   every later planned date back by one day, while the approved end date and
   the planned dates on record are unchanged.
6. `/pause` for two days, then `/resume`, shifts the schedule by two days and
   records the pause separately from slippage.
7. `/skip` records the session as skipped, asks none of its questions, and
   carries due reviews forward.
8. A slash command sent while a quiz question is open is treated as a
   command, never as an answer. No reply at any step clears course state.
9. The full suite passes offline with no keys.
10. One manual course against the real gateway produces lessons and questions
    the learner judges worth doing.
11. Added in version 2. `/endcourse` followed by "yes" ends the course in one
    commit and lets a new one be planned. Without the "yes", nothing changes.
12. Added in version 2. Every session that leaves its first step records a
    `missed` value that matches the day it was started against the day its
    check-in was first delivered.

## 8. Failure Handling and Fallbacks

| Failure | Handling |
| :---- | :---- |
| Model gateway unavailable during a session | Bounded retries on a timer, as the planner does. The learner is told the next step is delayed. No step is skipped and no answer is lost. |
| Spend ceiling reached | The course pauses for explicit resume, per ADR 0008. The learner is told why. |
| Topic has no stored reading | Generated lesson labelled unverified (M4). Not an error. |
| Stored extract is truncated | Used as stored. The quiz engine is told so it writes questions only from the stored text. |
| Learner replies after many hours | The open session continues, with a recap (S2). |
| Reply arrives while paused | Commands and free-form questions work. A ready reply does not start a session until `/resume`. |
| Check-in timer fires while a session is open | The check-in is held, not sent (M7). |
| Slot picker cannot reach the calendar | The slot picker falls back to the fixed slot. The session engine never sees the difference. |
| The slot became busy after it was picked | When the check-in timer fires, the slot picker's re-check (slot-picker S1, a Must since 2026-11-21) may move it to a later free fit that day. The session engine re-arms the timer for the new time and sends nothing yet. |
| Ambiguous reply to a readiness prompt | Treated as not ready, and the session stays open at its first step. Nothing is lost by waiting. |

## 9. Non-Goals

Carried forward from PRD section 1: multiple users, more than one course at a
time, payments, long-running subjects, a native mobile app, and any component
from TheAgentic library.

**One trade-off, recorded rather than glossed.** Sessions stay open until
answered, which was chosen over expiring at the next check-in. Two
consequences follow. First, with no nudges until Phase 4, a check-in the
learner never answers stops the course silently until they return. Second,
a missed session is recorded (M19) but changes nothing: the session stays
open, and completion is still measured by comparing completed sessions
against the approved end date (M8), not by counting misses. Version 1 left
"missed" for Phase 4 to define. Version 2 defines it now, so Phase 4's nudge
policy and its automatic pause after three missed days inherit a definition
and history rather than inventing one. The automatic pause itself stays in
Phase 4.

Also out of scope: nudges, re-planning, voice, the dashboard, and any change
to an approved syllabus.

## 10. Open Questions

1. **Study day to topic mapping.** Topics carry a `scheduled_day`, and a
   course has 3 to 12 topics of 2 to 6 subtopics across its study days.
   Recommendation: session N covers the topic whose scheduled span contains
   study day N, working through its subtopics in order across the days of
   that span. Owned by architecture-mode.
2. **Routing mechanism.** How a free-text reply is told apart from an answer,
   a readiness signal, or a question. Recommendation: deterministic first
   (slash commands, then whether a quiz question is open), with a model
   classification only for free text when no question is open. Owned by
   architecture-mode.
3. **Spend ceiling scope.** The 2 USD per-course ceiling was sized as an
   order of magnitude above the cost of planning. Running 14 sessions adds
   lessons, question generation and grading every day, which could approach
   it. Recommendation: estimate the per-session cost in architecture-mode,
   then either raise the ceiling or split it into a planning budget and a
   running budget, as an amendment to ADR 0008.
4. **How the completion metric reads a sliding schedule.** Recommendation:
   completed sessions whose completion date is on or before the approved end
   date, divided by the planned session count. Owned by metrics-mode.
5. **LangGraph's role.** Whether the session flow is a LangGraph graph run
   one node per step, or the existing step machine with branching. Owned by
   architecture-mode, under ADR 0007's durability rule.

**Sequencing, decided by the user on 2026-11-21.** Phase 2 is unverified
against real vendors, and course-planner v2 is unbuilt. Course-planner v2
(roadmap item 12) is built first. Phase 2's manual tests 11 to 15 (item 8)
then run against v2, which is the version that ships. Phase 3
implementation begins after both.

## 11. Chosen Approach

Settled in architecture-mode on 2026-11-21 and recorded in ADRs 0011, 0012
and 0014, with the numbers in the Phase 3 amendment to ADR 0006.

| Decision | Choice | ADR |
| :---- | :---- | :---- |
| Runtime | A separate session machine beside the planner, following its pattern: a Postgres record, one bounded step per run, continuations and timers. A router above both machines assigns every event an owner. The planner's internals are untouched. | 0011 |
| Routing and commands | One command table owned by the router, matched deterministically. During a live course `/status`, `/pause`, `/resume`, `/later` and `/skip` belong to the session engine. Inside a session, routing is state-first: an open question means free text is its answer. A model classification is used only to separate a free-form question from chatter when no question is open. | 0011 |
| Model work | Every model call, grading included, runs as a step with a deadline under the 120 second budget. Grading is a continuation queued by the reply, never a call made inline while handling it. | 0011 |
| Timers and continuations | A new `session` timer kind keyed on `course_id`, leaving the pinned Phase 1 `checkin` kind alone. `cancel_timers` gains a kind filter. Continuations carry an `owner`. | 0011 |
| LangGraph | Used within a step where logic branches, as in Phase 2. No graph state outlives a step. ADR 0007 decision 3 stands. | 0011 |
| Spend | A separate run budget per course, 3 USD, beside the 2 USD planning budget. A breach pauses the course with reason `spend`, and `/resume` raises it. | 0012 |
| Quiet hours | Replies to the learner's own message within 15 minutes are exempt. Check-ins and anything Wiser starts are always held. | 0014 |
| First check-in | Computed at approval from the local date, not from the stored `start_date`, which is set in UTC when planning starts. | 0011 |
| Ending a course | `/endcourse` in the router's command table, confirmed by a "yes" within 10 minutes and checked before state-first routing. One commit marks the course and any open session abandoned and cancels the course's session timers. A grading continuation in flight exits without effect. | 0011 amendment, 0006 param 37 |
| Missed flag | Set lazily when a session leaves its first step, against the end of the local day of first delivery. No new timer kind. | 0011 amendment, 0006 param 36 |

**Open questions.**

1. **Study day to topic mapping. Closed as recommended**, ADR 0006 parameter
   27: session N covers the topic whose study-day span contains N.
2. **Routing mechanism. Closed as recommended**, ADR 0011 decision 3.
3. **Spend ceiling scope. Closed**, ADR 0012: split budgets, running at 3 USD.
   The estimate behind it is 0.10 to 0.14 USD per session uncached.
4. **How the completion metric reads a sliding schedule. Closed** in
   metrics-mode on 2026-11-21: sessions completed by the effective end date
   (the approved end date plus days paused for spend) over planned sessions.
   See docs/metrics/session-engine_tracking_plan.md.
5. **LangGraph's role. Closed**, ADR 0011 decision 7.

**One cross-plan conflict carried out of this review, now resolved.**
Course-planner v2 M3 redefined `scheduled_day` as a calendar day, while this
plan needs the study-day index it holds today. The user resolved it on
2026-11-21: `scheduled_day` stays the study-day index and calendar dates are
derived for display. Course-planner v2 M3 is clarified in place, and the ADR
0011 amendment records it.

## 12. QA

Defined in qa-mode on 2026-11-21. Test strategy: the fake gateway, fake memory
and fake calendar adapters, the existing fake channel, Postgres and a
temporary course directory. The full suite runs offline with no keys.

**Three decisions from this mode's confirmation round shape the criteria.**
The Phase 2 rule carries over: correctness, exactly-once delivery, grounding,
grader honesty, spend, privacy, quiet hours and fallbacks block release, and
conversational niceties are advisory. Manual testing uses a compressed real
course of three study days plus a dev-only clock offset, and the full
two-week course becomes the first metrics review rather than the release
gate. Texts that arrive in one batch while a quiz question is open are joined
in order and graded as one answer.

**One new test aid.** A dev-only clock offset, `WISER_CLOCK_OFFSET_HOURS`,
wraps the system clock so manual testers can jump days to exercise reviews,
holds, slides and pauses. Every timestamp already comes from the injectable
clock (`wiser/clock.py`), so this is a wrapper, not a refactor. Startup
refuses it when the environment is production and logs a CRITICAL line when
it is set, the same way fault injection behaves.

**Crash points.** `crash_mid_step` and `crash_after_markdown` from Phase 2
are reused at every session step. The memory layer adds
`crash_after_memory_sync`.

### 12.1 Acceptance Criteria

| ID | Criterion | Pass condition |
| :---- | :---- | :---- |
| SE-AC-1 | Approval schedules exactly one first check-in, in local time | One `session` timer exists after approval, on the first study day computed from the approval instant in the configured timezone, at the slot picker's time. A syllabus approved three days after planning started, the latest the 72 hour draft expiry allows, is not scheduled in the past, and one approved at 23:30 local is scheduled for the next local day |
| SE-AC-2 | Nothing follows a check-in until the learner is ready | After a check-in, no lesson is queued until an affirmative reply. An ambiguous reply leaves the session at its first step and queues no lesson |
| SE-AC-3 | Lessons are grounded in what was verified | With stored reading, the primer's prompt contains the stored extract and the message contains that read list item's URL. With none, the lesson is labelled as not drawn from a verified source. The search adapter receives zero calls during a session, so nothing is refetched |
| SE-AC-4 | Questions are strictly stepwise | Question n+1 is never queued before the feedback on answer n is committed. Today's three questions come before any review |
| SE-AC-5 | A crash at any step resumes exactly once | With `crash_mid_step` armed at the lesson, question writing and grading steps in turn, the session completes after restart with one lesson, one message per question, one grade per answer and one feedback per grade |
| SE-AC-6 | An open session holds the next check-in and slides the schedule | A check-in falling due while a session is open queues no message and is recorded as held. Completing the session one day late moves the projected end date back by one day. The approved end date and every recorded planned date are unchanged **Amended 2026-11-24 (qa-mode, ADR 0019):** a slip or a pause never moves the approved end date. Only an approved re-plan does, and SE-AC-6 is asserted on a course with no re-plan applied. Re-plan behaviour is covered by WR-AC-11 and WR-AC-12 in docs/plans/implementation_plan_weekly-replan_2.md |
| SE-AC-7 | Pause stops check-ins and is counted separately | Paused for two days, zero check-ins are sent. `/resume` schedules the next slot. An open session stays open through the pause. The pause length is recorded apart from slippage |
| SE-AC-8 | Snooze moves a check-in without marking anything | `/later` moves a pending check-in to the slot picker's later slot today, or to the next study day if none remains. No session is marked skipped |
| SE-AC-9 | Skip closes the session and carries reviews | `/skip` records the session as skipped, queues none of its remaining questions, counts it as not completed, and carries its due reviews to the next session |
| SE-AC-10 | Every event has exactly one owner | A table of event type against state (planner session open, course live, neither) routes each event as ADR 0011 decision 1 specifies. A planner continuation during a live course reaches the planner. A `session` timer during an open planner session reaches the session engine. `checkin` and `soak` timers still reach Phase 1. An event with no resolvable owner is logged as a routing error and never silently consumed |
| SE-AC-11 | Commands are deterministic and never graded | A slash command sent while a quiz question is open is handled as a command, never stored as an answer. No slash command causes a model call, asserted by call count. `/status` during a live course answers with the session status, not a Phase 1 echo. `/timer` still reaches Phase 1 |
| SE-AC-12 | No reply clears or rewinds state | Replies such as "no, actually", "scratch that", "start over" and an empty message, sent at every session step, leave the course and session rows unchanged except for the step's own legitimate progress |
| SE-AC-13 | Texts batched together are one answer | Two texts in one batch with a question open are joined in arrival order and graded once as one answer. A slash command in the same batch is handled as a command and is not part of the answer |
| SE-AC-14 | All model work is inside a bounded step | Every run in a full session finishes under 120 seconds, measured from `runs`. The run that handles an answer makes zero model calls and queues the grading continuation in the same commit as the stored answer |
| SE-AC-15 | Sessions spend on the run budget | Every Phase 3 model call carries the course's run budget scope, and none carries the planning scope. At a lowered run ceiling, a breach pauses the course with reason `spend` and tells the learner. `/resume` raises the ceiling stored on the course and restarts the schedule. Planning spend is untouched |
| SE-AC-16 | The quiet hours exemption is exact | Inside quiet hours, a reply queued within 15 minutes of the learner's inbound message is sent and flagged exempt. A check-in falling due inside quiet hours is held. A reply queued 16 minutes after its inbound message is held. The sender's post-send assertion passes for exempt rows and still fails for any other row sent inside the window |
| SE-AC-17 | A free-form question changes nothing | A question asked with no quiz question open is answered from the topic's stored reading, or says it is not from a verified source when none covers it. The session's step and status are identical before and after |
| SE-AC-18 | The course closes once | When the last planned session is completed or skipped, the course is marked completed and exactly one closing message reports completed against planned sessions and the average score |
| SE-AC-19 | Earlier behaviour is unchanged | The handler characterisation suite passes unmodified, and the planner's integration suite passes with every event routed through the router |
| SE-AC-20 | Telemetry carries no content | Every new event is a member of the taxonomy, and no emitted property contains a question, an answer, a lesson, a fact or a URL |
| SE-AC-21 | The suite runs offline | The full automated suite passes with no gateway, mem0 or Google credentials and no network access |
| SE-AC-22 | The clock offset cannot reach production | With `WISER_ENVIRONMENT=production`, a set `WISER_CLOCK_OFFSET_HOURS` refuses startup. In development it logs CRITICAL at startup |
| SE-AC-23 | A long gap gets a recap | Returning to a session open for more than the configured gap, the learner gets a one-line recap before the pending step. Advisory |
| SE-AC-24 | `/status` is complete | It names the study day, any open session, the next check-in, and projected against approved end dates. Advisory **Amended 2026-11-24:** "approved" is the latest approved end date. After a re-plan, `/status` also shows the first approval's end date (weekly-replan S1) |
| SE-AC-25 | Feedback is fast enough | Against the real gateway, feedback arrives within 30 seconds of the answer at the 90th percentile across manual test 18. Advisory and recorded, because the target is provisional until real latencies exist |
| SE-AC-26 | Ending a course takes the command and a confirmation | `/endcourse` then "yes" within 10 minutes marks the course abandoned and any open session abandoned, leaves zero `session` timers for the course, queues exactly one closing message, and lets a new course be planned. `/endcourse` then any other reply, or "yes" after 11 minutes, leaves the course and session rows unchanged and the other reply is routed normally. A "yes" sent while a quiz question is open with a request pending confirms the ending and is not stored as an answer. A grading continuation queued before the ending exits with no grade, no message and no course file write. `/stop`, `/cancel` and `/abandon` change nothing. Learner facts survive |
| SE-AC-27 | The missed flag is exact | A session started before the end of the local day of its first check-in delivery records `missed` false. One started on a later day, including after a snooze or after the check-in was left unanswered overnight, records true. A check-in held while an earlier session was open is first delivered when it is finally sent, and is measured from that day. A session skipped or abandoned without being started is set by the same rule at that moment. An open, never-started session carries null. No timer, message or state change depends on the flag |

### 12.2 Evaluation Criteria

- **SE-AC-1 to SE-AC-22, SE-AC-26 and SE-AC-27 are release blocking.**
  SE-AC-23 to SE-AC-25 are advisory under the rule carried from Phase 2: a
  recap, a status line or a slow reply is visible and recoverable, not silent
  and costly. SE-AC-26 protects the learner's course from an accidental
  ending and SE-AC-27 is data correctness, so both block. The IDs added in
  version 2 are appended, never renumbered, because tracking plans and tests
  cite them.
- SE-AC-5, SE-AC-12 and SE-AC-14 are the three that protect the learner's
  data and attention. A failure in any of them is a defect in the design, not
  a test to adjust.
- SE-AC-10 and SE-AC-19 exist because ADR 0011 puts a router in front of code
  that was tested without one. SE-AC-19 is characterisation and must run
  against the current suites unmodified.
- SE-AC-12 is written against the restates-concept-wipes-intake defect. Its
  phrase table must include every prefix that defect's heuristic matches.
- Flakiness is failure, as in earlier phases.

### 12.3 Automated Test Cases

**Unit, fast, no I/O**

1. SE-AC-10: the routing table, every event type against every state
2. SE-AC-11: the command table, every command in every state, with zero model calls
3. Study day to session mapping (ADR 0006 parameter 27) for 3, 7 and 12 topics across 7, 14 and 21 study days
4. First check-in date from an approval instant, across midnight local, across a UTC date boundary, and for a start date in the past (SE-AC-1)
5. Projected end date arithmetic under slips and pauses, with the approved end date fixed (SE-AC-6, SE-AC-7). Amended 2026-11-24: fixed means unchanged by slips and pauses; a re-plan's change to it is tested in weekly-replan
6. SE-AC-13: batch joining, including a slash command mid-batch
7. SE-AC-22: clock offset refusal in production

**Integration, fakes plus Postgres plus a temporary directory**

8. A three study day course end to end: three check-ins, three lessons, nine questions with feedback, one closing message (SE-AC-4, SE-AC-18)
9. SE-AC-2: ambiguous and affirmative replies at the check-in step
10. SE-AC-3: a topic with reading, a topic without, and a truncated extract, asserting zero search calls
11. SE-AC-5: `crash_mid_step` at each step in turn
12. SE-AC-6: a check-in timer firing with a session open, then late completion
13. SE-AC-7, SE-AC-8, SE-AC-9: pause and resume across two days, snooze with and without a slot left today, skip with reviews due
14. SE-AC-12: the adversarial phrase table at every step
15. SE-AC-14: run durations and per-run model call counts across test 8
16. SE-AC-15: a lowered run ceiling breached mid-session, then `/resume`
17. SE-AC-16: the three quiet hours cases on a manual clock
18. SE-AC-17: a free-form question at every step that has no open question
19. SE-AC-10: a planner continuation during a live course, and a session timer during an open planner session
20. SE-AC-19: the planner integration suite run through the router

**Static**

21. The import-linter contracts cover the session module, and the source-scan test includes it
22. `ALL_TABLES` includes every new Phase 3 table
23. SE-AC-20: the telemetry scrub list and taxonomy membership for every new event

**Added in version 2** (numbered on, so earlier references hold)

24. SE-AC-27, unit: the missed rule across a local midnight, a UTC date boundary, a snooze and a hold
25. SE-AC-26: confirm, decline, lapse after the window, and "yes" with a quiz question open
26. SE-AC-26: `/endcourse` with grading in flight, then the continuation runs and exits without effect
27. SE-AC-26: `/endcourse` while paused, with no live course, and during an open planner session

### 12.4 Edge Cases to Handle

| Edge case | Required behaviour |
| :---- | :---- |
| `/stop`, `/cancel` or `/abandon` during a live course | Not an abandon. The learner gets the list of course commands, which names `/endcourse` as the way to end the course |
| `/endcourse` twice before replying | The second request replaces the first and restarts the confirmation window. One closing message on "yes" |
| `/endcourse` during quiet hours | The confirmation and closing replies are exempt under ADR 0014, as replies to the learner's own message |
| The course file write fails during an ending | The step fails before the commit and is retried, per ADR 0010's write order. The course is not marked abandoned until the closing entry is written |
| An unknown slash command during a course | The list of course commands. Never stored as an answer |
| An answer arrives after `/skip` closed the session | Treated as chatter or a free-form question. Never graded against a closed session |
| The learner answers while grading of the previous answer is still running | Held as the answer to the next question only once that question has been sent. Before that it is chatter, and the learner is told feedback is on its way |
| Approval happens during quiet hours | The first check-in is scheduled normally, and its message is held if its slot falls inside the window |
| A check-in timer fires during a pause | No message. The timer is consumed and the schedule waits for `/resume` |
| The run budget pauses the course mid-question | The open question stays open. Grading of an answer already given resumes after `/resume` |
| Every topic has no reading | Every lesson is labelled unverified. The course still runs |
| The last session is skipped | The course still closes with one closing message |
| The clock offset is changed mid-course in development | Timers due in the jumped interval fire on the next tick, in order. No timer fires twice |
