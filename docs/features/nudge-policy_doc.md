# Nudge Policy

Plan: docs/plans/implementation_plan_nudge-policy_1.md (v1, approved). ADRs
0017 and 0018, ADR 0006 Part 5 (parameters 38 to 40). Built 2026-11-24 on
`feat/accountability`, unshipped, and not yet run against the real vendors.

## What It Does

An open session with no progress gets one nudge a day, firmer each day, for
up to three local days. If there is still no progress by the end of day 3,
the course pauses with reason `missed` and the learner is told how to resume.
A session started and left partway through the quiz is nudged the same way,
counted from the last answer. Any progress (a ready reply, an answer, a skip)
ends the cadence. `/resume` from a `missed` pause re-sends the waiting step at
the next slot and starts a fresh cadence. Every nudge, sent or dropped, is
logged with the policy that produced it, and the policy is chosen by
configuration.

## Status Against the Plan

| Group | Count | Implemented |
| :---- | :---- | :---- |
| Must (M1 to M14) | 14 | 14 |
| Should (S1, S2) | 2 | 2: `/status` names the next reminder and when a missed pause would follow; `wiser nudge-log` prints every nudge, sent or dropped (built 2026-11-24, second pass) |
| Could (C1) | 1 | 0 |
| Acceptance criteria NP-AC-1 to 16 | 16 | 15 automated, NP-AC-11 (crash exactly-once) included since the second pass. NP-AC-10 is automated for the refusal of an unknown ID and the registry, not for a full swapped-policy run. NP-AC-16 (copy) is advisory and manual (test 29) |
| Shared criteria P4-AC-1 to 9 | 9 | 9 automated: P4-AC-2 as one parametrised routing table, P4-AC-6 as migration 0005 up, down and up on a scratch database |

## Implementation Detail

- **The trigger** (ADR 0018 decision 2). `learning_sessions.last_progress_at`
  is written by the session engine when a session leaves its first step, on
  every answer, and on a skip. `LearningSession.anchor_at` is the latest of
  the first delivery, the last progress, and `data["nudge_anchor_at"]`, which
  a resume sets without counting as progress. The `missed` flag is untouched.
- **Arming** (decision 3). `nudge.schedule.arm` is the only nudge code the
  session engine calls: at check-in delivery, on progress, on a learner or
  spend resume, and at a re-send after a `missed` resume. It cancels the
  course's `nudge` timers and sets nudge 1 at the anchor plus parameter 38.
- **The owner** (`Nudger`). Handles every `nudge` timer. The guard exits
  unless the course is active, the session is still open at a waiting step
  (check-in or question), and its anchor is the one the timer was set
  against. A pending `/later` snooze re-arms the same level after the snoozed
  check-in. A session busy writing a lesson or grading re-arms an hour later.
- **Timing** (decision 5). Nudge 1 is due at the anchor plus 2 hours; nudges
  2 and 3 take a slot picker slot on their day (`pick_on` gained
  `not_before`). A nudge that would land off its own local day or inside
  quiet hours is dropped and logged, because the outbox only holds. After
  level 3 a `pause` timer is set for local midnight at the end of day 3.
- **The message.** The policy's template for the level plus one model line
  (`nudge_line`), checked against the run budget first. Spend at the
  ceiling, a model error or a timeout means the template alone; the course is
  never paused by a nudge. Queued with reason `nudge`, never quiet-hours
  exempt.
- **The pause** (decision 8). Status `paused`, reason `missed`; `session`,
  `nudge` and `replan` timers cancelled; a pending re-plan proposal lapses;
  the notice is queued at the cutoff and released when quiet hours end; one
  reported-log line in the course file. `spend_paused_seconds` is untouched,
  so there is no end-date credit.

## Key Files and Entry Points

| File | Holds |
| :---- | :---- |
| `backend/src/wiser/nudge/policy.py` | `NudgePolicy`, `EscalatingDaily` (`escalating-daily-v1`), the registry (`register`, `get_policy`, `UnknownPolicyError`) |
| `backend/src/wiser/nudge/schedule.py` | `arm`, `disarm`, `stall_key`, `NUDGE_TIMER_KIND` |
| `backend/src/wiser/nudge/service.py` | `Nudger`: the guard, sending, dropping, scheduling the next level, the `missed` pause |
| `backend/src/wiser/session/service.py` | `_arm_nudges`, `_progress`, `_end_stall`, `_wind_down`, `_resend_due`, and the `missed` branch of `_resume` |
| `backend/src/wiser/factories.py` | `build_phase_four`, which resolves the policy at startup |

## Interfaces and Contracts

- **Timer kind `nudge`**, payload `course_id`, `session_index`, `anchor_at`,
  `purpose` (`level` or `pause`) and `level`.
- **Table `nudges`**: one row per level per stall, keyed on
  `(course_id, session_index, stall_key, level)`, with policy ID, anchor
  kind (`unstarted` or `stalled`), anchor day, due and sent times, drop
  reason and whether the model line was used.
- **Settings**: `WISER_NUDGE_FIRST_DELAY_HOURS` (2) and
  `WISER_NUDGE_POLICY_ID` (`escalating-daily-v1`; an unknown ID refuses
  startup).
- **Telemetry**: `nudge_sent`, `nudge_dropped`, `stall_ended`,
  `course_paused_for_missed`, `nudge_guard_exited`.

## Deviations From the Plan and Tracking Plan

- `stall_id` in telemetry is the stall's anchor instant, not the id of its
  first nudge timer as the tracking plan says. It is deterministic, so a
  retried run logs the same stall once.
- The guard has a `busy` reason the plan did not name: no nudge while Wiser
  itself is writing a lesson or grading, re-armed an hour later.
- The pause notice is also written to the course file's reported log, as
  every other pause is (memory-layer M2).

## Known Limits

- A late check-in can leave no room for nudge 1, so that stall gets two
  nudges.
- Closed on 2026-11-24: a `missed` pause applied by this owner now holds for
  a learner message later in the same batch. The router passes the owner's
  course changes to the session engine (`SessionEngine.observe`), and the
  owner's change wins at commit.

## Pointers

Start at `Nudger.handle` and `_guard`, then `EscalatingDaily`.
`wiser nudge-log` (in `backend/src/wiser/cli_accountability.py`) prints the
log for the live course or `--course N`. The
integration cases in `backend/tests/integration/test_nudge_cases.py` walk the
three-day cadence on the manual clock; manual tests 29, 30 and 36 do the
same with the real gateway.
