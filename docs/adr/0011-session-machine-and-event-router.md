---
type: adr
id: 0011
status: accepted
supersedes: null
related_feature: session-engine
created: 2026-11-21
---

# 0011. A session machine beside the planner, with an event router above both

## Context

Phase 3 adds the first conversation that runs after approval: a check-in, a
lesson, three questions asked one at a time, graded feedback, and reviews,
with pause, snooze, skip and free-form questions available throughout
(docs/plans/implementation_plan_session-engine_1.md and
docs/plans/implementation_plan_quiz-engine_1.md). The flow branches at every
step, which is the reason ADR 0007 brought LangGraph into the tree.

A repository survey on 2026-11-21 established what exists and what does not.

- **The planner is the only stateful conversation, and the code assumes it.**
  `Planner.takes()` claims every `internal` event, every `planner` timer, and
  all text while a planner session is open. `handle()` returns True even when
  no session is found, so a second machine's continuations would be consumed
  silently. The continuation payload is `{session_id, step}` with no owner.
- **`cancel_timers` matches on `payload.session_id` across every timer kind.**
  Any new timer reusing that key for a different id space can be cancelled by
  the planner's abandon, expiry or commit.
- **The `checkin` timer kind is pinned.** The handler characterisation suite,
  whose docstring calls any change to its assertions a defect, and four
  integration suites assert the Phase 1 placeholder behaviour.
- **Command names collide.** `/status` and `/resume` are planner commands with
  planner meanings. After approval they are claimed by the planner, which then
  declines, and Phase 1 echoes them. All free text during a live course is
  echoed. `/pause`, `/later` and `/skip` are unreserved.
- **Model calls on the message path carry no deadline.** Only `_execute_step`
  runs under the 120 second budget. A reply-path call can run three attempts
  of 60 seconds plus backoff, past the step budget, while holding the
  advisory lock that every other event waits on.
- **LangGraph today is one linear three-node graph** (prepare, call, shape),
  compiled per model call and discarded, with no checkpointer. All durable
  state is the `planner_sessions` row, per ADR 0007 decision 3.
- **`start_date` is set when planning starts**, as the UTC date plus one day.
  A syllabus approved days later carries a start date in the past.
- **Courses have no `chat_id` and no course-level pause.** `CourseStatus.PAUSED`
  exists but nothing writes it; `set_course_status` has no callers.

## Options Considered

### A. A separate session machine, and an event router above both machines

A new session module follows the planner's pattern: its own Postgres record,
one bounded step per run under the step budget, continuations and timers to
resume, all effects returned in a `RunOutcome` and committed with event
completion. A small router in front of the handler assigns each event an
owner before any machine sees it. Three shared pieces are generalised rather
than duplicated: continuations carry an owner, `cancel_timers` filters by
timer kind, and the session machine uses a new timer kind.

- **Blast radius:** the planner's internals are untouched. Its `takes()` is
  narrowed to events the router assigns it. Shared changes are the
  continuation payload, the `cancel_timers` filter, and the handler entry.
- **Complexity:** medium. Some step-machine structure is repeated in a second
  module.
- **New dependencies:** none.
- **Risk:** two machines that drift in their conventions over time.

### B. Generalise the planner into a shared conversation machine

Extract a generic step machine with a generic sessions table, and rebuild the
planner and the session engine on it. Phase 4's re-plan would also use it.

- **Blast radius:** rewrites the planner. The characterisation suite and the
  541 passing tests must be re-proven against refactored code.
- **Complexity:** high.
- **Risk:** regressions in a phase that has not yet run against real vendors.
  The abstraction would be designed from one example and one hypothetical.

### C. LangGraph with a Postgres checkpointer as the session runtime

The session graph's state persists in LangGraph's checkpointer between steps.

- **Blast radius:** contradicts ADR 0007 decision 3 and would supersede it.
- **New dependencies:** a LangGraph Postgres checkpointer package.
- **Risk:** two records of session state that can disagree, one of them
  framework-owned and outside the exactly-once commit.

## Decision

**Option A**, chosen by the user on 2026-11-21. The specifics below form part
of the decision.

1. **Ownership is decided once, by the router, in this order.** A
   continuation goes to the machine named in its `owner` field. A timer goes
   by its kind: `planner` to the planner, `session` to the session engine,
   and any other kind (Phase 1's `checkin` and `soak` included) to Phase 1. Text and
   commands go to the planner while a planner session is open. Otherwise they
   go to the session engine while a course is live (active or paused).
   Otherwise they go to Phase 1. No machine claims an event the router did
   not assign it.
2. **Commands are a single table owned by the router**, matched
   deterministically and never passed through a model. During a live course,
   `/status`, `/pause`, `/resume`, `/later` and `/skip` mean the session
   engine's commands. `/resume` covers both a learner pause and a spend pause
   on the course. The planner keeps its meanings while a planner session is
   open. `/timer` stays reserved for Phase 1. `/endcourse` was added to this
   table on 2026-11-21; see the amendment at the end.
3. **Inside an open session, routing is state-first.** If a quiz question is
   open, free text is the answer to it. If the session is at its check-in
   step, an affirmative reply starts it and anything else leaves it open. A
   model classification is used only to separate a free-form question from
   chatter when no question is open. No reply at any step clears or rewinds
   state; there is no prefix heuristic of the kind that caused the
   restates-concept-wipes-intake defect.
4. **All model work runs inside a step, with a deadline.** Grading an answer
   is a continuation step queued by the reply, not a call made while handling
   the reply. Lesson writing, question writing, review writing and free-form
   answers are likewise steps. This brings every Phase 3 model call under the
   120 second budget and keeps reply handling itself fast.
5. **A new timer kind, `session`**, with payload keyed on `course_id` and the
   session record's own id, never `session_id`. The Phase 1 `checkin` kind and
   its pinned tests are untouched. `cancel_timers` gains a kind filter, and
   the planner's calls pass `planner`.
6. **Continuations carry an `owner` field.** Planner continuations without one
   are read as `planner`, so events already in flight at deploy remain valid.
7. **LangGraph is used within a step, as in Phase 2.** A step may run a graph
   with conditional edges where the logic branches. No graph state outlives
   the step, and the session record in Postgres is authoritative. ADR 0007
   decision 3 stands unchanged.
8. **Courses gain the columns the session engine needs:** `chat_id`, a pause
   reason and timestamp, and the run budget scope and run ceiling from ADR
   0012. The run ceiling lives on the course because the planner session,
   which holds the planning ceiling, is closed after approval. A course's
   first check-in is computed at approval from the local date in the
   configured timezone, not from the stored `start_date`.
9. **New tables** hold learning sessions, questions, answers with their bands,
   and per-topic review state. Each is added to `ALL_TABLES`, and the session
   module is added to the import-linter source lists and the source-scan test.

## Consequences

**Positive**

- The planner, its characterisation suite and the Phase 1 behaviours are
  untouched in substance. The only shared changes are additive.
- Every Phase 3 model call is bounded by the step budget, which the
  message-path calls in Phase 2 are not.
- Ownership becomes explicit. The class of defect where one machine swallows
  another's event cannot occur silently, because an event with no owner is a
  routing error rather than a quiet `True`.
- Phase 4's re-plan can be added as a third owner rather than as a change to
  either existing machine.

**Negative**

- Two step machines with similar structure. A convention changed in one must
  be changed deliberately in the other.
- The 30 second feedback target in the session-engine plan is bounded by the
  advisory lock: a long run on any other event delays grading. Grading as its
  own short step is the mitigation, not a guarantee.
- Grading as a continuation adds about one poll interval (one second) of
  latency between an answer and the start of its grading.

**Obligations this creates**

- **The `scheduled_day` conflict with course-planner v2.** Today
  `scheduled_day` is a study-day index (the first study day of each topic).
  Course-planner v2 M3 redefines it as a calendar day. With a sliding schedule
  the session engine needs the study-day index, because calendar dates move.
  v2 is unbuilt and has not been through architecture-mode. Recommendation for
  that review: keep `scheduled_day` as the study-day index and derive calendar
  dates for display. Routed to roadmap-mode as a note against course-planner
  v2. **Resolved by the user on 2026-11-21** as recommended; see the
  amendment at the end.
- The router has its own test suite covering every ordering in decision 1,
  including a planner continuation arriving while a course is live and a
  session timer arriving while a planner session is open.
- A characterisation test proves the planner's behaviour is unchanged when it
  is reached through the router.

## Amendment, 2026-11-21: ending a course, the missed flag, and `scheduled_day`

Three decisions were locked by the user after this ADR was accepted. They
extend decisions 2, 3 and 8 and resolve the first obligation above. Options
A, B and C are unaffected.

1. **`/endcourse` ends a live course, after confirmation.** It joins the
   router's command table for a live course, active or paused, and never
   passes through a model. Wiser answers with what will end and asks for a
   reply of "yes" within the confirmation window (ADR 0006 parameter 37). The
   request is stored on the course with its timestamp. The learner's next
   message is checked against it before decision 3's state-first routing, so
   a "yes" while a quiz question is open confirms the ending and is not
   graded. Any other message clears the request and is routed normally. A
   request older than the window lapses when the next message arrives, so no
   timer is needed. Chosen over making a new course replace the old one, and
   over accepting the gap until Phase 4.
2. **Ending is one commit.** The course is marked `abandoned` with its end
   time. An open session closes with the outcome `abandoned`, which is
   neither completed nor skipped. Every `session` timer for the course is
   cancelled through the kind filter from decision 5. A continuation already
   queued for the course, such as grading in flight, finds the session closed
   and exits without grading, writing or sending. Due reviews are dropped.
   Learner facts are kept, so preferences carry into the next course (memory
   layer S3). The course file gets a closing entry by marker before the
   commit, per ADR 0010's write order. One closing message reports sessions
   completed against planned and says a new course can be started. Spend
   records and the calendar connection are untouched.
3. **`/stop`, `/cancel` and `/abandon` still never end a course.** They
   return the list of course commands, which now includes `/endcourse`.
   Ending takes the one named command plus a confirmation, so a habitual
   word cannot discard a course. With no live course, `/endcourse` says there
   is nothing to end. While a planner session is open, the planner's commands
   apply, under decision 1's order.
4. **Sessions gain a nullable `missed` flag.** It is set when a session
   leaves its first step, whether started, skipped or abandoned: true if that
   happens after the end of the local day on which its check-in was first
   delivered (ADR 0006 parameter 36), false otherwise. An open session that
   has never been started carries null. No timer kind is added, and nothing
   in Phase 3 branches on the flag. It exists so Phase 4's nudge policy has
   history from the first course. Chosen by the user over the recommendation
   to defer the definition to Phase 4. Phase 4's automatic pause after three
   missed days is not pulled forward.
5. **`scheduled_day` stays the study-day index.** Calendar dates are derived
   for display only. This is binding on course-planner v2, whose M3 is
   clarified in place, and parameter 27 holds as written.

**Consequences.** One more command in the table and one more column on
courses and on sessions. The router's suite gains the confirmation ordering:
`/endcourse`, then "yes" with a question open; `/endcourse`, then an answer;
and a "yes" after the window. A grading continuation that meets an abandoned
session is a new path in the crash suite.

## Note, 2026-11-21: one start date (fix course-dates-anchored-at-planning-start)

Decision 8 computed the first check-in from the approval instant in local
time and left the course's stored start date, set in UTC at planning start,
alone. Every other date (each session's planned date, the approved end date,
the completion metric) kept reading the stored value, so a draft approved
late made the course late from session 1. The fix keeps decision 8's rule and
moves it to one place: the planner sets the course's start date to the day
after approval in local time at commit, through a shared `next_local_day`
helper, and the first check-in reads the stored start date. The two agree by
construction. Chosen by the user on 2026-11-21; see
docs/fixes/fix_plan_course-dates-anchored-at-planning-start.md.

## Amendment, 2026-11-24: Phase 4 owners, a correction to decision 3, and the no-progress trigger

Recorded during Phase 4 architecture. Each item points at the ADR that decides it.

1. **Three more owners.** `nudge`, `replan` and `verifier` join the router as owners with timer kinds of the same names (ADR 0017). Decision 1's order gains a pending request check, `/verify` and `/approve` in the command table, a re-plan approval gate and a verify intent gate (ADR 0017 decision 3). A timer of unknown kind is now a routing error rather than Phase 1's (ADR 0017 decision 2).
2. **Correction to decision 3.** Decision 3 says a model classification separates a free-form question from chatter. The Phase 3 build uses the `is_question` rule instead, a deviation recorded in the session-engine feature doc. Decision 3 should be read that way. Phase 4 adds two model classifiers in front of the session engine, behind gates, and neither changes state-first routing inside an open session (ADR 0017 decisions 3 to 5).
3. **Decision 4 complemented, not changed.** The `missed` flag keeps its definition. Nudges run on a separate no-progress trigger that also covers sessions stalled partway through the quiz (ADR 0018 decision 10). A `missed` pause reason is added, and `/resume` from it re-sends the pending step (ADR 0018 decisions 8 and 9).
4. **The re-plan as a third owner**, as the Consequences section anticipated, with completion re-based on the latest approved plan (ADR 0019).
