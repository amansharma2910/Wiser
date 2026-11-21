---
type: fix_plan
issue: restates-concept-wipes-intake
severity: high
status: verified
related_feature: course-planner
linear_issue: null
created: 2026-11-21
updated: 2026-11-21
---

# Fix plan: a reply starting "No, " or "actually" wipes intake

Severity is high: an ordinary reply loses every intake answer and turns the
learner's sentence into the course's concept, which then reaches the
syllabus, the course file name and the course row, and course-planner v2
makes the trigger phrasing likelier.

## 1. Issue

During intake, `/setup Postgres`, "beginner", "ship a feature", then "No,
about an hour" at the minutes question stores "No, about an hour" as the
concept, discards the level, goal and minutes, and asks for the level again.
Found during the minutes fix and recorded as roadmap item 11.

## 2. Business Impact

The learner loses their answers and, if they carry on, approves a syllabus
titled with their own reply. The course row, slug, markdown heading and
every prompt carry the bad concept. Course-planner v2 adds active days per
week, so replies such as "No, weekdays only" become a natural way to answer.
ADR 0016 named this fix as a precondition for v2.

## 3. Root Cause

`restates_concept` (`backend/src/wiser/planner/state.py`) matches replies
beginning "actually", "no, ", "instead", "change that" or "scratch that". In
`_capture_intake` (`backend/src/wiser/planner/service.py`), a match at any
question after the concept clears `session.intake` and redirects the reply
to the concept field, where a short reply is stored verbatim. "actually" and
"instead" have no delimiter, so "Actually I'm a beginner" and "Instead of
theory, practice" trigger it too. Even the intended case is wrong:
"actually, make it Rust" is stored word for word as the concept.

The heuristic was introduced with the step machine in commit 81413ab. It
does not meet v1 section 12.4 ("the collected fields reset to the extent the
new concept invalidates them"), because it clears everything without
checking that a new concept is present. ADR 0011 decision 3 rules out prefix
heuristics of this kind for Phase 3. No test exercised the wipe.

## 4. Chosen Strategy and Rationale

**Remove the heuristic**, chosen by the user on 2026-11-21 over narrowing the
trigger or stripping the prefix.

- `restates_concept` and its call in `_capture_intake` are deleted. No reply
  to an intake question ever clears intake.
- Changing the concept mid-intake is done with `/setup <new concept>`, which
  already reaches `_seed_concept`. When the new concept differs from the one
  captured, `_seed_concept` now clears level, goal and minutes, so two topics
  are never mixed. Re-sending the same concept changes nothing, which keeps
  the replay idempotence the function documents.
- This is the smallest change that removes the whole class of false
  positives rather than tuning a word list, and it brings the planner in
  line with ADR 0011.

## 5. Affected Files

- `backend/src/wiser/planner/state.py`: remove `restates_concept`
- `backend/src/wiser/planner/service.py`: remove the wipe in
  `_capture_intake`; reset dependent fields in `_seed_concept` on a changed
  concept
- `backend/tests/unit/test_planner_unit_cases.py`: remove the two tests that
  pinned the prefix check (deliberate)
- `backend/tests/integration/test_planner_cases.py`: regression tests

## 6. Regression Risk

Low. The removed path had no test and no intended caller besides the
heuristic. The one behaviour lost is restarting intake by typing "actually,
X", which never worked as intended. `/setup X` during intake previously kept
level, goal and minutes when the concept changed. It now clears them, which
is what v1 section 12.4 asks for. The existing test
`test_a_setup_command_repeated_during_intake_is_not_an_answer` already
expects no level after a second `/setup`.

## 7. Test Plan

1. "No, about an hour" at the minutes question stores 60 minutes (scripted)
   and keeps the concept, level and goal.
2. "Actually I'm a beginner" at the level question is stored as the level,
   and the concept is unchanged.
3. `/setup <a different concept>` after level and goal clears both and asks
   for the level again.
4. `/setup <the same concept>` replayed after level is captured keeps the
   level.
5. The full suite passes.

**Verified 2026-11-21.** Tests 1 to 4 are automated in
`backend/tests/integration/test_planner_cases.py` and pass, with the full
suite at 539 passed: 541 before, less the six parametrised cases that pinned
the prefix check, plus four regression cases. Lint, format,
import contracts and the secret scan are clean. No live-bot check is needed:
the change is in deterministic routing, and the regression cases drive the
real worker.

## 8. Rollback Plan

Revert the fix commit. No schema, data or configuration change is involved,
and open planner sessions carry no state that depends on it.
