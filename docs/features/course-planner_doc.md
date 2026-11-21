# Feature: Course Planner

Phase 2 of Wiser. Implemented 2026-11-20 against
docs/plans/implementation_plan_course-planner_1.md (v1, approved), with
ADR 0007, ADR 0010 and the Phase 2 amendment to ADR 0006.

## What It Does

A user names a concept, answers four questions, and receives a syllabus: a
timeline, topics and subtopics, and a read list drawn from material that was
actually retrieved and checked. If the estimate runs past three weeks the
agent says so and offers three real ways out. Nothing is persisted as a course
until the user approves it.

This is the first phase that produces user-facing value, and the first whose
output quality is a matter of judgement rather than correctness.

## Status Against the Plan

| Group | Count | Implemented |
| :---- | :---- | :---- |
| Must (M1 to M16) | 16 | 16 |
| Should (S1 to S4) | 4 | 4 |
| Could (C1, C2) | 2 | 0. A worked example in the syllabus and user-supplied links are both additive and neither was needed to close an acceptance criterion |
| Acceptance criteria (CP-AC-1 to CP-AC-17) | 17 | 17 automated. The live end-to-end run in success criterion 11 needs three credentials that do not exist yet |
| Automated test cases (1 to 24) | 24 | 24, realised as 162 tests across unit, integration and static, plus 11 added by the minutes fix on 2026-11-21 |
| v2: Must (M17 to M19) and amendments (M2 to M6, M15) | 9 | 9, built 2026-11-21 |
| v2: acceptance criteria (CP-AC-18 to CP-AC-29) | 12 | 12 automated. The live check against the real minutes and extraction slots is manual test 28 |
| v2: automated test cases (1 to 13) | 13 | 13, realised as 69 tests in `tests/unit/test_planner_active_days_unit_cases.py` and `tests/integration/test_planner_active_days_cases.py` |

### Version 2: active days per week

Built 2026-11-21 against docs/plans/implementation_plan_course-planner_2.md
and ADR 0016.

- **Capture.** Active days lives in `planner_sessions.intake` under
  `active_days`, outside `INTAKE_ORDER`, so it is never asked and never moves
  the turn index. A short level, goal or `/setup` reply that matches
  `DAY_KEYWORDS` (`planner/state.py`) goes to the extraction slot instead of
  being stored verbatim, and `IntakeAnswer.active_days` carries the count.
  The minutes reply always reaches the model, and `IntakeMinutes` gains
  `active_days` and `per_week`. Both fields are defaulted for parsing and
  required in the request; `strict_schema` strips the defaults because strict
  providers reject them. `accept_active_days` drops anything outside 1 to 7,
  and the latest statement wins.
- **Arithmetic.** `daily_minutes` spreads a weekly total over the days
  studied, halves rounded up, before `accept_minutes` applies the bounds.
  `calendar_days` gives `ceil(study days x 7 / active days)`, and
  `weeks_of` is now the only weeks calculation: the length check, the
  syllabus header and `course_created.planned_weeks` all read it.
  `end_date` and the length check take calendar length.
- **Display.** `scheduled_day` stays a study-day index. `study_day_date`
  spreads it across the calendar length for display only, so the syllabus
  reads "study day 3, 2026-12-04" and the markdown "Starts on study day 3
  (2026-12-04)". At 7 days a week every date equals v1's.
- **A replayed `/setup` that mentions days** is compared on the command as
  typed (`session.data["setup_concept"]`), because the model condenses the
  concept and a replay condensed differently must still read as a replay.
- **Deliberately changed tests:** the minutes prompt no longer refuses weekly
  totals, the two intake schemas gain fields, and the intake telemetry set
  includes `active_days`.

## Implementation Detail

### The step machine, which is the whole design

One worker run performs exactly one bounded planner step, commits its result
through `RunOutcome.writes`, and writes a continuation event straight into the
inbox. The worker's existing one second poll picks it up about four seconds
later.

ADR 0007 decision 2 measured the alternative: a timer costs 0 to 64 seconds of
pure scheduling latency, about 34 on average, because a timer row becomes an
inbox event only on the next 60 second scheduler tick. A six step plan chained
that way spends three and a half minutes waiting on the clock before any model
time. CP-AC-10 is the only thing holding that argument to account, and it
asserts a median handoff under 10 seconds measured from the `runs` table.

The steps:

```
collect_intake ──> estimate ──> research (one topic per run) ──> draft
                      |                                            |
                      v (over three weeks)                         v
            await_length_choice                                 present
                      |                                            |
          narrow / split re-estimate, proceed continues            v
                                                           await_approval
                                                                   |
                           approve ──> commit_course ──> done      |
                           revise ──> draft (version + 1) <--------+
```

Since Phase 3, `commit_course` also copies `chat_id`, the run budget scope
and the run ceiling onto the course, and enqueues a continuation owned by the
session engine (`{owner: session, purpose: start}`) in the same commit. That
continuation is the whole hand-off: the session engine schedules the first
check-in, and the planner learns nothing about sessions. The confirmation
message now says the first check-in will follow, instead of promising a later
phase.

**Dates are set at approval** (2026-11-21,
docs/fixes/fix_plan_course-dates-anchored-at-planning-start.md). The start
date shown in the syllabus is provisional, from the day after planning began
in local time, and the syllabus says so. `commit_course` re-anchors it to the
day after approval through `next_local_day` in `planner/state.py` and
recomputes the end date. Before the fix the start date was the UTC date at
planning start plus one day and never moved, so a draft approved late, or a
plan made between local midnight and the UTC offset, put every session behind
before the first one was sent.

`await_length_choice` and `await_approval` are the two steps that end a run
without enqueueing a continuation, because what they are waiting for is a
person. Everything else chains.

### What stops a run running long

Two guards, at different levels. The gateway declines to start a retry that
cannot finish inside the remaining step deadline, and the step body is wrapped
in `asyncio.timeout(planner_step_budget_seconds)`. A timeout is absorbed like
any other vendor failure: recorded on the planner record, retried on the
planner's own schedule, and the event completes normally.

The guard is in the planner rather than in the worker on purpose. A
worker-level timeout would abort the whole run including its commit, losing
the batch to the lease, which is worse than the problem it solves.

### Vendor failures never leave the handler

ADR 0007 decision 6. Before Phase 2 this did not matter: a pure handler fails
for programming reasons. With network I/O inside a run, an escaping failure
would release the batch, the one second poll would reclaim it, and five
attempts would be gone in about five seconds, dead-lettering the user's
message during a thirty second provider outage.

So `_execute_step` catches `ModelError`, `SearchError`, `CourseFileError`,
`TimeoutError` and `OSError`, records the attempt, and schedules a retry timer.
Separately, and independently useful, the worker's own event retry path gained
the backoff it never had, reusing the outbox schedule per ADR 0006 parameter
14.

### Domain writes, and the third list

`RunOutcome` gained `writes`, a list of `DomainWrite(op, payload)` applied by
the worker inside the transaction that already commits the outbox write, the
timer write, the event completion and the run record. The rejected alternative
was handing the handler a connection, which would let a planner write escape
that boundary.

Every op is idempotent, which is what M11 requires and what makes M10 safe:
with I/O inside a run, a crash can now land between an external effect and the
commit. Course creation is keyed on the session rather than on the run, topics
on `(course_id, position)`, read list items on `(session_id, url_canonical)`,
syllabus versions on `(session_id, version)`. A step that runs twice produces
one of each.

The handler reads freely and writes only this way. Reads cannot escape a
transaction boundary; writes can.

### The two stores, and the order they are written in

ADR 0010. Postgres holds the structured spine and markdown holds the
narrative, and the split in section 5 of the plan is normative rather than
advisory. The file is written **before** the Postgres commit, inside the step.
Three cases cover it:

- A failed file write fails the step before it commits, so the two can never
  disagree in the direction that matters.
- A crash between the file write and the commit leaves a file with no
  committed row, which is inert and is overwritten when the step retries.
- A retried step after a model call produces different prose, and that is
  acceptable precisely because the file is narrative: the committed row
  decides what the course is.

`render_course_markdown` is a pure function of its arguments, which is what
makes the retry honest. The update log in particular is rendered from entries
accumulated on the planner record rather than appended to the file, because a
read-modify-write would duplicate a line on every retry.

### One conversation, one course, enforced by the database

Two partial unique indexes, both on a constant expression so they permit
exactly one row:

- `planner_sessions_one_open_idx`, over the four open statuses.
- `courses_one_live_idx`, over `active` and `paused`. Paused is included
  because a course paused on the spend ceiling is still the user's course, and
  permitting a second one while it waits would be the same defect wearing a
  different status.

The code refuses with an explanation; the index is what makes the refusal a
fact rather than a convention.

### LangGraph, honestly

ADR 0007 decision 3. A graph is built per step from the planner record and
discarded at the end of it, with no checkpointer, so the planner record is the
only source of truth and there is one commit authority. The checkpointer was
rejected because it runs on psycopg, contradicting ADR 0002's asyncpg
discipline, and because it commits on its own schedule inside a transaction
the worker already owns.

What it does today is small and the ADR says so: three named nodes, prepare,
call and shape, with explicit edges. What it buys is that a step which fails
says which phase failed, and that Phase 3's branching session flow arrives
against code that anticipated it.

## Key Files and Entry Points

| File | Holds |
| :---- | :---- |
| `backend/src/wiser/planner/service.py` | The step machine: routing, the steps, pause and resume, failure handling |
| `backend/src/wiser/planner/state.py` | Pure arithmetic: intake order, commands, the minutes bounds (`accept_minutes`), the length check, the revision cap, chunking |
| `backend/src/wiser/planner/markdown.py` | `render_course_markdown`, pure |
| `backend/src/wiser/planner/files.py` | The only filesystem code in the system. Atomic writes, startup check |
| `backend/src/wiser/planner/schemas.py` | The six structured outputs (`CourseEstimate`, `SyllabusDraft`, `ReplyClassification`, `IntakeAnswer`, `IntakeMinutes`, `SetupIntent`), with the topic and subtopic bounds |
| `backend/src/wiser/planner/prompts.py` | Every prompt, in one place, never logged |
| `backend/src/wiser/planner/copy.py` | Everything the planner says to the user |
| `backend/src/wiser/planner/graph.py` | The per-step LangGraph |
| `backend/src/wiser/worker/handler.py` | The seam. Routes an event to the planner or to the Phase 1 behaviour |

Operator entry point: `wiser plan-course --concept X` drives a whole course
through the real worker with no Telegram, answering its own questions, and
prints every message and the resulting rows. Without an OpenRouter key it runs
on the fake model and scripts the reading of its own minutes answer, because
an unscripted reading comes back as not understood.

## Interfaces and Contracts

### Handler (`worker/handler.py`)

```python
async def handle(events, *, clock, run_id=None, correlation_id=None) -> RunOutcome
```

**This changed in Phase 2 and the change is the point.** Phase 1's handler was
pure and synchronous. The transaction boundaries have not moved: what sits
between them now includes network I/O that can fail.

A handler constructed with no planner behaves exactly as Phase 1 did. That is
not a convenience: it is what lets a worker be built with no vendor credential
at all, and it is what CP-AC-16 asserts has not changed.

### Ownership since Phase 3

The router in `worker/handler.py` (ADR 0011 decision 1) now decides which
machine owns an event before the planner sees it. `takes` claims only
continuations whose `owner` is `planner` or missing, and text reaches the
planner first only while `has_open_session` is true. With no planner session
and no live course, text still reaches the planner, which starts a course on
`/setup` or a classified request and otherwise hands it to Phase 1.

### DomainWrite (`models.py`)

A closed set of ops (seven for the planner, twenty-two with Phase 3's),
dispatched through `_DOMAIN_WRITERS` in `repository.py`. An unrecognised op raises, failing the run loudly rather than
dropping a write.

### Planner (`planner/service.py`)

```python
def context(outcome, **kwargs) -> PlannerContext
async def has_open_session(ctx) -> bool
async def takes(event, ctx) -> bool
async def handle(event, ctx, *, now) -> bool
async def finish(ctx, *, now) -> None
```

The session is loaded once per run, mutated by every event in the batch, and
written once. A batch legitimately holds a user message and a continuation
together, because `claim_batch` takes everything claimable, and ADR 0007
decision 8 writes for that case rather than against it. It is also what makes
CP-AC-9 pass.

## Traceability Matrix

| ID | Where |
| :---- | :---- |
| M1 | `_capture_intake`, `next_question`, `_extract_minutes`, `accept_minutes`, state on `planner_sessions.intake` |
| M2 | The `courses` table and `courses_one_live_idx` |
| M3 | The `topics` and `subtopics` tables |
| M4 | `render_course_markdown`, `CourseFiles.write` |
| M5 | `_step_estimate`, `_length_choice`, `CourseEstimate.narrower_concept` and `split_sequence` |
| M6 | `copy.syllabus`, which names unsourced topics |
| M7 | `_approval_reply`, `intent_from_command`, `ReplyClassification` |
| M8 | `SAVE_SYLLABUS_VERSION` and `SUPERSEDE_SYLLABUS_VERSIONS` |
| M9 | `_execute_step`, `_queue_continuation`, the `internal` event source |
| M10 | `Handler.handle` is async; `Worker._execute` awaits it |
| M11 | Every domain write is keyed on the session rather than the run |
| M12 | `planner/graph.py`, rebuilt per step, no checkpointer |
| M13 | `_abandon`, `CANCEL_TIMERS` (filtered to the `planner` kind since ADR 0011) |
| M14 | Every persisted model result goes through `gateway.structured` |
| M15 | Fourteen events in `telemetry/base.py` |
| M16 | One `budget_scope` per session, carried onto the course row |
| S1 | `chunk_message`, below the adapter's 4096 character truncation |
| S2 | `/status`, `copy.status_line` |
| S3 | Reminder and expiry timers from `_step_present` |
| S4 | `wiser plan-course` |

| ID | Verified by |
| :---- | :---- |
| CP-AC-1 | A new worker and handler mid-intake; the conversation resumes at the right question |
| CP-AC-2 | All three paths driven: narrow re-estimates, split plans only the first, proceed continues |
| CP-AC-3 | `courses.over_three_weeks_ack` and `oversize_path` after the proceed path |
| CP-AC-4 | Every link in the syllabus traced back to an accepted row; an empty topic named |
| CP-AC-5 | Every shared fact compared between the spine and the file |
| CP-AC-6 | "looks good" approves; a 0.4 confidence reply produces a question |
| CP-AC-7 | Three revisions succeed, the fourth is refused, superseded versions retained |
| CP-AC-8 | Run durations from the `runs` table, plus a hung step cut off at the budget |
| CP-AC-9 | A `/status` injected mid-plan, answered before the syllabus is queued |
| CP-AC-10 | Median handoff gap from the `runs` table |
| CP-AC-11 | `crash_mid_step` armed: one course, one syllabus message, unique idempotency keys |
| CP-AC-12 | `crash_after_markdown` armed: the orphan is overwritten byte for byte; a failed write commits nothing |
| CP-AC-13 | Abandon: no course, no pending timers, two cancelled, no pending continuation |
| CP-AC-14 | Refusals from both ends, plus both unique indexes asserted directly |
| CP-AC-15 | A syllabus produced at 23:00 is held, and planning does not wait |
| CP-AC-16 | The characterisation suite, written against the synchronous handler and unchanged since |
| CP-AC-17 | One reminder, no second reminder, then expiry |

## Deviations From the Plan

### 1. The estimate carries the narrow and split proposals

Rather than two further model calls at the moment the warning is shown.
`CourseEstimate` always returns `narrower_concept` and `split_sequence`; they
are ignored unless the course runs long. One call is cheaper than three, and
M5 requires narrowing to produce something concrete rather than an invitation
to try again. The cost is a slightly larger estimate response on every course.

### 2. The length choice is matched, not classified

M7 requires the syllabus reply to be classified through the gateway, and it
is. The narrow, split or proceed choice is matched against commands and plain
words instead, and an unrecognised reply asks again. The three options are
named in the message the user is replying to, so the ambiguity that makes
classification necessary for approval is not present here, and a model call
per choice would be spent for nothing.

### 3. The schedule is computed, not asked for

`schedule_days` spreads topics across the estimated days in code. A model
would occasionally get the arithmetic wrong, and a wrong schedule is the kind
of error a reader notices and loses confidence over.

### 4. A short intake answer is taken at face value, except the minutes

`_extract_field` only calls the model when a reply is longer than 80
characters or contains a question mark. "beginner" needs no extraction, and
the common case costs nothing. This covers concept, level and goal.

The minutes answer is the exception, since
docs/fixes/fix_plan_minutes-natural-language.md (2026-11-21). "1 hour" is as
short as "20" and means something else, so every minutes reply goes to the
model through `_extract_minutes` on its own slot, `intake_minutes`, and comes
back as `IntakeMinutes { minutes: int, understood: bool }`, with 0 meaning not
stated. The model converts units and resolves a range to its midpoint
("30-45 minutes" is 38); a weekly or monthly total with no daily figure is not
understood. `accept_minutes` then applies the 5 to 240 bounds in code, so a
misread never reaches a syllabus prompt. A failed call, an unclear reply or an
out of range number stores nothing and asks again with `MINUTES_UNCLEAR`. The
cost is one short model call per course setup.

A manual Telegram conversation in development on the fake model stalls at the
minutes question, because nothing scripts the reading. Tests script it with
`script_minutes` in `tests/support/planning.py`, and `complete_intake` takes
an `after_intake` hook so a fault armed for planning does not land on the
minutes call.

### 5. A replayed `/setup` re-seeds rather than being captured

Not a deviation from the plan so much as a case it did not anticipate. The
session row commits outside the run transaction, because the partial unique
index can only enforce one open conversation against a committed row. A crash
in that window leaves the `/setup` message claimable again, and capturing the
replay as an intake answer would store the literal command as the concept. A
replayed `/setup` re-seeds idempotently, and an unrecognised command during
intake is answered rather than stored. Three integration tests cover it. A
`/setup` naming a different concept clears the answers given for the old one
(added by the restates-concept-wipes-intake fix).

### 6. `wiser plan-course` drives the real worker

S4 asks for a command that plans a course end to end with fakes. It could have
called the planner steps directly and been shorter. Driving the real worker
against the real database means what it exercises is the step machine rather
than a parallel implementation of it, which is the only version worth having
for tuning prompts.

## Pointers for Developers

- **One step per run is a rule, not a tendency.** A user message that moves
  the plan forward enqueues a continuation rather than running the next step
  inline. Running two steps in one run would break CP-AC-8 and CP-AC-9
  together.
- **A continuation names the step it expects.** If the session has moved on,
  the continuation is stale and is ignored. That is what makes a redelivered
  internal event a no-op, and the inbox cannot deduplicate it because an
  internal event carries no `update_id`.
- **Everything durable goes on `outcome.writes`.** If you reach for a
  connection in the planner to write something, the boundary that makes a
  partial run impossible has just been bypassed.
- **The markdown file is never the point of record.** Postgres is. The file
  can be deleted and regenerated; a course row cannot.
- **`copy.py` is the only place the agent speaks.** Keep message text out of
  `service.py`: the step logic is where the correctness lives and it should be
  readable as such.
- **Every message is plain text.** The Telegram adapter sends no
  `parse_mode`, so `**`, `---` or `-` bullets reach the learner literally.
  Structure comes from blank lines, numbering and `•` bullets.
  `DRAFT_SYSTEM` asks the model for plain text for the same reason, and
  `TestPlannerMessagesArePlainText` guards the syllabus and the length
  warning. The course file from `planner/markdown.py` is a file, not a
  message, and stays Markdown.

## Defect Found After Implementation

**The course volume arrived owned by root, and Phase 2 would not start under
Compose.** ADR 0010 listed the non-root uid in the Dockerfile as a
consequence of adding filesystem code, and nothing acted on it. Docker
initialises a new named volume from whatever the image has at the mount
point, ownership included; the image had nothing there, so the volume was
created root-owned while the process runs as uid 10001. `ensure_writable`
then refused to start the app, which is the check working rather than
failing.

The image now creates `/var/lib/wiser/courses` owned by its own user before
dropping privileges, and a static test asserts the Dockerfile, the Compose
mount and the `WISER_COURSE_FILES_DIR` default all name the same path. Three
places have to agree, and nothing else would have caught them drifting.

**An existing deployment needs `docker volume rm wiser_course_files` once.**
Docker never re-initialises a volume that already has content, so rebuilding
the image alone does not fix a volume created before this change.

**The syllabus arrived on Telegram as raw Markdown** (2026-11-21,
docs/fixes/fix_plan_telegram-plan-markdown.md). `syllabus()` and `length_warning()`
in `copy.py` wrote `**bold**`, `---` rules and `-` bullets, and the adapter
has always sent plain text, so the learner saw the symbols. Both functions now
write plain text, with a blank line where each rule was and `•` for
subtopics. Bold was given up rather than turning on `parse_mode=HTML`, which
would have touched every outbound message and turned an escaping slip into a
dead-lettered message.

**A reply starting "No, " or "actually" wiped intake** (2026-11-21,
docs/fixes/fix_plan_restates-concept-wipes-intake.md). A prefix heuristic,
`restates_concept`, treated any reply beginning "actually", "no, ",
"instead", "change that" or "scratch that" as a restated concept at any
question after the first. It cleared every answer and stored the reply as
the concept, so "No, about an hour" at the minutes question became the
course's title. The heuristic is removed, and no reply to a question ever
clears intake. Changing concept mid-intake is done with `/setup <concept>`:
`_seed_concept` clears level, goal and minutes when the concept actually
changes, and leaves them alone on a replay of the same concept. This brings
the planner in line with ADR 0011 decision 3.

## Open Obligations

1. **The live end-to-end run**, success criterion 11 and manual tests 11
   through 15. It needs a Telegram bot token, an OpenRouter key and an Exa key.
2. **The backup and restore drill, re-executed against both artifacts.**
   ADR 0010 made a complete restore two artifacts rather than one, and AC-20's
   claim is stale until the drill has been run against the pair. `backup.sh`
   and `restore.sh` were extended; the drill itself needs a deployed stack.
3. **Prompt quality is unmeasured.** Every automated test runs against a fake
   whose output is synthesised or scripted. Nothing in the suite says whether
   a real syllabus is any good, and manual test 11 is the first time anyone
   finds out.
