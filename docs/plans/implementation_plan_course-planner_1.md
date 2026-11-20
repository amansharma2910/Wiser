---
type: implementation_plan
feature: course-planner
version: 1
status: superseded
unplanned: false
linear_issue: null
created: 2026-11-20
updated: 2026-11-21
---

# Implementation Plan: Course Planner

**Version 1.** Phase 2 of Wiser, per PRD section 9.3 and roadmap milestone M2.
The third of three Phase 2 plans, and the one that produces the phase's visible
behaviour. It depends on docs/plans/implementation_plan_model-gateway_1.md and
docs/plans/implementation_plan_material-researcher_1.md.

## 1. Problem Statement

After Phase 1, Wiser can receive a message, survive a restart, fire a timer and
send a reply. What it replies is an echo. There is no course, no notion of a
conversation in progress, and no state beyond the event backbone itself.

This feature is where the product starts. A user names a concept, answers a few
questions, and receives a syllabus: a timeline, topics and subtopics, and a
read list drawn from verified material. If the concept is too large for the
positioning (short topics, two weeks by default), the agent says so and offers
a way out rather than quietly planning a three month course. Nothing takes
effect until the user approves it.

Three things make this harder than the summary suggests, and the plan is shaped
around them:

1. **It is a conversation, not a request.** Intake spans several messages, and
   the approval that follows may arrive minutes or days later. The Phase 1
   handler is pure, synchronous and stateless. Both facts have to change.
2. **It is slow.** Research and model calls take real time, while Phase 1 holds
   a single advisory lock for the whole of a run, with a five minute claim
   lease and a three minute scheduler watchdog tuned to precede a five minute
   timer accuracy target. A planning run that blocks for minutes makes the
   whole system deaf and makes the watchdog meaningless.
3. **It writes to two stores.** Postgres holds the structured spine, markdown
   holds the detail. Postgres is transactional and a file is not.

## 2. Business Objective and End Goal

**Objective:** a user can turn a concept into an approved course that the
Phase 3 session engine can run.

**End goal for this phase:** a message starts setup, a short conversation
collects the concept, level, goal and minutes per day, the agent researches and
drafts a syllabus with a verified read list, warns if the estimate exceeds
three weeks, and persists the course only once the user approves it. The agent
stays responsive to other messages throughout, and a worker restart at any
point loses nothing.

This is the first phase that produces user-facing value, and the first whose
output quality is a matter of judgement rather than a matter of correctness.

## 3. Users and UX

One user, on one allowlisted Telegram ID.

The interaction, as decided in discovery:

1. The user starts setup and the agent asks for what it needs across several
   messages: concept, current level, goal, minutes per day. Partial answers
   persist, so the conversation can be interrupted and resumed.
2. The agent works in visible steps rather than one long silence, because
   planning takes minutes and silence is indistinguishable from failure.
3. If the estimate exceeds three weeks, the agent warns and offers three
   choices: narrow the concept to a proposal it makes, split the subject into a
   sequence of shorter courses and run the first now, or proceed anyway. The
   third path is recorded on the course as an acknowledgement.
4. The syllabus arrives with `/approve` and `/revise` documented in the
   message. A plain reply such as "looks good" also works: it is classified
   through the model gateway, and a low-confidence classification produces a
   clarifying question rather than a guess.
5. Revisions are bounded. After the configured limit the agent asks the user to
   approve what exists or start over.

## 4. Functional Requirements

### Must

| ID | Requirement |
| :---- | :---- |
| M1 | Multi-turn intake over Telegram collecting concept, current level, goal and minutes per day (PRD section 5.1). Partial state is persisted between runs and survives a process restart. An interrupted conversation resumes where it stopped. |
| M2 | A course record in Postgres holding concept, level, goal, minutes per day, start date, estimated end date, estimated length, status and the over-three-weeks acknowledgement if one was given. One active course at a time, enforced in the database, per PRD section 1. |
| M3 | Topics and subtopics in Postgres, ordered, each with its scheduled position in the timeline and a status. This is the structured spine the Phase 3 session engine and the Phase 5 dashboard read. |
| M4 | A markdown course file holding the detail: the syllabus prose, why each topic is sequenced where it is, read list annotations, and an append-only update log recording what changed and when. The split between the two stores is defined in section 5 and is normative, not advisory. |
| M5 | Length check. The planner estimates total effort against the stated minutes per day. Above three weeks it warns and offers narrow, split or proceed. Narrowing produces a concrete narrower concept to accept or edit. Splitting produces a proposed sequence, with the first course planned now and the rest recorded as suggestions, not scheduled. Proceeding records an acknowledgement on the course. |
| M6 | A syllabus draft combining timeline, topics, subtopics, the per-topic reading supplied by material-researcher, and the length estimate. Topics with no verified material are named in the message rather than left silently empty. |
| M7 | An approval gate. Nothing is persisted as an active course before approval. The syllabus message documents `/approve` and `/revise <what to change>`. A non-command reply is classified through the model gateway as approve, revise, reject or unclear; unclear produces a clarifying question, never a guessed action. |
| M8 | Revisions are bounded by a configured maximum. Each revision supersedes the previous syllabus version rather than editing it in place, so the history of what was offered is preserved for the audit trail in PRD section 7.2. |
| M9 | Planning executes as a step machine. Each worker run performs one bounded step, commits its result, and enqueues a continuation event for the next step. No run holds the advisory lock across model and search input or output for longer than a configured step budget, so inbound messages are processed between steps and the Phase 1 watchdog keeps its meaning. **Corrected 2026-11-20:** this requirement originally said a follow-up timer. ADR 0007 measured that path at 0 to 64 seconds per step, about 34 on average, because a timer waits for the next scheduler tick. A continuation event written straight into the inbox is picked up by the worker's existing one second poll instead. Timers remain the right mechanism for the research retry schedule and the draft expiry, which are genuinely time-based. |
| M10 | The worker handler seam becomes asynchronous and capable of input and output. This is a change to Phase 1 code: `handle(events, clock)` is pure and synchronous today. The Phase 1 commit boundary is preserved exactly: all step input and output happens before the commit, and the outbox write, timer write, event completion and run record still commit as one transaction (Phase 1 M8). |
| M11 | Every step is retry-safe. A step that executes twice produces one result, because step results are keyed on the course and step rather than on the run. This is what makes M10 safe: with input and output inside a run, a crash can now occur after an external effect and before the commit. |
| M12 | LangGraph runs the planner graph (PRD section 9.1). Its state is rebuilt from the Postgres planner record at the start of each step and persisted back at the end. LangGraph is never a second source of truth, and no framework state outlives a single step. |
| M13 | The user can cancel setup at any point. The planner state is marked abandoned, pending timers for it are cancelled, and no orphaned course row remains. |
| M14 | Every model response that will be persisted is validated against a schema first, through the gateway's structured output path. Nothing unvalidated reaches Postgres or the markdown file. |
| M15 | Telemetry for intake started, each field captured, estimate produced, over-three-weeks warning shown and which path the user took, syllabus presented, approved, revised, rejected, abandoned, and each planner step started, completed or failed. The taxonomy itself is owned by metrics-mode. |
| M16 | All planner and research spend attributes to one budget scope per course, per the gateway's M5, including the intake that precedes the course record. |

### Should

| ID | Requirement |
| :---- | :---- |
| S1 | The syllabus message is readable in Telegram: chunked under the message size limit, with the complete version in the markdown file and, from Phase 5, on the dashboard. |
| S2 | A `/status` command reporting where setup has reached, so a slow plan is never a mystery. |
| S3 | A presented syllabus that goes unanswered gets one reminder, then expires after a configured window, leaving the course unapproved rather than pending forever. |
| S4 | A CLI command that plans a course end to end with fakes for the channel, the gateway and search, printing the syllabus and the resulting records, so prompts can be tuned without Telegram and without spend. |

### Could

| ID | Requirement |
| :---- | :---- |
| C1 | A worked example or a sample first week inside the syllabus message, so the user can judge the fit before approving. |
| C2 | The user supplying their own must-read links at intake, which then pass the same verification as any other material. |

### Won't (this phase)

The weekly re-plan and its approval (Phase 4, `weekly-replan`). Sessions,
lessons, quizzes, grading and spaced repetition (Phase 3). The calendar-aware
slot picker (Phase 3): timers in this phase use the fixed-slot fallback that
PRD decision 4 already defines. mem0 and the learner-fact layer (Phase 3). The
dashboard (Phase 5). Voice intake (Phase 5). The full material verification
report (Phase 4). Multiple concurrent courses, and repeating a course.

## 5. Non-Functional Requirements

**The store split, normative.** A fact the system queries or branches on lives
in Postgres. A fact a human or a model reads as narrative lives in markdown.
Nothing is duplicated except the course identifier and the syllabus version,
which are the join between the two.

| Lives in Postgres | Lives in markdown |
| :---- | :---- |
| Course concept, level, goal, minutes per day | The syllabus prose as presented |
| Start date, estimated end date, estimated length | Why the course was sequenced this way |
| Over-three-weeks acknowledgement | The narrowing or splitting conversation, if there was one |
| Topic and subtopic titles, order, schedule position, status | Per-topic notes and reading annotations |
| Read list items with URL, extract, decision and reason | Why a given reading was chosen for a topic |
| Course status, syllabus version and approval state | The append-only update log: what changed, when and why |
| Intake and planner step state | |

**Write ordering.** The markdown file is written before the Postgres commit,
and its content is derived entirely from the step result, so a retried step
rewrites an identical file. Postgres is the point of record: if the file write
fails the step fails before committing, and if the process dies between the
file write and the commit the step retries and rewrites the same bytes. A file
with no committed course row is inert and is overwritten on retry.

**Other constraints.**

- No run exceeds the configured step budget, which stays well inside the five
  minute claim lease and does not breach the three minute watchdog. ADR 0006
  couples that watchdog to the five minute timer accuracy target, and that
  coupling is not relaxed by this phase.
- The agent answers an unrelated message between planning steps rather than
  after the whole plan.
- Quiet hours still gate every outbound message, including the syllabus, with
  no exception for this phase.
- Markdown files are written by one run at a time, which the existing advisory
  lock already guarantees. This is the constraint the single-run design exists
  to protect (PRD section 9.2).
- Markdown files need backup coverage. The Phase 1 S3 daily backup covers
  Postgres only. See the open question.
- Cost per planned course stays under the gateway ceiling.

## 6. Inputs and Outputs

| Direction | Item | Source or destination |
| :---- | :---- | :---- |
| In | Telegram messages: setup answers, approval, revision requests, cancellation | Event inbox, from Phase 1 |
| In | Step timer | Timer store, from Phase 1 |
| In | Verified read list | Material researcher |
| In | Model completions: estimate, syllabus, reply classification | Model gateway |
| Out | Intake questions, progress, warning, syllabus, confirmations | Outbox, from Phase 1 |
| Out | Course, topics, subtopics, syllabus versions, planner state | Postgres |
| Out | Course markdown file with its update log | Filesystem |
| Out | Continuation event for the next step | Event inbox |
| Out | Timers for research retries and draft expiry | Timer store |
| Out | Telemetry events | PostHog, through the ADR 0004 adapter |

## 7. Success Criteria

Each item is a test that must pass before this feature is considered complete.

1. A message starting setup walks the full intake, and every answer collected
   so far survives a worker restart in the middle of the conversation.
2. A concept estimated over three weeks produces the warning, and all three
   paths work: narrowing produces a concrete narrower concept, splitting
   produces a sequence with only the first planned, and proceeding records the
   acknowledgement on the course.
3. The presented syllabus contains only links that came from the researcher's
   verified set, and any topic without material is named in the message.
4. `/approve` persists the course, topics and subtopics in Postgres and writes
   the markdown file, and the two agree on every fact they share.
5. A free-text approval is classified correctly, and a deliberately ambiguous
   reply produces a clarifying question rather than an action.
6. `/revise` produces a revised syllabus as a new version, the previous version
   is retained as superseded, and the revision cap is enforced.
7. No run exceeds the step budget, verified from the `runs` table across a full
   planning session.
8. A message sent by the user while planning is in progress is answered between
   steps, not after the whole plan completes.
9. A worker killed mid-step resumes and completes the plan exactly once: one
   course, one syllabus message, no duplicate rows and no duplicate sends.
10. The full automated suite passes offline, with fakes for the channel, the
    gateway and search, and no keys of any kind.
11. One manual run end to end against the real Telegram, OpenRouter and Exa
    APIs produces an approved course whose Postgres records and markdown file
    are both correct.

## 8. Failure Handling and Fallbacks

| Failure | Handling |
| :---- | :---- |
| Model returns a response that fails its schema | One bounded re-ask through the gateway, then the step fails and is retried on its timer. After the step's retry bound, the user is told plainly that planning failed and can restart. |
| Research returns nothing for some or all topics | Proceed and name the topics with no material, per the researcher's M7. The course is never blocked by a search vendor. |
| Cost ceiling reached mid-plan | The course pauses, the user is told the budget was reached, and an explicit resume is required. Confirmed against the open question in the gateway plan. |
| User never replies to a question or to the syllabus | One reminder, then expiry after a configured window. The planner state is closed rather than left pending forever. |
| Crash mid-step | The claim lease recovers the batch, exactly as in Phase 1. The step is retried and is retry-safe by M11, so no duplicate course, message or file results. |
| Crash between the markdown write and the Postgres commit | The retried step rewrites an identical file and commits. A file with no committed row is inert. |
| Markdown write fails | The step fails before committing. Postgres and the file never disagree, because the file is always written first. |
| LangGraph state unusable or unparsable | Rebuilt from the Postgres planner record, which is authoritative by M12. The step re-runs; no planning progress is lost beyond that step. |
| User asks for a second course while one is active | Refused with an explanation. One course at a time is a product decision from PRD section 1, not a limitation. |
| Reply classification is low confidence | A clarifying question. The planner never infers approval, because approval is the gate the whole phase is built around. |
| Quiet hours during planning | The syllabus is held and released by the existing Phase 1 outbox logic. Planning itself continues; only delivery waits. |

## 9. Non-Goals

Carried forward from PRD section 1 and the Phase 1 plan: multiple users, more
than one course at a time, payments, long-running subjects, a native mobile
app, and any component from TheAgentic library. Added in Phase 1 discovery and
still in force: PDF or book ingestion, rich media or video lessons, streaks and
gamification, escalation to a human tutor, model cost optimisation in version
1, hosting or archiving source content, and repeating a course.

Specific to this feature: no re-planning, no sessions, no quizzes, no calendar
integration, no dashboard, and no editing of an approved course beyond the
Phase 4 weekly re-plan. An approved syllabus is fixed until that arrives.

## 10. Open Questions

1. **LangGraph state ownership.** Whether the framework's checkpointer is used
   at all, or whether the graph is rebuilt per step from the Postgres record.
   Recommendation: rebuild per step, and use no checkpointer, so there is
   exactly one source of truth and the step machine stays the thing that
   provides durability. Architecture-mode owns this, and it is the single most
   consequential decision in the phase.
2. **Step budget, revision cap, draft expiry window and step retry bound.**
   Recommended as an ADR 0006 amendment alongside the gateway values, so every
   operational threshold in the system stays in one place.
3. **Where markdown course files live, and how they are backed up.** The
   Phase 1 S3 backup covers Postgres only. Options are a Docker volume added to
   the backup script, or storing the markdown content in Postgres and
   materialising files on demand. Recommendation: a volume with the backup
   script extended, because PRD section 9.2 treats the files as real files the
   agent reads and writes.
4. **How setup starts.** An explicit command, any message when no course
   exists, or both. Recommendation: both, mirroring the approval decision: a
   documented command that always works, with natural language classified
   through the gateway.
5. **Exactly which facts live in each store.** Section 5 proposes a first cut
   that is normative for now. Architecture-mode should confirm it before the
   schema is written, because moving a fact across that boundary later is a
   migration plus a file rewrite.
6. **Whether a step is one event or one timer.** Steps are chained by immediate
   timers in M9, which reuses the Phase 1 scheduler and gets durability free.
   The alternative is a worker that loops internally while releasing the lock
   between steps. Recommendation: timers, because they are already durable,
   observable and recoverable.

## 11. Chosen Approach

Settled in architecture-mode on 2026-11-20 and recorded in ADRs 0007 and 0010,
with the numbers in the Phase 2 amendment to ADR 0006.

| Decision | Choice | ADR |
| :---- | :---- | :---- |
| Execution and durability | A Postgres step machine owns recovery and the approval wait. One worker run executes one bounded step, capped by a 120 second step budget. | 0007, 0006 |
| Framework | LangGraph adopted now, used inside a step with no checkpointer. The graph is built per step from the planner record and discarded. No framework state outlives a step, so there is one commit authority. | 0007 |
| Step handoff | A self-enqueued continuation event written straight into the inbox under a new `internal` event source, picked up by the worker's existing 1 second poll. Roughly 4 seconds per step instead of the 34 a timer would cost. Migration 0002 widens the `events.source` check constraint. | 0007 |
| Handler seam | Becomes async, converted across all eleven call sites and the two injected test handlers in one pass. `filterwarnings = ["error::RuntimeWarning"]` makes a partial conversion fail loudly, which is what makes the change safe to land at once. | 0007 |
| Domain writes | `RunOutcome` gains a third list, so course, topic and planner state rows commit inside the existing M8 transaction. Handing the handler a connection was rejected because it would let a write escape that boundary. | 0007 |
| Vendor failure | Never propagates out of the handler: caught, recorded on planner state, retried on the planner's own schedule, so the event completes and the attempt budget is untouched. Separately the worker's event retry path gains backoff reusing the outbox schedule. | 0007, 0006 |
| Course state | Postgres spine plus markdown on a named Docker volume, with `backup.sh`, the Compose backup service and `restore.sh` extended to cover it. The section 5 split table is normative. | 0010 |
| Write ordering | The markdown file is written inside the step, before the Postgres commit. A failed file write fails the step before it commits; a file with no committed row is inert and is overwritten on retry. | 0010 |
| Timer cancellation | Implemented. `TimerStatus.CANCELLED` exists in the model and in the check constraint but nothing has ever written it, and the abandon path in M13 needs it. | 0007 |

**Open questions, all six closed.**

1. **LangGraph state ownership. Closed by the user: the step machine owns durability, LangGraph carries no checkpointer.** This was the gating decision. It retires a premise of ADR 0001, which twice anticipated the LangGraph Postgres checkpointer arriving in Phase 2 and used that expectation as part of its argument against Temporal. The step machine now does that job with one commit authority instead of two, and the checkpointer would have added a second database driver on psycopg to a process ADR 0002 restricted to asyncpg.
2. **Operational values. Closed by the ADR 0006 amendment.** Step budget 120s, step retry bound 3, revision cap 3, draft expiry 72 hours with a reminder at 24.
3. **Markdown location and backup. Closed by the user: a named volume with the backup extended.** The survey found the problem was worse than the plan assumed: the app container declares no volumes at all, so files were ephemeral rather than merely unbacked-up.
4. **How setup starts. Closed as recommended, consistent with the approval decision already taken.** A documented command that always works, with a non-command message classified through the gateway, and low confidence producing a clarifying question rather than a guess.
5. **The store split. Confirmed.** Section 5's table is normative. Moving a fact across that line later costs a migration plus a file rewrite, which is why it is settled before the schema is written.
6. **Steps as events or timers. Closed by decision 3 above, and the reasoning inverted.** The plan recommended timers because they are already durable and observable. Measurement showed a timer costs 0 to 64 seconds of pure scheduling latency, about 34 on average, so a six step plan would spend three and a half minutes waiting on the clock. The continuation event keeps the durability, since the inbox is as durable as the timer store, and drops the latency.

**Four consequences to carry into qa-mode.**

- A test must prove no run exceeds the step budget, measured from the `runs` table across a full planning session, and a test must prove a user message sent during planning is answered without waiting for the plan to finish. Both are claims this approach makes and neither is self-evident.
- `tests/conftest.py` truncates a hard-coded list of five tables. Every new Phase 2 table must be added, and nothing detects the omission.
- The handler has no unit tests at all today and all its coverage is integration coverage that skips without a database. The seam is being changed where the safety net is thinnest, so unit coverage of the step machine is a precondition rather than a nicety.
- A temporary-directory fixture is needed before any file write is tested, so a test never touches a real course directory.

**One documentation correction this creates.** `docs/Wiser/DOCUMENTATION.md` states that replacing the handler with a LangGraph agent changes nothing about the transaction boundaries, and `worker/handler.py` says its purity is what keeps those boundaries obvious. The boundaries themselves do not move, but what sits between them now includes network I/O that can fail. Both statements need correcting when documentation-mode next runs.

## 12. QA

Defined in qa-mode on 2026-11-20. Test strategy: fakes for the channel, the
gateway and search, plus recorded responses for all three vendors, plus two
new deterministic crash points. The full suite runs offline with no keys.

**Two new fault injection points**, added to the two Phase 1 provides.
`crash_mid_step` fires between a model call returning and the step committing,
which now proves something the existing `crash_before_commit` cannot, because
spend commits separately. `crash_after_markdown` fires between the markdown
file write and the commit, which is the window ADR 0010's write ordering
creates. Both use the Phase 1 mechanism: `os._exit`, a CRITICAL line at
startup when armed, and off by default.

**Coverage backfill.** The worker handler has no unit tests today and all of
its coverage is integration coverage that skips without a database. This phase
rewrites that seam, so the existing Phase 1 behaviours (echo, the timer
command, the voice note reply, the unsupported type reply, and the
one-reply-per-message policy) get unit coverage as part of the conversion.
This is Phase 1 work done in Phase 2, and it is the only moment it is cheap,
because those behaviours are being touched anyway.

### 12.1 Acceptance Criteria

| ID | Criterion | Pass condition |
| :---- | :---- | :---- |
| CP-AC-1 | Intake survives a restart | With two of four fields collected, a worker restart loses nothing and the conversation resumes at the third question, not the first |
| CP-AC-2 | The three-week warning offers three real paths | An oversized concept produces the warning. Narrowing returns a concrete narrower concept. Splitting returns a sequence with only the first planned. Proceeding continues |
| CP-AC-3 | Proceeding anyway is recorded | The acknowledgement is stored on the course, so a later review can tell a deliberate override from an estimate that was never made |
| CP-AC-4 | The read list is only verified material | Every link in the presented syllabus traces to a row the researcher accepted. Any topic without material is named in the message |
| CP-AC-5 | Approval persists both stores, in agreement | After `/approve`, the Postgres spine and the markdown file agree on every fact they share. Derived from one step result, so disagreement is impossible by construction rather than by comparison |
| CP-AC-6 | Free-text approval is classified, ambiguity is not guessed | "looks good" approves. "yes but can we add more on X" produces a clarifying question or a revision, never a silent approval |
| CP-AC-7 | Revisions supersede and are capped | Each revision creates a new syllabus version and marks the previous superseded. The fourth revision request is refused with an ask to approve or start over |
| CP-AC-8 | No run exceeds the step budget | Across a full planning session, every row in `runs` has a duration under the configured 120 seconds. Measured from the table, not from a stopwatch |
| CP-AC-9 | The agent stays responsive during planning | A message sent while a plan is in progress is answered without waiting for the plan to finish. Asserted from timestamps, comparing the reply time against the plan's completion time |
| CP-AC-10 | Step handoff is seconds, not a scheduler tick | The gap between one step committing and the next claiming is under 10 seconds. This is the claim that justified the continuation event over the timer, and it is the only thing that proves the change was worth making |
| CP-AC-11 | A crash mid-step resumes exactly once | With `crash_mid_step` armed, the plan completes after restart with one course, one syllabus message, no duplicate rows and no duplicate sends |
| CP-AC-12 | A file with no committed row is inert | With `crash_after_markdown` armed, the orphaned file is overwritten by the retry and never read as authoritative. A failed file write fails the step before it commits |
| CP-AC-13 | Abandoning leaves nothing behind | Cancelling setup marks the state abandoned, cancels pending timers, and leaves no orphan course row and no pending continuation event |
| CP-AC-14 | One active course at a time | A second course request while one is active is refused with an explanation. Enforced in the database, not only in code |
| CP-AC-15 | Quiet hours gate the syllabus | A syllabus produced at 23:00 is held and delivered after the window opens. Planning itself continues; only delivery waits |
| CP-AC-16 | Phase 1 handler behaviours survive the async conversion | The echo, timer command, voice note, unsupported type and one-reply-per-message behaviours produce identical observable output before and after the seam change |
| CP-AC-17 | An unanswered draft is chased once, then expires | One reminder at 24 hours, expiry at 72, leaving the course unapproved rather than pending forever |

### 12.2 Evaluation Criteria

- **CP-AC-1 through CP-AC-16 are release blocking.** They cover correctness, cost, durability and the two-store agreement.
- **CP-AC-17 is advisory for the first release.** A reminder or expiry bug is visible and annoying rather than silent and expensive, and the worst case is re-running setup. This is the one place the rule agreed for this phase applies.
- CP-AC-8, CP-AC-9 and CP-AC-10 exist because they are claims the architecture makes rather than properties that are self-evident. ADR 0007 chose the continuation event over the timer on a latency argument, and CP-AC-10 is the only thing that holds that argument to account.
- CP-AC-16 is a characterisation criterion: it asserts that behaviour did not change, so it must be written against the current behaviour before the conversion, not after.
- Flakiness is failure, as in Phase 1. A crash-recovery test that passes nine times in ten has found a bug.

### 12.3 Automated Test Cases

**Unit, fast, no I/O**

1. CP-AC-16: the five Phase 1 handler behaviours, pinned before the conversion and re-run after
2. Planner state transitions: every legal move, and every illegal one rejected
3. Intake field completeness: which question comes next for each partial state, including a state with fields collected out of order
4. The length estimate to warning threshold, at and either side of three weeks
5. Revision cap arithmetic at the boundary
6. Reply classification over a table of phrasings: clear approvals, clear revisions, clear rejections, and deliberately ambiguous ones that must produce a question
7. Markdown rendering is a pure function of the step result, so the same result renders byte-identical output. This is what makes the retry in CP-AC-12 safe

**Integration, fakes plus Postgres plus a temporary directory**

8. CP-AC-1: restart mid-intake, assert resumption at the right question
9. CP-AC-2 and CP-AC-3: an oversized concept through each of the three paths
10. CP-AC-4: a research pass with one empty topic, asserting the syllabus names it
11. CP-AC-5: approve, then compare every shared fact between the spine and the file
12. CP-AC-6: approval phrasings end to end, including the ambiguous case
13. CP-AC-7: four revision requests, asserting three succeed and the fourth is refused, and that superseded versions are retained
14. CP-AC-8: a full planning session, asserting every run duration is under the budget
15. CP-AC-9: a user message injected mid-plan, asserting it is answered before the plan completes
16. CP-AC-10: a full session, asserting the median step handoff is under 10 seconds
17. CP-AC-11: `crash_mid_step` armed, assert exactly-once completion
18. CP-AC-12: `crash_after_markdown` armed, assert the orphaned file is overwritten and never authoritative. Separately, a file write made to fail, asserting the step does not commit
19. CP-AC-13: abandon mid-plan, assert no orphan rows, no pending timers and no pending continuation event
20. CP-AC-14: two concurrent course requests, asserting one refusal
21. CP-AC-15: a syllabus produced inside the quiet window, asserting it is held and later delivered

**Contract**

22. The planner's structured outputs parse from recorded real responses: the syllabus, the length estimate and the reply classification

**Static**

23. The import contract covers the new shared packages, and the processing core imports neither vendor implementation
24. The test database truncation list includes every new Phase 2 table

### 12.4 Edge Cases to Handle

| Edge case | Required behaviour |
| :---- | :---- |
| A user message and a continuation event arrive in the same batch | Normal, because `claim_batch` takes everything claimable. Both are handled in one run, and this is what makes CP-AC-9 pass rather than something to engineer around |
| A continuation event is claimed while its own step's work is already done | Idempotent by CP-AC-11's keying, so a duplicate continuation does one step's worth of work, not two |
| The user changes their mind mid-intake and restates the concept | Accepted. The collected fields reset to the extent the new concept invalidates them, rather than mixing two topics |
| A revision request arrives after the draft expired | Treated as a new setup rather than as a revision of something that no longer exists |
| Approval arrives twice, for example a tap and a typed yes | The second is a no-op, not a second course |
| The model proposes a topic count that makes the course absurd, one topic or fifty | Bounded before it reaches the user, and the bound is part of the schema rather than a prompt instruction |
| Quiet hours begin partway through planning | Planning continues, delivery waits. Internal state must never wait on the window, which is the Phase 1 rule restated |
| The markdown directory is missing or unwritable at startup | Fails loudly at startup rather than at the first course, so a misconfigured volume is found before a user is affected |
| A step retried after a model call produces different prose | Accepted and expected. The committed row decides what the course is, and the file reflects the attempt that committed |
| The course is paused by the ceiling mid-research | The read list keeps what was verified. Resuming continues research rather than starting it over |

### 12.5 Carried from Architecture Mode

The four items architecture-mode left for this mode are addressed as follows:
the step budget and mid-plan responsiveness become CP-AC-8, CP-AC-9 and
CP-AC-10 with tests 14, 15 and 16; the hard-coded truncation list becomes
static test 24; the absent handler unit coverage becomes the backfill noted
above and unit test 1; and the temporary-directory fixture is a precondition
for integration tests 11, 18 and the edge case on an unwritable directory.
