---
type: adr
id: 0018
status: accepted
supersedes: null
related_feature: nudge-policy
created: 2026-11-24
---

# 0018. Nudges on a no-progress trigger, a swappable policy, and the `missed` pause

## Context

docs/plans/implementation_plan_nudge-policy_1.md requires one nudge a day for
up to three days on any open session without progress, an automatic pause
with reason `missed` at the end of day 3, a policy chosen by configuration,
and a log of every nudge with its policy ID. ADR 0017 makes nudges their own
owner with timer kind `nudge`.

The survey of 2026-11-24 found:

- There is no last-progress timestamp. `data.last_activity_at` changes on
  every message, chatter included.
- `paused_reason` has a database check allowing only `learner` and `spend`.
- `/later` and `/pause` cancel only `session` timers.
- `pick_on(course, day, purpose)` has no not-before argument and can return
  a time already past.
- The outbox holds a non-exempt message until quiet hours end and never
  drops it, so any drop rule must be applied before queueing.
- `/resume` with a session open at its check-in or a question re-sends
  nothing. After a `missed` pause that is the usual case.
- `MessageReason.NUDGE` exists and is unused.

## Options Considered

### A. Nudge timers carry their own validity and check it when they fire

Each `nudge` timer records the progress state it was set against. When it
fires, it re-reads the course and session and exits if anything changed.
The session engine also cancels `nudge` timers where it cancels its own.

### B. The session engine cancels nudge timers at every state change

- **Risk:** every present and future path that changes session state must
  remember to cancel. A missed path sends a wrong nudge.

### C. A periodic sweep over open sessions

- **Risk:** a new scheduling mechanism beside the timer table, with its own
  exactly-once story.

## Decision

**Option A**, with B's cancellation added on pause and course end as
housekeeping. Decided on 2026-11-24, following the user's choice of three
owners (ADR 0017).

1. **Policy package.** `wiser.nudge.policy` holds a pure interface: given a
   session's anchor, the nudges already sent for this stall, quiet hours and
   the current time, it returns the next nudge (level, due time), a pause
   (time), or nothing. Policies are registered by ID. The active ID is
   configuration (parameter 40, `escalating-daily-v1`). An unknown ID fails
   startup. Each policy owns its templates, one per firmness level.
2. **Progress.** Sessions gain `last_progress_at`, written by the session
   engine in the same write as leaving the first step, recording an answer,
   or a skip. Chatter and commands are not progress. The anchor day is the
   local date of the check-in's first delivery for an unstarted session and
   of `last_progress_at` for a started one.
3. **Scheduling.** When the session engine delivers a check-in or writes
   progress, it cancels the course's `nudge` timers and sets one for the
   next policy decision, in the same commit. This is the only nudge code in
   the session engine, behind one function from `wiser.nudge`.
4. **Fire-time guard.** A `nudge` timer exits without effect unless the
   course is live and active, the session is still open, `last_progress_at`
   is unchanged since the timer was set, and no `/later` snooze is pending.
   `/pause` and `/endcourse` also cancel `nudge` timers.
5. **Timing.** Nudge 1 is due at the anchor event plus parameter 38. If that
   is not before quiet hours begin on the anchor day, nudge 1 is dropped and
   logged, and the stall gets two nudges (decided 2026-11-24). Nudges 2 and
   3 take a slot from `pick_on`, which gains a `not_before` argument, on
   their day. With no slot left before quiet hours, the nudge is dropped and
   logged. Each stall gets up to three nudges; progress starts a new stall.
6. **Message.** The policy's template for the level, filled with the session
   number and topic, plus one model line (task slot `nudge_line`) under
   ADR 0017 decision 6. A failed, slow or unaffordable line means the
   template alone. Nudges are queued with reason `nudge` and are never
   quiet-hours exempt.
7. **Log.** A `nudges` table records policy ID, level, course, session,
   anchor day, due time, sent time, whether the model line was used, and the
   drop reason. It is the record Phase 6 reads.
8. **The `missed` pause.** At the end of day 3 a `nudge` timer with purpose
   `pause` pauses the course with reason `missed`. Migration 0005 widens the
   `paused_reason` check. Session, nudge and re-plan timers are cancelled.
   The notice is queued at the cutoff and released by the outbox when quiet
   hours end, at 08:00 by default (decided 2026-11-24). Paused days do not
   extend the effective end date.
9. **Resume from `missed`.** The session engine's `/resume` gains one branch
   for this reason only (decided by the user on 2026-11-24): at the next
   slot it re-sends the pending step, the check-in or the open question with
   the one-line recap of session-engine S2, and that delivery anchors a
   fresh cadence. It also queues a continuation to the re-plan owner
   (ADR 0019). Learner and spend resumes are unchanged.
10. **The `missed` flag is unchanged.** This trigger complements ADR 0011
    decision 4; it does not redefine `missed`, and the session-engine
    tracking plan keeps measuring the flag as defined.

## Consequences

**Positive**

- A stale nudge cannot be sent, whichever path changed the session.
- A second policy is a registration and a configuration value.
- The silent stall Phase 3 accepted is closed.

**Negative**

- Two related notions to document side by side: `missed` for measurement,
  no progress for nudging.
- The session engine gains four additive changes: `last_progress_at`, the
  scheduling call, cancelling `nudge` timers on pause and end, and the
  `missed` resume branch.
- A late check-in can leave no room for nudge 1.

**Obligations this creates**

- Migration 0005: `last_progress_at`, the `nudges` table, and the widened
  pause reason check.
- A test across three local days on the fake clock, including a restart
  between nudges and a dropped nudge 1.
