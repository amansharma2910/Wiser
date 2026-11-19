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
- [ ] model-gateway: OpenRouter client with per-task model configuration, Claude as default (plan: none, status: not_started)
- [ ] course-planner: Syllabus with timeline, topics, length check above three weeks, and approval gate (plan: none, status: not_started)
- [ ] material-researcher: Exa search adapter with fetch-and-relevance link verification before a link reaches the read list (plan: none, status: not_started)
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

Both remain Not Started after Phase 1, and that is the correct reading rather than a gap. Infrastructure measurement for M1 is covered by docs/metrics/event-backbone_tracking_plan.md: a clean-day rate north star, four leading indicators, four hard-zero guardrails, and the event taxonomy. Its review is due at the first completed course or 30 days after ship, whichever is first.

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

Phase 1 has no outstanding engineering work. Everything below is blocked on
an account or on wall clock, not on code.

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
8. **Then interview-mode for Phase 2**, model-gateway and course-planner,
   which is where the first model spend appears.
9. Add WhatsApp as a second channel if and when the product proves out.
   Registered on the checklist, deliberately unscheduled.

## Architecture Decisions

| ADR | Decision | Status | Feature |
| :---- | :---- | :---- | :---- |
| 0001 | Postgres-only event backbone, hand-rolled. No queue library, no execution engine. Amended 2026-11-18 with a fifth, non-backbone `system_state` table for operational cursors that cannot be derived or held in memory. | accepted, amended | event-backbone |
| 0002 | Single application process across three Compose services, with a binding module boundary so a later split stays a config change. | accepted | event-backbone |
| 0003 | Out-of-band alerts. Originally a Telegram bot; amended 2026-11-18 to email, because ADR 0005 made Telegram the primary channel and destroyed the independence the alert path required. | accepted, amended | event-backbone |
| 0004 | PostHog Cloud for product analytics. Amends ADR 0001's single-datastore consequence; Postgres stays authoritative. | accepted | event-backbone |
| 0005 | Telegram Bot API as the primary channel, replacing WhatsApp through Unipile. Both transports implemented, with the webhook drain as the recovery path. | accepted | event-backbone |
| 0006 | Stack selections (Python 3.13 with uv, GitHub Actions plus pre-commit, Resend, PostHog US) and concrete values for all seven operational thresholds. | accepted | event-backbone |

## Changelog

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
