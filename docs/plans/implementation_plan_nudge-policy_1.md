---
type: implementation_plan
feature: nudge-policy
version: 1
status: approved
unplanned: false
linear_issue: null
created: 2026-11-24
updated: 2026-11-24
---

# Implementation Plan: Nudge Policy

**Version 1.** Phase 4 of Wiser, per PRD section 9.3 and roadmap milestone M4.
The first of three Phase 4 plans, built in PRD order: nudge-policy, then
docs/plans/implementation_plan_weekly-replan_2.md, then
docs/plans/implementation_plan_material-verifier_1.md (decided by the user on
2026-11-24). It reads the sessions that
docs/plans/implementation_plan_session-engine_2.md produces and the `missed`
flag that plan defines (M19).

## 1. Problem Statement

Sessions stay open until answered, and the next check-in is held while one is
open (session-engine M7). Phase 3 accepted the consequence in writing: a
check-in the learner never answers stops the course silently until they
return. A session started and then abandoned partway through the quiz stalls
the same way. Nothing in the system reacts to either case. The `missed` flag
is recorded, and nothing reads it.

PRD section 5.3 requires escalating nudges for missed sessions, an automatic
pause after three missed days, and a cadence held in a separate policy module
driven by configuration, with each nudge logged under its policy ID so that
cadences can be A/B tested in Phase 6 without changing the agent.

## 2. Business Objective and End Goal

**Objective:** protect course completion (at least 70 percent of planned
sessions completed by the approved end date), which is the metric a silent
stall damages most. A learner who forgets one check-in currently loses every
day until they remember on their own.

**End goal for this phase:** an open session with no progress gets one nudge
a day, firmer each day, for up to three days. If there is still no progress
by the end of the third day, the course pauses with reason `missed`, and the
learner is told how to resume. Every nudge is logged with the policy that
produced it, and the cadence can be replaced by configuration alone.

## 3. Users and UX

One learner, over Telegram. A session delivered on day 1 and never touched:

1. **Day 1, evening.** Nudge 1, gentle: a fixed template naming the session
   number and topic, plus one model-written line about the topic. "Day 4,
   Backpropagation, is still waiting for you. ..."
2. **Day 2.** Nudge 2, firmer, same structure.
3. **Day 3.** Nudge 3, firmest, and it says the course will pause at the end
   of the day if the session is not picked up.
4. **End of day 3.** The course pauses. One message, delivered when quiet
   hours end, says the course is paused because three days passed without
   progress, and that `/resume` restarts it. On resume, the waiting check-in
   or question comes back at the next slot, and the weekly-replan feature
   proposes a re-plan that fits the remaining days (see that plan).

A session started and then left partway through the quiz gets the same
cadence, counted from the day of the last answer.

Any progress (a ready reply, an answer, a skip) stops the cadence at once.
No nudge is ever sent during quiet hours, and none is exempt under ADR 0014,
because a nudge is a message Wiser starts.

## 4. Functional Requirements

### Must

| ID | Requirement |
| :---- | :---- |
| M1 | **No-progress trigger.** The cadence runs for any open session with no progress. Progress is the session leaving its first step, or any answer, skip or ready reply after that. The anchor day is the local day of the check-in's first delivery for an unstarted session (ADR 0006 parameter 36) and the local day of the last progress for a started one. Day 1 is the anchor day. Any progress ends the current cadence. A later stall starts a new cadence anchored on the day of that progress. |
| M2 | **The `missed` flag is unchanged.** M1 is the nudge policy's own trigger and does not redefine `missed` (ADR 0011 decision 4, session-engine M19). The flag keeps its meaning and its metric. See section 9 for the trade-off. |
| M3 | **Default cadence.** Nudge 1 on day 1, nudge 2 on day 2, nudge 3 on day 3, at rising firmness, so up to three nudges per stall. Nudge 1 is sent a set delay after the anchor event (proposed parameter 38). Nudges 2 and 3 are sent at a slot from the slot picker on their day (preferred window, fixed-slot fallback, ADR 0015). A nudge whose time would fall inside quiet hours moves to the next allowed time on the same local day, and is dropped if none remains. Dropped nudges are logged with the reason. |
| M4 | **Automatic pause.** If the session has no progress by the end of day 3, the course pauses with a new pause reason, `missed`. Session timers and pending nudge timers are cancelled, as `/pause` does today. The pause takes effect at the cutoff. Its notice is queued then and released by the outbox when quiet hours end, through the existing hold. Paused days do not extend the end date, the same as a learner pause. |
| M5 | **Resume.** `/resume` from a `missed` pause re-sends the pending step at the next slot: the check-in, or the open quiz question with the one-line recap of session-engine S2. That delivery anchors a fresh cadence. Learner and spend resumes are unchanged (session-engine M9). The resume also signals the weekly-replan feature to propose a re-plan. Proposing, merging with the weekly re-plan, and approval belong to weekly-replan. Resume never waits on that approval. Decided by the user on 2026-11-24, because without the re-send a session waiting at its check-in would stall silently again. |
| M6 | **Policy module.** The cadence lives in one module behind a narrow interface. Given a session's progress history, the nudges already sent, quiet hours and the current time, it returns the next nudge (level, due time) or a pause decision. It reads no other state and sends nothing. The active policy is chosen by configuration, by policy ID, with no code change. The default policy is `escalating-daily-v1` (proposed parameter 40). |
| M7 | **Nudge copy.** Each nudge is a fixed template per firmness level, owned by the policy, filled with the session number and topic, plus one model-written line tied to the topic. The model line is generated through the OpenRouter gateway within the 120 second step budget. |
| M8 | **Template-only fallback.** If the model call fails, times out, is refused by the gateway, or the run budget is at its ceiling (checked before the call), the nudge is sent with the template alone, and the course is never paused for spend. A nudge is never delayed or dropped because the model line is unavailable. The fallback is logged. |
| M9 | **Suppression.** No nudge while the course is paused for any reason, while a `/later` snooze is pending (the snoozed check-in is re-delivered as session-engine M10 says, and the anchor day does not move), or after the course is complete or abandoned. Every nudge timer checks this when it fires and exits without effect if anything changed. Pausing and ending also cancel pending nudge timers. Resuming starts a fresh cadence (M5). |
| M10 | **Nudge log.** Every nudge, sent or dropped, is recorded in Postgres with policy ID, firmness level, course, session, anchor day, due time, sent time, whether the model line was used, and the drop reason if any. This is the record Phase 6 experiments read. |
| M11 | **Exactly-once.** Nudges ride the existing timer and outbox. A crash at any point neither sends a nudge twice nor skips one, under the same guarantee as session-engine M6. A nudge timer that fires after progress, a pause or an ending exits without effect. |
| M12 | **Routing.** Nudges add no command and no free-text interpretation. A reply to a nudge is routed exactly as a reply to the pending session step (session-engine M13). |
| M13 | **Telemetry.** Nudge scheduled, sent, dropped, and course paused for missed, with policy ID and firmness level. Never message content. The taxonomy is owned by metrics-mode. |
| M14 | **Fakes.** The whole flow, including the clock across three local days, runs against the fake gateway, fake calendar and fake channel, with no network calls. |

### Should

| ID | Requirement |
| :---- | :---- |
| S1 | `/status` shows the next pending nudge, if any, and how many days remain before an automatic pause. |
| S2 | A CLI command that prints the nudge log for a course, including dropped nudges and their reasons. |

### Could

| ID | Requirement |
| :---- | :---- |
| C1 | Use the course's active days per week (course-planner v2) to skip nudges on days the learner said they do not study. |

### Won't (this phase)

A/B assignment between policies (Phase 6). Editing the cadence on the
dashboard (Phase 5). Nudges for anything other than an open session, such as
an unapproved syllabus or re-plan. Nudges through any channel but Telegram.

## 5. Non-Functional Requirements

- **Quiet hours:** zero nudges and zero pause notices sent during quiet hours.
  No exemption applies.
- **Cost:** at most one model call per nudge, so at most three per stall, on
  the course's run budget (ADR 0012 amendment of 2026-11-24).
- **Step budget:** building and queueing a nudge fits inside one 120 second
  step.
- **Timer accuracy:** nudges fire within 5 minutes of their due time, as for
  every timer (PRD section 8.2).
- **Swappability:** a second policy can be added and selected without
  touching the session engine, the router or the outbox.

## 6. Inputs and Outputs

**Inputs:** session state and progress timestamps, the course's pause state,
quiet hours, slot picker slots, the active policy ID from configuration, and
the topic name and stored reading for the model line.

**Outputs:** nudge messages through the outbox, nudge timers, nudge log rows,
a course pause with reason `missed` and its notice, a resume signal to
weekly-replan, and telemetry events.

## 7. Success Criteria

1. A session left untouched gets exactly three nudges on three consecutive
   local days, none in quiet hours, and the course pauses at the end of day 3
   with reason `missed`.
2. Any progress stops the cadence, and no nudge timer fires with effect
   afterwards.
3. A session started and left mid-quiz gets the same cadence, anchored on the
   day of the last answer.
4. With the model unavailable, all three nudges are still sent, as templates.
5. Switching the policy ID in configuration changes the cadence with no code
   change, and the log records the new ID.
6. Restarting the worker mid-cadence neither duplicates nor loses a nudge.

## 8. Failure Handling and Fallbacks

| Failure | Behaviour |
| :---- | :---- |
| Model call fails, times out, or would breach the ceiling | Template only (M8). Logged. |
| Calendar unavailable for nudges 2 and 3 | Fixed slot, as for check-ins (ADR 0015). |
| Nudge time falls in quiet hours | Moved within the day, or dropped and logged (M3). |
| Unknown policy ID in configuration | Startup fails with a clear error. A typo must not silently disable nudges. |
| Worker down across a cutoff | On restart, overdue nudge timers fire once. A pause whose cutoff has passed is applied once, and its notice respects quiet hours. |
| Course paused or ended while a nudge is queued | The nudge exits without effect (M11). |

## 9. Non-Goals

Carried forward from PRD section 1: multiple users, more than one course at a
time, payments, long-running subjects, a native mobile app, and any component
from TheAgentic library. Also out of scope: Phase 6 experiments, dashboard
settings, voice, and changes to the `missed` definition.

**One trade-off, recorded rather than glossed.** The user chose to nudge a
session stalled partway through the quiz the same way as one never started.
ADR 0011 decision 4 defines `missed` as not started by the end of the
delivery day, and both the session-engine plan and its tracking plan measure
that. Two routes were open: redefine `missed`, which is a session-engine
scope change (version 3, metric history broken), or give nudges their own
no-progress trigger. This plan takes the second, smaller route (M1, M2). The
cost is two related notions, "missed" for measurement and "no progress" for
nudging, which must be documented side by side. This mode does not edit
ADR 0011, ADR 0006, the PRD, or the session-engine tracking plan.
Architecture-mode records the trigger as an ADR 0011 amendment or a new ADR,
and adds the proposed parameters to ADR 0006.

## 10. Open Questions

None open. Resolved on 2026-11-24:

1. **Nudge 1 delay.** Parameter 38, 2 hours after the anchor event. A nudge 1
   with no room before quiet hours is dropped and logged, so that stall gets
   two nudges.
2. **Which budget pays for the model line.** The course's run budget, checked
   before the call (ADR 0017 decision 6).
3. **Per-stall or per-session cap.** Per stall. Progress starts a new stall
   with its own three nudges.
4. **Pause notice timing.** Queued at the cutoff and released when quiet
   hours end, at 08:00 by default.
5. **Parameters.** ADR 0006 parameters 38 to 40.

## 11. Chosen Approach

Decided in architecture-mode on 2026-11-24. ADR 0017 (owners, routing,
spend) and ADR 0018 (nudges), with ADR 0006 Part 5. The user chose a nudge
owner of its own over nudges inside the session engine.

- **Owner.** A new package, `wiser.nudge`, with timer kind `nudge` and
  continuation owner `nudge`. `wiser.nudge.policy` is pure: policies are
  registered by ID, own their templates, and are selected by configuration.
- **Progress.** Sessions gain `last_progress_at`, written by the session
  engine on leaving the first step, each answer, and a skip.
- **Scheduling.** On check-in delivery and on each progress write, the
  session engine cancels the course's `nudge` timers and sets the next one,
  through one function from `wiser.nudge`, in the same commit.
- **Fire-time guard.** Each `nudge` timer re-reads the course and session
  and exits unless nothing changed. `/pause` and `/endcourse` also cancel
  `nudge` timers.
- **Timing.** `pick_on` gains a `not_before` argument. Drop decisions are
  made before queueing, because the outbox holds and never drops.
- **Pause.** A `nudge` timer with purpose `pause` applies reason `missed`.
  Migration 0005 widens the `paused_reason` check and adds the `nudges`
  table and `last_progress_at`.
- **Resume.** The session engine's `/resume` gains a `missed` branch that
  re-sends the pending step and queues a `resumed` continuation to the
  re-plan owner.
- **Outbox.** Nudges use `MessageReason.NUDGE` and are never quiet-hours
  exempt.

## 12. QA

Defined in qa-mode on 2026-11-24. Test strategy as in Phase 3: the fake
gateway, calendar, memory and channel adapters, Postgres, a temporary course
directory, and the injectable clock, so the suite runs offline with no keys.
Manual tests use the dev-only clock offset (`WISER_CLOCK_OFFSET_HOURS`) to
cross local days.

**The release rule carries over from Phases 2 and 3.** Correctness,
exactly-once delivery, quiet hours, spend, privacy and fallbacks block
release; copy quality is advisory. Four edge cases were promoted to blocking
by the user on 2026-11-24: progress racing a nudge, local day boundaries, an
approval racing a lapse (weekly-replan), and clashing pending requests
(shared).

**This section also holds the shared Phase 4 criteria** (P4-AC), which
cover ADR 0017 for all three Phase 4 plans. The weekly-replan and
material-verifier QA sections cite them rather than repeat them.

### 12.1 Acceptance Criteria

| ID | Criterion | Pass condition |
| :---- | :---- | :---- |
| NP-AC-1 | The default cadence runs over three local days | A check-in delivered at 19:00 and never answered gets nudge 1 at 21:00 on day 1, nudge 2 at a slot picker slot on day 2 and nudge 3 at a slot on day 3. Nudge 3 says the course will pause at the end of the day. Three `nudges` rows exist with policy ID `escalating-daily-v1` and levels 1, 2 and 3 |
| NP-AC-2 | The course pauses at the end of day 3 with reason `missed` | At local midnight after day 3 the course is paused with reason `missed`. No `session`, `nudge` or `replan` timer is pending for the course. The notice is queued at the cutoff and sent when quiet hours end. `spend_paused_seconds` is unchanged, so the effective end date gains no credit |
| NP-AC-3 | Progress stops the cadence | A ready reply, an answer or `/skip` after nudge 1 means no nudge 2 is sent and no pause follows. Any `nudge` timer that fires afterwards exits with no message and no log row marked sent |
| NP-AC-4 | A session stalled mid-quiz gets the same cadence | A session started and answered once, then left, gets nudges anchored on the local day of the last answer. Its `missed` flag is set by the Phase 3 rule alone (false if it was started on its delivery day) |
| NP-AC-5 | A new stall starts a new cadence | Progress on day 2 followed by silence gives a fresh cadence of up to three nudges anchored on day 2, and no pause at the end of the original day 3 |
| NP-AC-6 | A nudge 1 with no room is dropped | With the anchor at 21:30 and quiet hours from 22:00, nudge 1 is not sent and its row records the drop reason. Nudges 2 and 3 are still sent, and the pause still follows day 3 |
| NP-AC-7 | Nudges respect quiet hours with no exemption | No nudge is sent inside quiet hours. No nudge row in the outbox is flagged exempt. Nudges 2 and 3 are never scheduled before the current time |
| NP-AC-8 | The template stands alone when the model line cannot be had | With the gateway failing, timing out, or the run budget at its ceiling, every nudge is sent as its template with `model_line_used` false, and the course is not paused. At the ceiling the gateway receives zero calls for the nudge |
| NP-AC-9 | Nudges are suppressed while they should be | No nudge is sent while the course is paused for any reason, while a `/later` snooze is pending, or after the course is completed or abandoned. After `/pause` or `/endcourse`, no `nudge` timer is pending for the course |
| NP-AC-10 | The policy is swapped by configuration | With a second test policy configured, its cadence runs and every log row carries its ID, with no code change. An unknown policy ID refuses startup with a clear error |
| NP-AC-11 | Nudges and the pause happen exactly once | With `crash_mid_step` armed at the nudge send step and at the pause step, a restart produces one nudge per level, one pause and one notice |
| NP-AC-12 | `/resume` from a `missed` pause re-sends the waiting step | At the next slot the pending check-in is re-sent, or the open question is re-sent after the one-line recap. A fresh cadence is anchored on that day. One `replan` continuation with pause reason `missed` is queued. A learner or spend resume re-sends nothing, as in Phase 3 |
| NP-AC-13 | Progress racing a nudge never produces a nudge after progress | With progress committed while a `nudge` timer is firing, in either order, no nudge is sent whose send time is after the recorded progress. Blocking edge case |
| NP-AC-14 | Day boundaries are local | The anchor day and the end of day 3 are computed in the configured timezone. The cadence is correct across a UTC date boundary and across a daylight saving change in both directions. Blocking edge case |
| NP-AC-15 | Nudge telemetry carries no content | Every nudge event is in the taxonomy, and no property holds message text, a topic name or a model line |
| NP-AC-16 | Nudge copy reads right | Against the real gateway, the model line is about the topic, and the three levels read as rising in firmness without hostility. Advisory, judged in manual test 29 |
| P4-AC-1 | Timer kinds are routed explicitly | `nudge`, `replan` and `verifier` timers reach their owners. A timer of any unlisted kind is logged and alerted as a routing error and never reaches Phase 1. `checkin`, `noop` and `soak` still reach Phase 1 |
| P4-AC-2 | Text routing follows ADR 0017 decision 3 | A table of message type against state (pending request, command, open quiz question, check-in pending, proposal pending, question-like text, chatter) routes each case to the owner the ADR names, in its order |
| P4-AC-3 | Only the newest pending request stands | `/endcourse` while a verify confirmation is pending clears the confirmation, and the reverse. A "yes" then confirms only the newest request. A "yes" sent after its request was replaced confirms nothing it was not asked about. Blocking edge case |
| P4-AC-4 | No Phase 4 call pauses a course for spend | Every Phase 4 model and search call carries the course's run scope. At a lowered run ceiling, each Phase 4 feature degrades as ADR 0017 decision 6 specifies, the gateway receives zero Phase 4 calls, and the course stays active |
| P4-AC-5 | A classifier hands back exactly once | A message a classifier finds nothing for reaches the session engine once, with the same outcome as if the gate had not matched |
| P4-AC-6 | Migration 0005 is reversible | It applies to a database holding Phase 3 data and reverses cleanly, and the `paused_reason` check accepts `missed` only after it |
| P4-AC-7 | The new packages are fenced | Import-linter contracts hold: no Phase 4 package imports another, and none imports `session/service.py`. Every new table is in `ALL_TABLES`, every new package in the source scans, and every new task slot registered |
| P4-AC-8 | The suite runs offline | The full automated suite passes with no credentials and no network access |
| P4-AC-9 | Phase 3 behaviour is unchanged | The Phase 3 suites pass unmodified, apart from the session-engine criteria amended on 2026-11-24 for re-plans (SE-AC-6, SE-AC-24) |

### 12.2 Evaluation Criteria

- **Blocking:** NP-AC-1 to NP-AC-15 and P4-AC-1 to P4-AC-9. NP-AC-16 is
  advisory: copy is visible and recoverable, not silent and costly.
- NP-AC-3, NP-AC-9 and NP-AC-13 protect the learner from a wrong nudge, the
  failure most likely to make nudges feel broken. A failure in any of them is
  a design defect, not a test to adjust.
- IDs are appended, never renumbered, because tracking plans and tests cite
  them. Flakiness is failure.

### 12.3 Automated Test Cases

**Unit, fast, no I/O**

1. The `escalating-daily-v1` policy: decisions for every day and level, a dropped nudge 1, and the pause (NP-AC-1, NP-AC-2, NP-AC-6)
2. Anchor and end-of-day arithmetic across a UTC date boundary and both daylight saving changes (NP-AC-14)
3. Policy registry: a second policy selected by ID, and an unknown ID rejected (NP-AC-10)
4. The routing table for every message type and state (P4-AC-2), and the timer kind table (P4-AC-1)

**Integration, fakes plus Postgres plus a temporary directory**

5. An untouched session across three local days on the fake clock, ending in a `missed` pause (NP-AC-1, NP-AC-2, NP-AC-7)
6. Progress after nudge 1, after nudge 2, and racing a firing timer (NP-AC-3, NP-AC-13)
7. A stall mid-quiz, and a second stall after progress (NP-AC-4, NP-AC-5)
8. A failing gateway, a timing-out gateway, and a lowered ceiling (NP-AC-8, P4-AC-4)
9. Pause, snooze, completion and `/endcourse` during a cadence (NP-AC-9)
10. `crash_mid_step` at the nudge send and pause steps (NP-AC-11)
11. `/resume` from `missed` at the check-in step and with a question open, and from learner and spend pauses (NP-AC-12)
12. Pending request clashes in both orders (P4-AC-3)
13. Classifier handback for both classifiers (P4-AC-5)
14. Migration 0005 up and down on a seeded Phase 3 database (P4-AC-6)
15. The Phase 3 suites run unmodified (P4-AC-9)

**Static**

16. Import-linter contracts, `ALL_TABLES`, source scans and task slot registration (P4-AC-7)
17. Telemetry taxonomy membership and the scrub list for every nudge event (NP-AC-15)

### 12.4 Edge Cases to Handle

| Edge case | Required behaviour |
| :---- | :---- |
| A check-in held while an earlier session is open | No cadence for the held one. The open session's cadence runs |
| The learner sends only chatter or commands during a stall | Not progress. The cadence continues |
| `/later` after nudge 1 | Suppressed until the snoozed check-in is re-delivered. The anchor day does not move |
| The worker is down across the end of day 3 | On restart the pause is applied once, and its notice respects quiet hours |
| The configured timezone changes mid-course | Days are computed in the timezone in force when each timer is set. No nudge fires twice |
| A course is approved late in the evening and its first check-in falls the next day | The cadence anchors on the delivery day, not the approval day |
