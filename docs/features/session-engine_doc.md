# Session Engine

Plan: docs/plans/implementation_plan_session-engine_2.md (v2, approved). ADRs
0011 (with its amendment), 0012, 0014 and ADR 0006 Part 4. Built 2026-11-21,
unshipped, and not yet run against the real vendors.

## Phase 4 Changes (2026-11-24)

Phase 4 built three owners beside this engine (docs/features/nudge-policy_doc.md,
weekly-replan_doc.md, material-verifier_doc.md). What changed here, all
additive:

- **The approved end date can now move**, but only when the learner approves
  a re-plan, fitted from today and capped at 3 days past the first approval in
  total (session-engine v2 M8 as clarified, ADR 0019). Slips and pauses still
  never move it.
- **Progress is recorded** in `last_progress_at` (leaving the first step, an
  answer, a skip), and the engine arms nudges through `nudge.schedule.arm` at
  check-in delivery, on progress and on a resume.
- **Pause, spend pause, completion and ending** also cancel `nudge` and
  `replan` timers and lapse a pending re-plan proposal (`_wind_down`).
- **A third pause reason, `missed`**, set by the nudge owner. `/resume` from
  it schedules a `resend` timer that re-sends the waiting step at the next
  slot and anchors a fresh cadence. Every resume also queues a `resumed`
  continuation to the re-plan owner; approval queues `started`.
- **The `missed` flag is still never acted on by this engine.** The weekly
  summary reads it to count days missed.
- **Routing**: text during a live course now reaches this engine only after
  the Phase 4 gates (see the router below). A message a Phase 4 classifier
  hands back arrives as an `inbound` continuation and enters `_handle_text`.
- **The review cap** is `courses.review_cap` when a re-plan has raised it
  (3), else parameter 28.
- **`/endcourse`** clears a verifier pending request, so the newest request
  stands.
- **`/status`** adds the next reminder and when a missed pause would follow,
  a pending plan change, the next weekly summary and how far the end date can
  still move (nudge-policy and weekly-replan S1).
- **`observe(ctx, changes)`**: the router hands this engine the course
  changes a Phase 4 owner made earlier in the same batch, so a missed pause
  or a pending request holds for later events, and the owner's change wins
  at commit.

## What It Does

An approved course becomes daily sessions over Telegram. On each study day a
check-in names the day, the topic and the expected time, then waits. A ready
reply brings a short lesson written from the topic's stored reading, with its
link, or a lesson labelled as not drawn from a verified source. Three
questions follow one at a time (multiple choice, explain it back, applied),
then any due reviews, each with feedback before the next. The session closes
with its score and the next check-in time, and the course closes once every
planned session is completed or skipped, or when the learner ends it.

Sessions stay open until answered. An open session holds the next check-in,
so the schedule slides against the approved end date, which only an approved
re-plan can move (Phase 4). The
learner controls the course with `/status`, `/pause`, `/resume`, `/later`,
`/skip`, `/endcourse` (confirmed by "yes" within 10 minutes) and free-form
questions about the topic.

## Status Against the Plan

| Group | Count | Implemented |
| :---- | :---- | :---- |
| Must (M1 to M19) | 19 | 19 |
| Should (S1 to S3) | 3 | 3: `/status`, the return recap, and `wiser run-session` |
| Could (C1, C2) | 2 | 0. A closing review session and lesson length scaled to minutes were not needed for any criterion |
| Acceptance criteria SE-AC-1 to 27 | 27 | 24 automated. SE-AC-23 (recap) is implemented without its own test, SE-AC-25 (feedback latency) needs the real gateway (manual test 18), and SE-AC-19 is the unchanged planner and handler suites passing through the router |

## Implementation Detail

### The router (ADR 0011 decision 1)

`worker/handler.py` decides one owner per event before any machine sees it. A
continuation goes to the machine named in its `owner` (missing means
planner). A timer goes by kind: `planner`, `session`, anything else to Phase
1. `/timer` always goes to Phase 1. Other text goes to the planner while it
has an open session, else to the session engine while a course is live, else
to the planner (which may start a course) and then Phase 1. An event whose
owner has no machine is logged as a routing error and skipped.

**As extended in Phase 4** (ADR 0017): timers of kind `nudge`, `replan` and
`verifier` go to those owners, Phase 1 keeps only `checkin`, `noop` and
`soak`, and any other kind is a routing error. Text during a live course
passes, in order: a verifier pending request, an end-course confirmation
(always this engine), the command table (`/verify` and `/approve` to their
owners), state-first routing (an open question or a ready reply at the
check-in, always this engine), the re-plan approval gate, the verify intent
gate, and then this engine.

**As extended in Phase 5** (ADRs 0021, 0022): a voice stage runs before the
router for every Telegram voice message and either replies or routes a copy
whose text is the transcript and whose payload is marked `spoken`
(docs/features/voice-answers_doc.md). A spoken message never reaches the
re-plan approval gate, and a spoken multiple choice answer goes through
`normalise_spoken_choice` (an ambiguous one gets `SPOKEN_CHOICE_UNCLEAR` and
does not use the re-ask). Internal events with owner `settings` and timers of
kind `settings` go to the settings owner (docs/features/dashboard_doc.md),
which calls this engine's `repick_checkin` after a schedule or calendar
change.

### The session machine

The same shape as the planner (ADR 0007): a `learning_sessions` row per
session, loaded once per run and saved once in `finish()`, and every durable
change a `DomainWrite` applied in the worker's single transaction.

```
checkin ──ready──> lesson ──> questions ──> question <──> grading ──> closed
   ^  (waits for the learner)   (continuations)   (waits)  (continuation)
   |
 check-in timer, held while another session is open
```

`checkin` and `question` wait for the learner; `lesson`, `questions` and
`grading` run as session-owned continuations, one model call per step, each
with the run's deadline. Grading is queued by the reply, so the run that
handles an answer makes no model call (SE-AC-14). Texts that arrive in one
batch while a question is open are joined into one answer (SE-AC-13).

### Routing inside a course

Commands first: `session/state.py` holds one table, matched deterministically
and never sent to a model (SE-AC-11). `/stop`, `/cancel` and `/abandon` return
the command list and never end a course. A pending `/endcourse` request is
checked next, so a "yes" with a question open confirms the ending rather than
being graded. Then state: an open question means free text is its answer; at
the check-in a ready reply starts the session and anything else leaves it
there (SE-AC-2). No reply at any step clears or rewinds state (SE-AC-12).

### Scheduling

Approval enqueues `{owner: session, purpose: start}`. The planner has already
set the course's start date to the day after approval in local time, and the
engine asks the slot picker for the first check-in on that date, so session
1's planned date and its delivery fall on the same day (fix
course-dates-anchored-at-planning-start). It sets a `session` timer keyed on `course_id` (never `session_id`, which `cancel_timers` matches
for the planner). When a check-in fires with a session open it is recorded as
held and dropped; closing the open session schedules the next study day, so
every later date moves back. `/pause` cancels the course's session timers
(and, from Phase 4, its nudge and weekly timers); `/resume` schedules the
next check-in, or re-queues an interrupted step, and after a `missed` pause
re-sends the waiting step.

### Spend and quiet hours

Every call carries the course's `run_scope` and `run_ceiling_usd` (ADR 0012,
3 USD). A breach pauses the course with reason `spend`; `/resume` raises the
ceiling by 3 USD over what was spent and adds the paused days to
`spend_paused_seconds`, which extends the effective end date the completion
metric reads. Replies to the learner carry `in_reply_to_at` and are exempt
from quiet hours within 15 minutes (ADR 0014); check-ins never are.

### Ending a course and the missed flag

`/endcourse` then "yes" marks the course and any open session abandoned,
cancels the course's session timers, writes a closing entry, and keeps
learner facts. A grading step still queued for the course finds it gone and
exits without effect. Each session's `missed` flag is set when it leaves its
first step: true if after the end of the local day its check-in was first
delivered (ADR 0006 parameter 36). Nothing in this engine acts on it; the
Phase 4 weekly summary counts it, and nudges run on their own no-progress
trigger.

## Key Files and Entry Points

| File | What it holds |
| :---- | :---- |
| `backend/src/wiser/worker/handler.py` | The router, `Handler(planner, sessions, *, nudges, replans, verifier, voice, settings_owner)` |
| `backend/src/wiser/session/service.py` | `SessionEngine`: the machine, commands, closing, ending |
| `backend/src/wiser/session/state.py` | Command table, routing predicates, topic mapping, missed rule, projected end, Leitner arithmetic, multiple choice grading, fact redaction |
| `backend/src/wiser/session/copy.py` | Everything the engine says |
| `backend/src/wiser/factories.py` | `build_session_engine`, the composition root |
| `backend/migrations/versions/0004_learning_loop.py` | The Phase 3 schema |
| `backend/migrations/versions/0005_accountability.py` | The Phase 4 columns this engine reads and writes (`last_progress_at`, `review_cap`, the `missed` pause reason) |
| `backend/src/wiser/cli_learning.py` | `run-session` |

## Interfaces and Contracts

```python
class SessionEngine:
    def context(outcome, **kwargs) -> SessionContext
    async def course_live(ctx) -> bool
    async def view(ctx) -> (CourseRecord | None, LearningSession | None)  # Phase 4
    slots: SlotPicker  # Phase 4, shared with the nudge and re-plan owners
    async def takes(event, ctx) -> bool
    async def handle(event, ctx, *, now) -> bool
    async def finish(ctx, *, now) -> None
```

New domain ops: `SAVE_COURSE_STATE`, `OPEN_LEARNING_SESSION`,
`SAVE_LEARNING_SESSION`, plus the quiz and memory ops listed in their docs.
`CANCEL_TIMERS` takes `kind` and `course_id` as well as `session_id`.
`OutboundMessage.in_reply_to_at` marks a reply for the ADR 0014 exemption.
Phase 4 adds the session continuation purpose `inbound` (a handed-back
message), the session timer purpose `resend`, and the engine now writes
`LAPSE_REPLAN_PROPOSALS` and cancels `nudge` and `replan` timers.

Telemetry: the fifteen events in docs/metrics/session-engine_tracking_plan.md,
with `course_resumed` gaining `pause_reason` and `course_paused_for_budget`
gaining `budget`. The scrub list gains `lesson`, `question`, `answer`,
`rubric`, `feedback`, `fact`, `url`, `summary`, `attendees` and
`description`. From Phase 4 the engine also emits `stall_ended` and
`replan_lapsed`, and `course_completed` gains `first_end_date`,
`first_planned_sessions` and `replans_applied`.

## Deviations From the Plan

1. **Free-form questions are told from chatter by rule, not by a model.**
   ADR 0011 decision 3 allows a model classification here; a reply ending in
   "?" or opening with a question word is answered, anything else gets a short
   canned reply. It costs no call and cannot misroute an answer, because an
   open question always wins first. Phase 4 puts the `verify_intent`
   classifier in front of question-shaped text that mentions a reading, so
   such a message can now cost a small call before it reaches this engine. A model classifier can be added if manual
   testing shows real questions being missed.
2. **LangGraph is not used inside session steps.** ADR 0011 decision 7
   permits it within a step; each session step is a single call and the
   branching is routing, so a graph would add nothing.
3. **With no planner session and no live course, text reaches the planner
   before Phase 1**, as in Phase 2, so `/setup` and a classified request can
   still start a course. ADR 0011's summary says "otherwise Phase 1"; the
   planner hands everything else straight on.
4. **`/endcourse` leaves `review_state` rows in place.** Reviews end because
   the course does; nothing reads them afterwards.

## Pointers for Developers

- Start at `Handler.handle` and `_route`, then `SessionEngine.handle`. Every
  learner message enters `_handle_message`, and a message handed back by a
  Phase 4 classifier enters `_handle_text`; every step enters `_run_step`.
- `ctx.course` is updated in memory by `_set_course`, so later events in the
  same batch see a pause or an ending at once.
- A step that fails records the error and sets a `step_retry` timer; grading
  retries until it succeeds and tells the learner once that feedback is
  delayed.
- Integration tests: `backend/tests/integration/test_session_cases.py` and
  `test_learning_edges_cases.py`, on the harness in
  `backend/tests/support/sessions.py`.

## Open Obligations

- Manual tests 16 to 27 with the real gateway, search, mem0 and calendar.
- SE-AC-25, feedback within 30 seconds at the 90th percentile, measured in
  manual test 18.
- The per-session cost estimate in ADR 0012 compared against the first real
  figure.
