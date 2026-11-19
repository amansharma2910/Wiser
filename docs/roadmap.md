---
type: roadmap
created: 2026-11-17
updated: 2026-11-20
---

# Roadmap

Wiser: an always-on learning agent for short topics. Source of scope is docs/PRD-Wiser.md.

Plans are written just in time, one per feature, as each phase begins. Items with `plan: none` have no plan file yet and carry `status: not_started`, a roadmap-only value for work that has not entered interview-mode.

## Milestones

| Milestone | Scope | Depends on | Priority |
| :---- | :---- | :---- | :---- |
| M1. Event backbone | Postgres inbox, timers, outbox, worker skeleton, Telegram adapter with polling and webhook transports, Docker Compose | A bot token from BotFather. A VPS is needed only for webhook mode and the Phase 5 dashboard | P0 |
| M2. Planned course | OpenRouter gateway, course planner with length check, syllabus approval, Exa research with link verification | M1, Exa key, OpenRouter key | P0 |
| M3. Learning loop | Sessions, text quiz formats and grading, spaced repetition, memory layer, calendar-aware slot picker | M2, hosted mem0, Google Calendar OAuth | P0 |
| M4. Accountability | Nudge policy module, weekly re-plan with approval, weekly summary, material verifier | M3 | P1 |
| M5. Surfaces | Voice note answers, Next.js dashboard with settings and login, Octen fallback | M3, ElevenLabs key, Supabase project | P1 |
| M6. Optimization | A/B testing of nudge cadences, cost tracking | M4 | P2 |

## Feature Checklist

- [ ] event-backbone: Durable event inbox, timers, outbox, Telegram channel adapter with both transports, and deployment (plan: v4, status: approved)
- [ ] model-gateway: OpenRouter client with per-task model configuration, Claude as default (plan: v1, status: approved)
- [ ] course-planner: Syllabus with timeline, topics, length check above three weeks, and approval gate (plan: v1, status: approved)
- [ ] material-researcher: Exa search adapter with fetch-and-relevance link verification before a link reaches the read list (plan: v1, status: approved)
- [ ] session-engine: Lesson and reading delivery at each scheduled check-in (plan: none, status: not_started)
- [ ] quiz-engine: Multiple choice, explain-it-back, and applied formats with rubric grading and spaced repetition (plan: none, status: not_started)
- [ ] memory-layer: Markdown course state files plus hosted mem0 for learner facts (plan: none, status: not_started)
- [ ] slot-picker: Calendar-aware check-in scheduling with fixed-slot fallback and quiet hours (plan: none, status: not_started)
- [ ] nudge-policy: Configurable escalating nudge cadence with policy ID logging and pause after three missed days (plan: none, status: not_started)
- [ ] weekly-replan: Automatic weekly re-plan and Telegram summary, applied only after approval (plan: none, status: not_started)
- [ ] material-verifier: On-request three-band source grading with core idea summary and confirmed alternatives (plan: none, status: not_started)
- [ ] voice-answers: ElevenLabs speech to text for Telegram voice message quiz answers (plan: none, status: not_started)
- [ ] dashboard: Next.js progress and settings view, Supabase email OTP login, one-time Telegram account link (plan: none, status: not_started)
- [ ] search-fallback: Octen fallback when Exa fails or returns nothing (plan: none, status: not_started)
- [ ] nudge-experiments: A/B testing of nudge cadences against the policy ID log (plan: none, status: not_started)
- [ ] cost-tracking: Per-run token and cost accounting (plan: none, status: not_started)
- [ ] whatsapp-channel: WhatsApp as an additional channel behind the existing adapter, deferred from v1 by ADR 0005 (plan: none, status: not_started)

### Implementation state of event-backbone

The checkbox stays unticked and the status stays `approved` because the
definition of done requires a plan status of `shipped`, and release-mode owns
that flip. This section records what is actually built, so the gap between
`approved` and done is legible rather than implied.

| Item | State |
| :---- | :---- |
| Must M1 to M19 | 19 of 19 implemented |
| Should S1 to S5 | 5 of 5 implemented |
| Could C1 | Implemented |
| Automated test cases 1 to 25 | All 25 realised as 173 passing tests |
| Acceptance criteria AC-1 to AC-24 | 23 verified. AC-20 by an executed restore drill. AC-1 remains **open**: its automated half passes and `wiser verify-live` is ready to close the rest, but it needs a bot token |
| AC-23 import contract, AC-21 secret scan | Green, in pre-commit and in CI |
| S3 restore drill | Executed 2026-11-18 against a live stack, counts matched |
| QA 12.5 known gap (advisory lock release on process death) | Closed manually 2026-11-18, twice: by SIGKILL against the Compose stack, and again by the `crash_before_commit` fault drill |
| Recorded deviations | All five resolved at source on 2026-11-18. None outstanding |
| Fault injection drill | Both crash points fired end to end on 2026-11-18. `crash_after_send` left a row in `sending` and recovered to `sent` with one ambiguous resend. `crash_before_commit` recovered to exactly one outbox row with zero advisory locks held |
| Real-clock timer soak | 27 minutes, 50 of 50 fired, maximum lateness 59.9s against a 300s target, none early, none twice |
| Remaining before ship | AC-1, success criterion 1, the 24 hour soak in success criterion 4, and the manual suite in both transport modes. Every one of them needs a bot token, and test 10 additionally needs a host |

Tooling added 2026-11-18 so that credentials are the only thing left:

- `wiser verify-live` validates the token, then asserts the whole chain
  automatically around the one action a bot cannot perform for itself, which
  is a person sending it a message. It covers manual tests 1 and 2 in polling
  mode and names what it has not covered.
- `wiser timer-report` measures real-clock timer accuracy against the
  5 minute target and exits non-zero on a breach, so manual test 5 step 3 is
  a command rather than a query.
- `WISER_FAULT_INJECTION` provides the deterministic crash points manual
  tests 6 and 7 needed. Test 7 previously named a hook that did not exist.

**Tracking plan gate, not a mismatch.** All eighteen events are instrumented
in code behind the ADR 0004 telemetry adapter, and
docs/metrics/event-backbone_tracking_plan.md now names the call site for
each. It stays `status: draft` on purpose: no PostHog project exists, so no
event has ever been received, and instrumented means arriving somewhere
readable rather than merely being emitted. Section 6a of that document lists
the four steps that gate the flip.

## Business Objective Coverage

| Objective | Status | Evidence |
| :---- | :---- | :---- |
| Course completion: at least 70 percent of planned sessions completed by the approved end date | Not started | No course exists. The event-backbone tracking plan is infrastructure-scoped by design and does not measure this. First measurable at M3. Target lowered from the PRD proposal of 80 percent on 2026-11-17. |
| Quiz score trend: positive week-one to final-week movement in the rolling average | Not started | No quizzes exist. First measurable at M3. Target softened from the PRD proposal of 15 points on 2026-11-17. |

Both remain Not Started after Phase 1, and both remain Not Started after Phase 2 ships. That is the correct reading rather than a gap: completion and a quiz trend need a course that runs, which is M3.

Measurement coverage by milestone:

| Milestone | Tracking plan | North star | Status |
| :---- | :---- | :---- | :---- |
| M1 | docs/metrics/event-backbone_tracking_plan.md | Clean-day rate | draft, gated on a PostHog project |
| M2 | docs/metrics/model-gateway_tracking_plan.md | Accounted-call rate, target 100% | draft, same gate |
| M2 | docs/metrics/material-researcher_tracking_plan.md | Grounded-topic rate, target 90% | draft, same gate |
| M2 | docs/metrics/course-planner_tracking_plan.md | Usable-course rate, a per-course verdict | draft, same gate |

The M2 plans measure whether Phase 2 produces a course worth running and at what cost. They deliberately stop short of claiming any movement on the two objectives above. The grounded-topic target is 90 rather than 100 percent on purpose: a topic can legitimately have no good material, and a target of 100 would create pressure to loosen the verification bands that exist to prevent exactly that.

All four reviews are gated the same way. The M1 review is due at the first completed course or 30 days after ship. The three M2 reviews are due at the third planned course or 30 days after ship, whichever is first.

## Unplanned Work

Items with `unplanned: true` in their frontmatter appear here, as does work
applied with no plan file at all.

| Date | Item | Feature | Plan | State |
| :---- | :---- | :---- | :---- | :---- |
| 2026-11-20 | `WISER_QUIET_HOURS_ENABLED`, a testing and debugging override that suppresses the quiet hours window so the send path can be exercised inside it, between 22:00 and 08:00 local | event-backbone | none | Applied and verified. 173 tests pass |

The quiet hours override has no plan file because it was a single
configuration flag requested directly during a live debugging session. The
advisory gate was raised once and skipped deliberately. Its risk, a debug
switch that silently disables a user-facing guarantee in production, is
mitigated in code rather than on paper: the default is true, a process
started with it false logs a CRITICAL line at startup, the `wiser started`
line reads `disabled` instead of a window it is not honouring, and `/health`
reports `quiet_hours.enabled` for remote visibility.

## Next Up

Phase 1 has no outstanding engineering work. Items 1 to 7 are blocked on an
account or on wall clock, not on code. Item 8 is Phase 2 and can start in
parallel: nothing in Phase 2 planning waits on Phase 1 shipping. Item 9 stays
unscheduled.

1. **Create the accounts.** A Telegram bot via BotFather, then send it
   `/start` once from the allowlisted account, because a bot cannot message a
   user who has not opened the conversation. A Resend account for alert
   email. A PostHog project in the **US** region, which is irreversible once
   created. All three are free at this volume, and the system runs without
   any of them: alerts fall back to logging, telemetry emission is disabled,
   and the fake channel adapter stands in for the bot.
2. **Fill in `.env` at the repository root.** The bot token and the numeric
   Telegram user ID from @userinfobot. Put them in the file rather than
   anywhere else; `.env` is gitignored and the secret scan enforces it.
3. **Run `docker compose exec app wiser verify-live`.** This closes AC-1 and
   success criterion 1, and covers manual tests 1 and 2 in polling mode.
4. **Run the rest of the manual suite** in docs/user_testing_documentation.md.
   Test 3 needs a second, non-allowlisted Telegram account. Tests 1 to 9 run
   twice, once per transport. Test 10 is webhook-only and needs a public
   HTTPS endpoint, so it is the one item that requires a host.
5. **Start the 24 hour soak** for success criterion 4:
   `wiser seed-timers --count 50 --hours 24`, then `wiser timer-report` the
   next day. A 27 minute real-clock run on 2026-11-18 fired all 50 timers with a maximum lateness of 59.9 seconds against the 300 second target, none early and none twice. That is evidence the loop holds under real timing, not a substitute for the 24 hour run, which is what catches drift.
6. **Confirm one event reaches PostHog**, then metrics-mode flips the
   tracking plan to `instrumented`.
7. **Run release-mode.** It flips the plan to `shipped`, sets the tracking
   plan `review_due`, writes the changelog entry, and triggers roadmap-mode.
8. **Implement Phase 2.** Planning is complete across all four modes and the
   three plans are `approved` as of 2026-11-20. ADRs 0007 to 0010 accepted
   with 0001, 0004, 0006 and 0008 amended, section 11 recording the chosen
   approach in each plan, section 12 carrying 41 acceptance criteria with
   their test cases, edge cases and five new manual procedures, and three
   tracking plans with their taxonomies and review checkpoints. A
   pre-implementation audit found and fixed four cross-document
   contradictions, so the set now agrees with itself.

   **Three release obligations carry into implementation.** The backup and
   restore drill is re-run against both artifacts, which AC-20 now requires
   explicitly. The relevance band values in ADR 0006 parameter 19 are
   calibrated against a real result set in manual test 12, since they are the
   least grounded numbers in the system. And the worker handler gains the unit
   coverage it has never had, since this phase rewrites that seam.

   **Two values are assumptions until real data replaces them.** The 1.00 USD
   median cost target, whose first real reading is step 16 of manual test 11,
   and the four relevance band numbers above.

   Phase 2 is not blocked on Phase 1 shipping. Its only dependencies are an
   OpenRouter key and an Exa key, both obtainable now.

   **One item needs architecture-mode again, briefly.** qa-mode established
   that spend must commit in its own transaction as soon as a call returns,
   independently of whether the run commits, because the ceiling is enforced
   from recorded spend and a repeating crash would otherwise spend without
   ever tripping it. That is a deliberate exception to ADR 0007's rule that
   domain writes reach Postgres through `RunOutcome`, and it is currently
   recorded only in section 12 of the model-gateway plan. ADR 0008 needs a
   short amendment.

   **Three obligations are now release blocking for Phase 2.** The backup and
   restore drill is re-run against both artifacts, because ADR 0010 makes the
   Phase 1 single-artifact version insufficient. The relevance band values in
   ADR 0006 parameter 19 are calibrated against a real result set in manual
   test 12, since they are the least grounded numbers in the system. And the
   worker handler gains the unit coverage it has never had, since this phase
   rewrites that seam.
9. Add WhatsApp as a second channel if and when the product proves out.
   Registered on the checklist, deliberately unscheduled.

## Architecture Decisions

| ADR | Decision | Status | Feature |
| :---- | :---- | :---- | :---- |
| 0001 | Postgres-only event backbone, hand-rolled. No queue library, no execution engine. Amended 2026-11-18 with a fifth, non-backbone `system_state` table for operational cursors that cannot be derived or held in memory. Amended 2026-11-20: ADR 0010 adds a second backed-up artifact, so a complete restore is now the database dump plus the file archive from the same run. | accepted, amended | event-backbone |
| 0002 | Single application process across three Compose services, with a binding module boundary so a later split stays a config change. | accepted | event-backbone |
| 0003 | Out-of-band alerts. Originally a Telegram bot; amended 2026-11-18 to email, because ADR 0005 made Telegram the primary channel and destroyed the independence the alert path required. | accepted, amended | event-backbone |
| 0004 | PostHog Cloud for product analytics. Amends ADR 0001's single-datastore consequence; Postgres stays authoritative. Corrected 2026-11-20: its claim that a `pg_dump` restore recovers everything did not survive ADR 0010. | accepted, amended | event-backbone |
| 0005 | Telegram Bot API as the primary channel, replacing WhatsApp through Unipile. Both transports implemented, with the webhook drain as the recovery path. | accepted | event-backbone |
| 0006 | Stack selections (Python 3.13 with uv, GitHub Actions plus pre-commit, Resend, PostHog US) and concrete values for all seven operational thresholds. Amended 2026-11-20 with Part 3, fifteen Phase 2 parameters plus OpenRouter and Exa as vendors. Its obligation to revisit the claim lease was discharged there, not deferred again: the lease stays at 5 minutes because the 120 second step budget caps a run well inside it. | accepted, amended | event-backbone, model-gateway, course-planner, material-researcher |
| 0007 | Planner execution is a Postgres step machine, one bounded step per run, chained by self-enqueued continuation events rather than timers. LangGraph adopted with no checkpointer, so there is one commit authority. The handler seam becomes async and `RunOutcome` carries domain writes into the existing single transaction. | accepted | course-planner |
| 0008 | OpenRouter gateway hand-rolled on httpx, default model plus per-task overrides, no fallback model. Provider-reported cost is authoritative. Fails closed in production and uses a fake in development. 2 USD per course ceiling that pauses for explicit resume. Amended 2026-11-20: spend commits in its own transaction, a deliberate exception to ADR 0007, because a ceiling enforced from spend recorded only on success cannot stop a crash loop. The same amendment names the model slots, Sonnet by default and Haiku for reply classification. | accepted, amended | model-gateway |
| 0009 | Exa for research, with relevance bands relative to the result set rather than absolute, because the score is query-dependent. Verified content is stored in Postgres so it inherits the existing backup and restore drill. Failure retries on a timer, then proceeds and names the topics with no material. | accepted | material-researcher |
| 0010 | Course state splits across Postgres for the structured spine and markdown for narrative, with markdown on a named Docker volume and the backup and restore path extended to cover it. | accepted | course-planner |

## Changelog

- 2026-11-20: pre-implementation audit, then the three Phase 2 plans approved.
  The audit compared the documents against each other rather than against
  memory and found four contradictions, all now fixed. The course-planner plan
  contradicted itself: M9 still specified the follow-up timer that ADR 0007
  rejected after measuring it at 34 seconds a step, so an implementer reading
  the requirement rather than the chosen approach would have built the slow
  version. AC-20 defined a clean restore as a `pg_dump` into an empty
  environment, which ADR 0010 makes insufficient, so the criterion could pass
  while the course files were gone. ADRs 0001 and 0004 both still asserted
  that a `pg_dump` restore recovers everything, which ADR 0010 falsified and
  told them to restate; both now carry the correction, and ADR 0001 holds the
  restated claim. And the PRD said the markdown files are the source of truth
  for course state, written before the split existed; section 9.2 now states
  which store is authoritative for what, and the PRD moves to 1.6. ADR 0008
  gained the amendment recording that spend commits in its own transaction, a
  deliberate exception to ADR 0007 that had been living only in a QA section,
  and the same amendment names the model slots: Claude Sonnet by default, with
  a Claude Haiku override for reply classification, chosen both on cost and
  because a per-task override that ships unused is an untested code path. The
  exact OpenRouter slugs are confirmed at implementation rather than guessed
  into an ADR.

- 2026-11-20: metrics-mode complete for Phase 2, which closes the planning
  arc. Three tracking plans written, one per feature rather than one per
  phase, so the file convention and the Linear mapping both hold and each
  document has a real subject. The north stars are deliberately different
  shapes: accounted-call rate for the gateway, because the spend ceiling is
  enforced from recorded spend and an unaccounted call is a hole in the
  control rather than a reporting gap; grounded-topic rate at 90 percent for
  the researcher, because PRD 5.2 makes stored content a Phase 3 dependency
  and a 100 percent target would pressure the verification bands to loosen;
  and usable-course rate for the planner, a six-condition binary verdict per
  course that mirrors the Phase 1 clean-day pattern, chosen because at one
  user any ratio with a denominator in the low tens swings by tens of points
  on one bad case. Approval alone was rejected as a north star: a user who
  approves a thin syllabus because revising is tedious would read as a
  success. Twenty-six new events across the three taxonomies, none of which
  may carry a concept, a query, a URL or any syllabus text. Scheduling
  overhead per course is tracked specifically to hold ADR 0007 to account,
  since the continuation event was chosen over the timer on a latency
  argument that is otherwise untested in production. Both PRD business
  objectives stay Not Started and the Phase 2 plans say so rather than
  implying progress.

- 2026-11-20: qa-mode complete for Phase 2. Section 12 appended to all three
  plans: 13 acceptance criteria for model-gateway, 11 for material-researcher
  and 17 for course-planner, with automated test cases, edge cases and
  evaluation criteria for each. Unlike Phase 1, where every criterion was
  release blocking, one is advisory: the draft reminder and expiry, on the
  ground that the failure is visible and annoying rather than silent and
  expensive. Five manual procedures added, tests 11 to 15, and two Phase 1
  procedures rewritten. Test 8, the backup and restore drill, no longer
  passes in its old form: ADR 0010 adds a second backed-up artifact, so the
  previous version would have reported success while the course narrative was
  silently lost. Test 9 gained checks for the OpenRouter key pattern and for
  prompt text in logs and telemetry. Testing model-generated output is by
  structure and invariants against fakes plus recorded real responses, the
  Phase 1 pattern extended to two more vendors, so the suite still runs
  offline with no keys and no spend. Two new deterministic crash points are
  specified, `crash_mid_step` and `crash_after_markdown`, covering the windows
  ADRs 0007 and 0010 created. qa-mode also surfaced one architectural
  decision that belongs in an ADR rather than a QA section, recorded in Next
  Up above: spend commits separately from the run, because a ceiling enforced
  from spend that is only recorded on success cannot stop a crash loop.

- 2026-11-20: architecture-mode complete for Phase 2. Four ADRs accepted,
  0007 to 0010, ADR 0006 amended with fifteen Phase 2 parameters, and all
  fourteen open questions across the three plans closed. Two repository
  surveys found four things the plans had assumed wrongly, and each changed a
  decision. A timer written by a run waits 0 to 64 seconds for the next
  scheduler tick, about 34 on average, so chaining planner steps by timers
  would have cost a six step plan three and a half minutes of pure waiting;
  steps now chain by a self-enqueued inbox event at roughly 4 seconds. The
  worker's event retry path has no backoff, so with a vendor call inside the
  handler a thirty second provider outage would burn the whole 5 attempt
  budget in about five seconds and dead-letter the user's message; the
  handler now absorbs vendor failures and the retry path gains the outbox
  backoff schedule. `RunOutcome` carried only messages and timers, so course
  and planner rows had no route into the single transaction; it gains a third
  list. And the app container declares no volumes at all, so markdown course
  files would have vanished on every container recreate rather than merely
  going unbacked-up. On the gating question, LangGraph is adopted but carries
  no checkpointer: the Postgres step machine owns durability and the approval
  wait. That retires a premise ADR 0001 stated twice, that the LangGraph
  Postgres checkpointer would arrive in Phase 2 and deliver deferred actions,
  which was part of its argument against Temporal. The step machine does that
  job with one commit authority rather than two, and the checkpointer would
  have added a psycopg pool to a process ADR 0002 restricted to asyncpg. No
  scope change, so the three plans stay at v1 and their status stays `draft`:
  interview-mode owns that flip. One judgement call is recorded rather than
  hidden: adding backoff to the worker retry path is a change to Phase 1 code
  that no plan requirement names, treated as a clarification serving the
  plans' existing failure handling rather than as new scope. If that reads as
  scope, course-planner goes to v2 and this line is the trigger.

- 2026-11-20: interview-mode complete for Phase 2. Three plans written, one
  per roadmap feature: model-gateway, course-planner and material-researcher,
  all at v1 and `draft`. Twelve decisions were settled across three question
  rounds. The load-bearing ones: material-researcher stays in Phase 2 rather
  than deferring, because PRD section 5.2 requires quiz questions to come from
  fetched content and deferring the researcher only moves that problem into
  Phase 3; course state splits across both stores, Postgres for the structured
  spine and markdown for detail and update context, with a normative table in
  section 5 of the course-planner plan saying which facts live where; planning
  runs as a step machine chained by immediate timers, one bounded step per
  worker run, because a single long run would hold the advisory lock across
  minutes of model and search work and make the three minute watchdog
  meaningless; LangGraph is adopted now; link verification is Exa's own score
  first with a model judgement only at the margin; and cost control is
  measurement plus a daily email alert plus a hard per-course ceiling. Two
  Phase 1 changes fall out of this and are recorded in the plans rather than
  assumed: the worker handler seam becomes asynchronous and input-output
  capable, and the Phase 1 daily backup covers Postgres only, so markdown
  course files need backup coverage. The roadmap previously named only
  model-gateway and course-planner for Phase 2 in Next Up, which disagreed
  with PRD section 9.3 and milestone M2; that is resolved in favour of all
  three.

- 2026-11-20: `WISER_QUIET_HOURS_ENABLED` added, a testing and debugging
  override that suppresses the quiet hours window without editing the window
  times. It collapses `end` onto `start` inside `Settings.quiet_hours`, which
  is what `QuietHours` already reads as disabled, so both gates and the health
  endpoint inherit the answer and no call site branches on the flag. Guarded
  by a CRITICAL startup line, a `disabled` marker in the startup log, and a
  `quiet_hours.enabled` field on `/health`. Six unit tests added, 173 pass.
  Unplanned: no plan file, recorded in Unplanned Work above.

- 2026-11-18: repository restructured as a monorepo. `backend/` holds the Python application, `dashboard/` is reserved for the Phase 5 Next.js dashboard, `infra/` holds the Caddy configuration, and `docker-compose.yml` plus a single `.env` stay at the root. Mechanical, so no plan file and no `unplanned` flag. All checks re-run green after the move.

- 2026-11-18: all five recorded deviations resolved at source. ADR 0001 amended to record the `system_state` table with the options weighed. qa-mode rewrote test cases 5 and 13, corrected manual test 6's reply expectation and manual test 7's missing hook, and made AC-19's attempt count explicit. metrics-mode corrected the event taxonomy count to eighteen, added an implementation call site for every event, and recorded what gates the flip to `instrumented`. ADR 0004's context sentence carries a dated correction.

- 2026-11-18: tooling added so that credentials are the only thing between Phase 1 and ship. `wiser verify-live` is an assisted harness that asserts the whole chain against the real Bot API around the one action a bot cannot perform for itself. `wiser timer-report` measures real-clock timer accuracy. `WISER_FAULT_INJECTION` provides deterministic crash points for manual tests 6 and 7. 167 tests pass.

- 2026-11-18: event-backbone implemented. 47 Python modules, 157 passing tests covering all 25 automated test cases, three import contracts and a secret scan in pre-commit and CI, Docker Compose verified against a live stack with Postgres unreachable from the host. The backup and restore drill was executed and the QA 12.5 advisory lock gap was closed manually. Documentation written to docs/Wiser/DOCUMENTATION.md and docs/features/event-backbone_doc.md, including a traceability matrix and three recorded deviations. No scope change, so the plan stays at v4 and release-mode owns the flip to `shipped`.

- 2026-11-18: decision audit closed eleven open Phase 1 items in ADR 0006. Four stack selections (Resend, Python 3.13 with uv, GitHub Actions plus pre-commit, PostHog US) and seven operational threshold values. Five acceptance criteria that referenced undefined thresholds are now executable. Fixed a stale reference in AC-14 and annotated the superseded webhook contract in ADR 0001.

- 2026-11-18: channel changed from WhatsApp through Unipile to the Telegram Bot API (ADR 0005). Plan bumped to v4 superseding v3. ADR 0003 amended to move alerts to email. Full documentation sweep: PRD to v1.5 with a new section 11.3, architecture diagram, tracking plan taxonomy, and all 10 manual test procedures. Three external dependencies eliminated; one remains.

- 2026-11-18: metrics-mode complete for event-backbone. Tracking plan written with a clean-day rate north star and an eighteen event taxonomy (recorded here as seventeen at the time, which was a miscount of the plan's own table; corrected 2026-11-18). ADR 0004 records PostHog Cloud as the analytics destination and amends ADR 0001.

- 2026-11-18: event-backbone plan bumped to v3, superseding v2. The fake channel adapter promoted from C2 (Could) to M18 (Must), because all 25 automated test cases depend on it.

- 2026-11-18: qa-mode complete for event-backbone. 23 acceptance criteria, 25 automated test cases, 12 edge cases, and one documented gap added as section 12 of plan v2. docs/user_testing_documentation.md written with 9 manual test procedures. Test strategy: fake adapter plus recorded contract tests, in-process fault injection, compressed clock plus production assertion, static import check.

- 2026-11-18: event-backbone plan bumped to v2, superseding v1. Added S5, a periodic reconciliation poll, as a Should. No Must changed. Added a `.gitignore` matched to the ADR 0001 and 0002 stack.

- 2026-11-17: architecture-mode complete for event-backbone. ADRs 0001, 0002 and 0003 accepted, chosen approach recorded in the plan, no scope change so the plan stays at v1. All four plan open questions and all three PRD 11.2 items closed. Unipile webhook retry policy confirmed as five bounded retries requiring HTTP 200 within 30 seconds.
- 2026-11-17: event-backbone plan v1 created and approved. All six milestones and sixteen feature items registered. PRD section 11 updated to record the eight resolved decisions and the three new open items that surfaced during Phase 1 planning.
