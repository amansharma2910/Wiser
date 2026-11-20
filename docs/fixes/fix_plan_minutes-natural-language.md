---
type: fix_plan
issue: minutes-natural-language
severity: medium
status: applied
related_feature: course-planner
linear_issue: null
created: 2026-11-21
updated: 2026-11-21
---

# Fix plan: the minutes-per-day answer is not understood in natural language

Severity is medium: intake is blocked for anyone who answers in hours, at the last question before a course is planned, but nothing is lost or corrupted and a bare number works.

## 1. Issue

Intake asks "How many minutes a day can you give it?". A reply of "1 hour a day. No days off" was answered with "I need a number of minutes a day, somewhere between 5 and 240. For example: 20." The reply was a clear answer and should have been read as 60 minutes.

Reproduced against the current `parse_minutes`:

| Reply | Result today |
|---|---|
| "1 hour a day. No days off" | refused |
| "an hour", "1.5 hours", "half an hour", "1h30", "2 hours" | refused |
| "45 mins", "90 minutes" | 45, 90 |
| "1000" | 100 (should be refused) |
| "30-45 minutes" | 30 |

## 2. Business Impact

The minutes question is the last step before the syllabus is planned, which is the first moment Wiser delivers value. Answering in hours is the most natural phrasing for any commitment of an hour or more, which is exactly the committed learner the product wants. Each refusal is friction at the point of highest drop-off risk, and the bot's reply reads as the product not listening.

## 3. Root Cause

`parse_minutes` (`backend/src/wiser/planner/state.py:96-104`) takes the first run of one to three digits (`MINUTES_PATTERN`, `state.py:52`) and range-checks it as minutes. It has no notion of units, number words, fractions or ranges, and no word boundary. The service routes the minutes field only to this function (`backend/src/wiser/planner/service.py:380-386`) with no model fallback, unlike concept, level and goal, which use `_extract_field`.

`_extract_field` cannot simply be reused: it returns any reply of 80 characters or fewer verbatim without a model call, returns raw text on `ModelError`, and yields a string, while five call sites in `service.py` do `int(intake.get("minutes_per_day", 20))` and `courses.minutes_per_day` is `integer not null`.

## 4. Chosen Strategy and Rationale

Strategy C, chosen by the user on 2026-11-21: read the minutes answer with the model, not a regex.

- A new method `_extract_minutes` in `service.py`, a sibling of `_extract_field`. It always calls the model (no short-reply shortcut) and never stores text.
- A new schema `IntakeMinutes { minutes: int, understood: bool }` in `schemas.py`, with 0 meaning not stated. Not nullable, because no existing schema sends a nullable field under strict structured output and a provider rejection would refuse every answer. No bounds in the schema: an out-of-range answer should produce the friendly re-ask, not a schema violation and re-ask loop.
- A new task slot `TaskSlot.INTAKE_MINUTES` in `models.py`. A dedicated slot rather than reusing `INTAKE_EXTRACTION`, because the test model fake keys scripted responses by slot and an unscripted call synthesises `understood=False`; sharing the slot would let a scripted minutes response be consumed by a long concept answer. Adding a slot needs no config change (the default model applies).
- A new system prompt `INTAKE_MINUTES_SYSTEM` in `prompts.py` with these rules:
  - Convert hours, decimals, number words and compounds to minutes ("1 hour" 60, "1.5 hours" 90, "half an hour" 30, "1h30" 90).
  - A range resolves to its midpoint, rounded to the nearest minute with halves rounded up ("30-45 minutes" is 38). Chosen by the user on 2026-11-21.
  - A weekly or monthly total with no daily figure is not understood, so the learner is asked again for a daily figure. Assumption, see section 6.
  - Ignore anything that is not about daily time (for example which days they are free).
- The 5 to 240 bounds stay in Python as a pure function `accept_minutes(minutes: int) -> int | None` in `state.py`, applied to the model's number. The model's output is not trusted for range.
- On `ModelError`, `understood=false`, or a number out of range (0 included), the reply is refused with `MINUTES_UNCLEAR`. Intake is unchanged.
- `MINUTES_UNCLEAR` is built from `MIN_MINUTES` and `MAX_MINUTES` and gains an hours example.
- `parse_minutes` and `MINUTES_PATTERN` are removed, not left dead.

Trade-off accepted: one short model call per course setup, including for a bare "20", in exchange for understanding any phrasing. The cost is bounded by the session's existing budget scope and ceiling.

Not chosen: A (unit-aware regex, least impact, no model cost, but brittle to long-tail phrasing) and B (regex with a model fallback, two code paths).

## 5. Affected Files

- `backend/src/wiser/planner/state.py`: remove `parse_minutes`, `MINUTES_PATTERN`; add `accept_minutes`.
- `backend/src/wiser/planner/service.py`: minutes branch of `_capture_intake` calls `_extract_minutes`; new `_extract_minutes`.
- `backend/src/wiser/planner/schemas.py`: `IntakeMinutes`.
- `backend/src/wiser/planner/prompts.py`: `INTAKE_MINUTES_SYSTEM`, `intake_minutes_prompt`.
- `backend/src/wiser/models.py`: `TaskSlot.INTAKE_MINUTES`.
- `backend/src/wiser/planner/copy.py`: `MINUTES_UNCLEAR`.
- `backend/src/wiser/cli.py`: `plan-course` scripts the reading of its own minutes answer when the model is the fake, so the harness still completes without a key.
- `backend/tests/unit/test_planner_unit_cases.py`: replace the `parse_minutes` cases with `accept_minutes` cases; add prompt and copy checks.
- `backend/tests/integration/test_planner_cases.py`, `backend/tests/support/planning.py`: script an `INTAKE_MINUTES` response wherever intake is walked; add the regression case.

## 6. Regression Risk

- Without an OpenRouter key the model is the fake, and an unscripted minutes reading comes back `understood=false`. `wiser plan-course` scripts its own reading and still completes (checked end to end on 2026-11-21). A manual Telegram conversation in development on the fake stalls at the minutes question; accepted, because everything the fake produces is synthesised anyway and a real key is needed for a meaningful run.
- Every integration test that walks intake now makes one more model call and must script it. Missing a script shows up as intake never completing, which fails loudly rather than silently.
- A model or provider outage now blocks the minutes step (the learner is asked again) where a bare number used to work offline. Mitigated by the gateway's existing retries; accepted as part of strategy C.
- Model misreads (for example a weekly figure read as daily) are bounded by the Python range check but not eliminated. The prompt rules and tests cover the known shapes.
- Assumption: weekly totals are refused rather than divided by seven, because the divisor depends on active days per week, which is not captured today (see Follow-ups).
- Behaviour change visible to users: "1000" is now refused instead of read as 100, and "30-45" becomes 38 instead of 30.

## 7. Test Plan

Unit (no database):
- `accept_minutes`: 5 and 240 accepted; 4, 241, 0 refused.
- `INTAKE_MINUTES_SYSTEM` states the midpoint rule and the hours conversion.
- `MINUTES_UNCLEAR` contains the configured bounds and an hours example.
- `IntakeMinutes` produces a strict schema the gateway accepts (every property required, no additional properties, minutes a plain integer).

Integration (real Postgres, fake model):
- The reported reply: "1 hour a day. No days off" with a scripted `{minutes: 60, understood: true}` is stored as `minutes_per_day = 60` and planning begins.
- `understood: false` sends `MINUTES_UNCLEAR` and leaves intake unchanged.
- A scripted 300 sends `MINUTES_UNCLEAR` (Python bound holds even when the model is wrong).
- A model failure on the minutes call sends `MINUTES_UNCLEAR` and stores nothing.
- The minutes call is made even for a short reply ("20"), and the reply text reaches the prompt.
- The existing planner suite passes with the minutes response scripted in `complete_intake`.

Manual: on the bot, answer the minutes question with "1 hour a day. No days off", "half an hour", "30-45 minutes" and "5 hours a week"; expect 60, 30, 38 and a re-ask.

CI gates: `ruff check`, `ruff format --check`, `lint-imports`, unit and integration suites.

## 8. Rollback Plan

Revert the fix commit. No migration, no stored data shape change: `minutes_per_day` remains an integer in intake and on the course row, so sessions and courses created under the fix stay valid after a revert.

## Follow-ups (out of scope for this fix)

- `fix_plan_restates-concept-wipes-intake.md`: a reply starting "no, " (for example "No, about an hour") during any intake step is read as a change of concept and clears intake (`state.py:107-115`, `service.py:373-377`). Chosen by the user to be a separate fix after this one.
- Active days per week: the user wants the learner's active-day preference captured (default every day; set a number only when the learner states one; "no days off" means every day). This changes intended behaviour (a new intake field, a course column, planner and copy changes) and is routed to interview-mode as a scope change to course-planner.
- documentation-mode: `docs/features/course-planner_doc.md` line 160 (state.py description) and section 4 near line 280 ("A short intake answer is taken at face value") need updating once this is applied.
