---
type: adr
id: 0016
status: accepted
supersedes: null
related_feature: course-planner
created: 2026-11-21
---

# 0016. Active days captured through a keyword prefilter, and estimates read as study days

## Context

Course-planner v2 (docs/plans/implementation_plan_course-planner_2.md) adds
active days per week to intake without a new question, and derives every
calendar figure from it. Two open questions were left to architecture-mode,
and the survey found the constraints that shape both.

- **Short replies skip the model.** Level and goal replies of 80 characters
  or fewer with no question mark are stored verbatim
  (`planner/service.py`, `_extract_field`). "Weekdays only" inside a short
  goal reply is never read by anything. The concept from `/setup` is stored
  raw with no extraction.
- **The minutes reply always reaches the model** on its own slot,
  `intake_minutes`, with the `IntakeMinutes` schema. Its prompt currently
  refuses weekly totals and tells the model to ignore which days the
  learner is free. Both lines contradict v2.
- **Schemas are strict.** Every property is required in the request schema,
  and the fake model synthesises a minimum value for any unscripted integer.
  A new field needs a default and a zero sentinel for "not stated", as
  `IntakeMinutes.minutes` already uses.
- **Weeks are computed in three places** (`state.py`, `copy.py` and the
  `course_created` telemetry), and all three must move to calendar time
  together.
- **`estimated_days` is called "calendar days"** in the estimate prompt,
  which was only true while every learner studied daily.
- **`scheduled_day` stays a study-day index** (ADR 0011 amendment). Calendar
  dates are derived for display only.

## Options Considered

### Detection outside the minutes reply

- **A. A deterministic parser plus the minutes model.** A small pure parser
  reads day phrases from every reply at no cost, and the minutes call returns
  active days for its own reply. No added calls. Phrasing outside the
  parser's patterns is missed.
- **B. A keyword prefilter that sends short replies to the model.** A short
  reply containing a day keyword is no longer stored verbatim. It goes to
  the existing extraction slot, whose schema gains active days. The model
  handles phrasing a parser would miss. Each such reply costs one extraction
  call, and the stored answer becomes the model's condensed value rather
  than the learner's words.
- **C. The minutes reply only.** Simplest, but drops v2 success criterion 6,
  which keeps days stated in an earlier reply.

### What `estimated_days` means

- **A. Reinterpret it as study days.** The column keeps its name. The prompt
  asks for study days, one session each, and calendar length is derived. One
  new column, `courses.active_days`, defaulting to 7.
- **B. Rename it and store calendar days too.** More explicit, but touches
  the repository, CLI, markdown, tests and Phase 2 feature docs, and stores a
  derived value.

## Decision

**Detection B and estimate A**, chosen by the user on 2026-11-21. Detection B
was chosen over the recommendation, A, accepting an extraction call on short
replies that mention days in exchange for the model's reading of phrasing.

1. **A keyword prefilter decides when a short reply goes to the model.** A
   level or goal reply that would otherwise skip the model is sent to the
   extraction slot when it contains a day keyword: `weekday`, `weekend`,
   `daily`, `every day`, `days off`, `day off`, `days a week`,
   `days per week`, `times a week` or `a week`, matched case-insensitively
   on word boundaries. A reply without one is stored verbatim exactly as
   today, so the common case adds no call. Longer replies already reach the
   model and need no prefilter.
2. **`IntakeAnswer` gains `active_days`**, an integer where 0 means not
   stated, with a Pydantic default of 0 so existing scripts stay valid. The
   extraction prompt asks for it only when the learner states a count or one
   of the plan's phrases (M17).
3. **The concept from `/setup` is checked with the same prefilter.** A
   matching `/setup` line is sent to extraction for both the concept and the
   days. A non-matching one is stored raw as today.
4. **`IntakeMinutes` gains `active_days`** (0 means not stated) **and
   `per_week`** (true when the stated figure is a weekly total), both
   defaulted. The model reports what the learner said. Code does the
   arithmetic: a weekly figure is divided by active days (the value stated
   in this reply, else the latest captured, else 7), rounded half up, then
   held to the existing 5 to 240 bounds by `accept_minutes`. The two
   contradicting prompt lines are replaced.
5. **Values outside 1 to 7 are ignored**, keeping the current value (open
   question 2 stays as the plan assumes). The latest valid statement wins.
6. **Active days live on the planner record's intake as a non-question
   field.** It is not added to `INTAKE_ORDER`, because that order drives
   which question is asked next and `turn_index`.
7. **`courses.active_days`** is added as `smallint not null default 7` with a
   check of 1 to 7, in migration `0003`. Phase 3's schema takes `0004`
   onward. Existing courses read as 7 and keep their dates.
8. **`estimated_days` means study days.** The estimate prompt asks for study
   days, one session per study day. Calendar length is
   `ceil(estimated_days x 7 / active_days)`, computed by one pure function in
   `planner/state.py`. The end date, the length check, the weeks figure in
   the summary and the `course_created` telemetry all read it, replacing the
   three separate calculations.
9. **Copy and markdown state active days next to the daily time**, and show
   topic start days as dates derived from the study-day index, so a course
   at 5 days a week reads in the calendar the learner will live through.

## Consequences

**Positive**

- Days stated anywhere in intake are captured, including phrasing a parser
  would not anticipate, and the arithmetic stays pure and testable.
- No call is added for a learner who never mentions days, which is the
  common case and the v2 cost requirement.
- One calendar-length function ends the three-way drift in weeks figures.

**Negative**

- A short reply that mentions days now costs an extraction call (Haiku-class
  pricing, a fraction of a cent) and is stored as the model's condensed
  value rather than verbatim.
- A model failure on such a reply falls back to the raw text for the field
  and leaves active days unchanged, so days stated in that one reply are
  lost. The summary shows the value used, so `/revise` can correct it.
- The keyword list is a second place where day phrasing is encoded. A
  missed keyword is a silent default of 7.

**Obligations this creates**

- The restates-concept-wipes-intake defect wipes all intake on replies
  beginning "No, " or "actually", and v2 makes such replies likelier ("No,
  weekdays only"). The user chose to fix it through fix-mode before v2 is
  built.
- Tests that pin the two-field schemas, the weekly-total refusal and weeks
  on raw days change deliberately, and each change is named in the QA
  section.
- The Phase 3 slot picker reads `courses.active_days` (ADR 0006
  parameter 26).
