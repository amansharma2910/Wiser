---
type: fix_plan
issue: course-dates-anchored-at-planning-start
severity: high
status: verified
related_feature: session-engine
linear_issue: null
created: 2026-11-21
updated: 2026-11-21
---

# Fix plan: course dates are anchored to planning start, check-ins to approval

Severity is high: the completion north star counts sessions by the approved
end date, and this defect moves that date earlier than any session can land
by however long approval took, so the business metric is wrong from the
first session without the learner doing anything late.

## 1. Issue

A course's start and approved end dates come from the day planning began,
while its first check-in comes from the day of approval. A draft approved two
days after planning started marks session 1 as two days slipped before it is
sent, and every later session lands at least two days past the approved end
date. `/status` and each session's closing message report the course as late
from day one.

A second trigger: the start date uses the UTC date. In the default timezone,
Asia/Kolkata, planning between local midnight and 05:30 produces a start
date of local today, while the first check-in is local tomorrow.

## 2. Business Impact

The completion rate, sessions completed by the effective end date over
planned sessions, loses one session per day of approval latency. Manual test
18's compressed course would measure slip against dates that are off. The
learner sees a projected end later than the approved one before starting.

## 3. Root Cause

`_begin_planning` (`backend/src/wiser/planner/service.py`) stores
`start_date` once, as the UTC date at planning start plus one day, with
`setdefault`, so nothing re-anchors it, not `/revise` and not approval.
`_step_commit` writes the start and end dates from it, and the session engine
dates every session from the stored start date. ADR 0011 recorded the UTC
problem and worked around it for the first check-in only
(`SlotPicker.first_checkin`), which is why the two now disagree. No test
pinned the old anchor, and every integration test runs in UTC, so neither
trigger was exercised.

## 4. Chosen Strategy and Rationale

**B, one source of truth**, chosen by the user on 2026-11-21 over re-dating
at approval alone and over a session-engine-only correction.

- A pure helper, `next_local_day(now, tz)` in `planner/state.py`, gives the
  day after an instant in the configured timezone.
- `_begin_planning` uses it for the provisional start date shown in the
  syllabus.
- `_step_commit` re-anchors the start date to the day after approval with
  the same helper, recomputes the end date from it, and stores it on the
  planner record and the course.
- `SlotPicker.first_checkin` reads the course's stored start date instead of
  computing its own, so the first check-in and the planned dates agree by
  construction, even if the hand-off runs after local midnight.
- The syllabus states that dates count from approval and that the
  confirmation gives the final ones (user choice, 2026-11-21). Topic lines
  keep their study-day number, which never changes. `syllabus_versions`
  keeps the rendered text as the historical record.
- ADR 0011 decision 8 gains a note: the first check-in is the course start
  date, and the course start date is set at approval in local time.

## 5. Affected Files

- `backend/src/wiser/planner/state.py`: `next_local_day`
- `backend/src/wiser/planner/service.py`: `_begin_planning`, `_step_commit`
- `backend/src/wiser/planner/copy.py`: the provisional-dates line
- `backend/src/wiser/session/slots.py`: `first_checkin`
- `docs/adr/0011-session-machine-and-event-router.md`: the note
- Tests in `backend/tests/integration/test_session_cases.py` and the unit suite

## 6. Regression Risk

Low. Every consumer (course file, confirmation, `/status`, projected end,
completion) reads the stored dates, so correcting them corrects all of them.
At 7 active days and same-day approval in UTC the dates are unchanged, so
existing planner tests hold. Existing course rows are left as they are; no
real course has run.

## 7. Test Plan

1. A syllabus approved two days after planning: the course starts the day
   after approval, the first check-in is on the start date, and session 1's
   planned date equals its delivery date (no slip).
2. Planning and approval at 00:30 local in Asia/Kolkata (19:00 UTC the day
   before): the start date and the first check-in are both local tomorrow.
3. The end date stays start plus calendar length minus one.
4. `next_local_day` across a local midnight and a UTC date boundary.
5. The syllabus carries the provisional-dates line.
6. The full suite passes.

**Verified 2026-11-21.** Cases 1 to 3 and 5 are
`TestCourseDatesAnchorAtApproval` in
`backend/tests/integration/test_session_cases.py`, case 4 is
`TestNextLocalDay` in `backend/tests/unit/test_session_unit_cases.py`, and the
full suite passes at 878. Lint, format, import contracts and the secret scan
are clean.

## 8. Rollback Plan

Revert the fix commit. No schema change. A course approved under the fix
keeps its approval-anchored dates after a rollback, which is the correct
value either way.
