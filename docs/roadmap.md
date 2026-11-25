---
type: roadmap
created: 2026-11-17
updated: 2026-11-25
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
| M5. Surfaces | Voice note answers, Next.js dashboard with settings and login, calendar connection through Composio, Octen fallback | M3, ElevenLabs key, Supabase project, Composio account, Octen key, a VPS with a domain and TLS for the dashboard | P1 |
| M6. Optimization | A/B testing of nudge cadences, cost tracking | M4 | P2 |

## Feature Checklist

- [ ] event-backbone: Durable event inbox, timers, outbox, Telegram channel adapter with both transports, and deployment (plan: v4, status: approved)
- [ ] model-gateway: OpenRouter client with per-task model configuration, Claude as default (plan: v1, status: approved)
- [ ] course-planner: Syllabus with timeline, topics, length check above three weeks, approval gate, and active days per week (plan: v2, status: approved)
- [ ] material-researcher: Exa search adapter with fetch-and-relevance link verification before a link reaches the read list (plan: v1, status: approved)
- [ ] session-engine: Stepwise Telegram sessions at each check-in, reading-led lesson, open until answered with a sliding schedule, pause, snooze, skip, free-form questions, /endcourse and a recorded missed flag (plan: v2, status: approved)
- [ ] quiz-engine: Multiple choice, explain-it-back, and applied formats from stored reading, three-band grading, Leitner reviews riding on sessions (plan: v1, status: approved)
- [ ] memory-layer: Session and reported logs in the markdown course file, hosted mem0 for misconceptions, effective explanations and preferences (plan: v1, status: approved)
- [ ] slot-picker: Google Calendar free and busy check-in slots in a preferred window, fixed-slot fallback, connected from the dashboard through Composio (ADR 0023, v2 on 2026-11-25; v1's CLI loopback OAuth superseded) (plan: v2, status: approved)
- [ ] nudge-policy: Configurable escalating nudge cadence with policy ID logging and pause after three missed days (plan: v1, status: approved)
- [ ] weekly-replan: Automatic weekly re-plan and Telegram summary, applied only after approval (plan: v2, status: approved)
- [ ] material-verifier: On-request three-band source grading with core idea summary and confirmed alternatives (plan: v1, status: approved)
- [ ] voice-answers: ElevenLabs speech to text for Telegram voice messages, routed wherever typed text is accepted except approvals and confirmations, with a low-confidence repeat request (plan: v1, status: approved)
- [ ] dashboard: Next.js progress views and a Postgres settings record (timezone, quiet hours, check-in window and fixed slot), Supabase email OTP login, one-time Telegram account link, and the calendar connection moved to Composio, replacing the ADR 0015 token path (plan: v1, status: approved)
- [ ] search-fallback: Octen search fallback, run inside the call when Exa errors or returns nothing, before the ADR 0009 reformulation and timer retry (plan: v1, status: approved)
- [ ] nudge-experiments: A/B testing of nudge cadences against the policy ID log (plan: none, status: not_started)
- [ ] cost-tracking: Per-run token and cost accounting (plan: none, status: not_started)
- [ ] whatsapp-channel: WhatsApp as an additional channel behind the existing adapter, deferred from v1 by ADR 0005 (plan: none, status: not_started)

### Fixes

One line per fix plan in docs/fixes/, in the same parseable shape, with `fix_plan` in place of `plan`. A fix ticks only at `verified`.

- [ ] minutes-natural-language: Read the minutes-per-day intake answer in the learner's own words ("1 hour" is 60) instead of a bare number, related to course-planner (fix_plan: minutes-natural-language, severity: medium, status: applied)
- [ ] telegram-plan-markdown: Send the syllabus and length warning as plain text, since Telegram showed the raw Markdown symbols, related to course-planner (fix_plan: telegram-plan-markdown, severity: medium, status: applied)
- [x] restates-concept-wipes-intake: No reply to an intake question clears intake any more; a changed concept goes through /setup, which clears only the answers given for the old one, related to course-planner (fix_plan: restates-concept-wipes-intake, severity: high, status: verified)

- [x] course-dates-anchored-at-planning-start: Course dates are set the day after approval in local time, and the first check-in reads them, so a late approval no longer makes session 1 late, related to session-engine (fix_plan: course-dates-anchored-at-planning-start, severity: high, status: verified)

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

### Implementation state of Phase 2

The three checkboxes stay unticked for the same reason event-backbone's does:
the definition of done requires a plan status of `shipped`, and release-mode
owns that flip. model-gateway and material-researcher stay `approved`.
course-planner moved to plan v2 on 2026-11-21 when active days per week was
added as a scope change. v2 went through architecture-mode (ADR 0016) and
qa-mode the same day, is `approved`, and is built. This section records what
is actually built.

| Item | State |
| :---- | :---- |
| model-gateway, Must M1 to M12 | 12 of 12 implemented |
| model-gateway, Should S1 to S4 | 4 of 4 implemented |
| model-gateway, Could C1 | Not built. Pre-dispatch cost estimation is unnecessary at sub-cent calls against a 2 USD ceiling |
| material-researcher, Must M1 to M11 | 11 of 11 implemented |
| material-researcher, Should S1 to S4 | 4 of 4 implemented |
| material-researcher, Could C1 and C2 | Not built. Both are optimisations and neither is reachable at two items per topic |
| course-planner, Must M1 to M16 | 16 of 16 implemented |
| course-planner, Should S1 to S4 | 4 of 4 implemented |
| course-planner, Could C1 and C2 | Not built. Both additive, neither needed to close a criterion |
| course-planner v2, M17 to M19 and amendments M2 to M6, M15 | All implemented 2026-11-21 (ADR 0016) |
| course-planner v2, CP-AC-18 to CP-AC-29 | 12 of 12 have automated coverage. The live check is manual test 28 |
| Acceptance criteria MG-AC, MR-AC, CP-AC | 41 of 41 have automated coverage. The live halves of MG-AC-1 and MR-AC-11 need keys |
| Automated test cases | All 61 realised. The suite was 526 passing tests at Phase 2 completion, up from 173, 537 on 2026-11-21 after the minutes fix, 541 after the Telegram Markdown fix, 539 after the restates-concept-wipes-intake fix, and 608 after course-planner v2 |
| Import contracts | Five kept: AC-23, shared layers, M13, M3 and M1. The last two are new |
| Schema | Migration 0002: seven tables, two amendments to `events`, applied and reversed cleanly on a fresh database. Migration 0003 adds `courses.active_days`, round-tripped in a test |
| The three release obligations | One done, two open. The handler unit coverage backfill is done, as 13 characterisation tests written against the synchronous handler and unchanged since. The restore drill against both artifacts and the band calibration both need a deployed stack or a key |
| Remaining before ship | Manual tests 11 to 15 and 28, which need a Telegram bot token, an OpenRouter key and an Exa key. Nothing is blocked on code |

**What the automated suite does not prove.** Every test runs against fakes
whose output is scripted or synthesised, so nothing in it says whether a real
syllabus is any good. Prompt quality is unmeasured until manual test 11.

### Implementation state of Phase 3

The four checkboxes stay unticked until release-mode flips the plans to
`shipped`. All four plans stay `approved`. Built 2026-11-21, against ADRs 0011
to 0015 and ADR 0006 Part 4.

| Item | State |
| :---- | :---- |
| session-engine v2, M1 to M19, S1 to S3 | All implemented |
| quiz-engine, M1 to M14 with S3, S1, S2, S4 | All implemented |
| memory-layer, M1 to M12 with S1, S2, S3 | All implemented |
| slot-picker, M1 to M12 with S1, S2, S3 | All implemented |
| Could requirements | None built; none was needed to close a criterion |
| Acceptance criteria SE, QE, ML, SP (72) | 64 automated. Manual only: SE-AC-25 (latency), QE-AC-10 (cost) and QE-AC-12 (grader gate), ML-AC-13 (restore drill), SP-AC-16 (next-slots output). SE-AC-23 (recap) is implemented without its own test. SE-AC-19 is the unchanged planner and handler suites passing through the router |
| Automated tests | 875 passing, up from 539 before course-planner v2: 120 contract cases for the two new adapters, about 100 Phase 3 unit cases, and about 45 Phase 3 integration cases |
| Import contracts | Seven kept: SP-M11 and ML-AC-10 are new, and `wiser.session` joins the M13, M3 and M1 sources |
| Schema | Migration 0004: six tables, columns on `courses` and `outbox` |
| Remaining before ship | Manual tests 16 to 27, the confirmed grading labels, a Google OAuth client and live API checks for Google and mem0. Nothing is blocked on code |

### Implementation state of Phase 4

The three checkboxes stay unticked until release-mode flips the plans to
`shipped`. All three plans stay `approved`. Built 2026-11-24 on
`feat/accountability` (commits 6358a24 to c8eb0b5), against ADRs 0017 to
0020 and ADR 0006 Part 5. Merged into `main` by fast-forward and pushed,
with `feat/accountability`, on 2026-11-24. Merging is not shipping: the
plans stay `approved` until release-mode.

| Item | State |
| :---- | :---- |
| nudge-policy, M1 to M14 | All implemented. S1 (`/status` lines) and S2 (`wiser nudge-log`) built in the second pass. C1 not built |
| weekly-replan v2, M1 to M16 | All implemented. S1 (`/status` lines) and S2 (`wiser replan-preview`) built in the second pass. C1 not built. `wiser dev-seed-progress` is the QA test aid |
| material-verifier, M1 to M15 | All implemented; M15's `source_set.json` is drafted but unconfirmed. S1 (`/verify <n> again`) and S2 (`wiser verify-source`) built. Research retries on the `verifier` timer (ADR 0020 decision 1) built 2026-11-24, closing the last deviation from an accepted decision. C1 not built |
| Acceptance criteria NP, WR, MV, P4 (62) | 57 automated after the second pass. Manual only: NP-AC-16 and WR-AC-21 (copy and proposal quality, advisory), and the real runs of the gates WR-AC-10 and MV-AC-13 and of MV-AC-14, whose commands (`approval-eval`, `verify-eval`, `verify-intent-eval`) are built and tested against the fake gateway but need the drafted labelled sets confirmed by a person |
| Automated tests | 996 passing, up from 878 before Phase 4. The Phase 3 session and learning-edge suites run with every owner wired, as production builds the handler |
| Import contracts | Nine kept, two new for P4-AC-7 |
| Schema | Migration 0005: two tables, columns on `courses`, `learning_sessions` and `read_list_items`; applies and reverses cleanly |
| Remaining before ship | A person confirms the three labelled sets, then manual tests 29 to 36 with the real vendors, including the gates in test 35, then release-mode |

**Second pass, 2026-11-24** (commits f5d50f3 and 39e6cd3): the Should
items, the eval gates and drafted sets, tests for the criteria the first
pass left untested, and the two known limits (plain-language verify while a
proposal is pending; a same-batch missed pause, which the session engine now
observes).

**Decision during the build, 2026-11-24:** a re-plan's end date is fitted
from today (where the remaining sessions finish if they run from now),
capped at 3 days past the first approval in total, over deriving it from the
original start date, which could not absorb a slip. Recorded in the ADR 0019
amendment and weekly-replan v2 M4. **Review fixes in the same build:** an
end-course "yes" can no longer reach the approval classifier, owners read the
run's in-memory state so a same-batch "ready" stops a due nudge, and
reinforcement only reaches topics whose last session has closed.

## Business Objective Coverage

| Objective | Status | Evidence |
| :---- | :---- | :---- |
| Course completion: at least 70 percent of planned sessions completed by the approved end date | Not started | No course exists. The event-backbone tracking plan is infrastructure-scoped by design and does not measure this. First measurable at M3. Target lowered from the PRD proposal of 80 percent on 2026-11-17. |
| Quiz score trend: positive week-one to final-week movement in the rolling average | Not started | No quizzes exist. First measurable at M3. Target softened from the PRD proposal of 15 points on 2026-11-17. |

Both remain Not Started after Phase 1, and both remain Not Started after Phase 2 ships. That is the correct reading rather than a gap: completion and a quiz trend need a course that runs, which is M3.

As of 2026-11-21 both objectives have a tracking plan whose north star is the objective itself, the first in the project. Three definitions were settled in metrics-mode. Completion counts sessions completed by the approved end date extended only by spend-pause days, so a system fault never counts against the learner, with eventual completion reported alongside. The trend uses every graded answer, with new-question and review halves always shown, because later topics are harder. A week is a study week, a block of sessions equal to active days per week, so slides and pauses cannot empty the final week. A course shorter than two study weeks has no trend, which includes the compressed course in manual test 18. On 2026-11-24 the user decided that, once Phase 4 ships, an approved re-plan re-bases completion on its own end date and planned sessions (weekly-replan v2 M12, ADR 0019), within a total 3-day shift from the first approval. The session-engine tracking plan was amended to match on 2026-11-24 and reports completion against the first approval alongside.

Measurement coverage by milestone:

| Milestone | Tracking plan | North star | Status |
| :---- | :---- | :---- | :---- |
| M1 | docs/metrics/event-backbone_tracking_plan.md | Clean-day rate | draft, gated on a PostHog project |
| M2 | docs/metrics/model-gateway_tracking_plan.md | Accounted-call rate, target 100% | draft, same gate |
| M2 | docs/metrics/material-researcher_tracking_plan.md | Grounded-topic rate, target 90% | draft, same gate |
| M2 | docs/metrics/course-planner_tracking_plan.md | Usable-course rate, a per-course verdict | draft, same gate |
| M3 | docs/metrics/session-engine_tracking_plan.md | Course completion rate by the effective end date, target 70% | draft, same gate |
| M3 | docs/metrics/quiz-engine_tracking_plan.md | Quiz score trend, final study week minus week one, target above zero | draft, same gate |
| M3 | docs/metrics/memory-layer_tracking_plan.md | Misconception resolution rate, provisional target 60% | draft, same gate |
| M3 | docs/metrics/slot-picker_tracking_plan.md | Same-day start rate by slot source, 70% and calendar no worse than fixed | draft, same gate |
| M4 | docs/metrics/nudge-policy_tracking_plan.md | Stall recovery rate, provisional target 60% | draft, same gate |
| M4 | docs/metrics/weekly-replan_tracking_plan.md | Reinforced-topic recovery, provisional target 60% | draft, same gate |
| M4 | docs/metrics/material-verifier_tracking_plan.md | Skip resolution rate, provisional target 50% | draft, same gate |
| M5 | docs/metrics/voice-answers_tracking_plan.md | Voice answer success rate, provisional target 80% | draft, same gate |
| M5 | docs/metrics/dashboard_tracking_plan.md | Calendar-connected study days, provisional target 90% | draft, same gate |
| M5 | docs/metrics/search-fallback_tracking_plan.md | Outage-covered topic rate, target 70% | draft, same gate |

All twenty-six M2 events are instrumented in code as of 2026-11-20, behind the
same ADR 0004 adapter, and an integration test asserts that none of them
carries a concept, a query, a URL or any syllabus text. They stay `draft` for
the Phase 1 reason: no PostHog project exists, so no event has ever been
received, and instrumented means arriving somewhere readable rather than
merely being emitted.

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

Phase 5 (item 16) is built on `feat/surfaces`; its manual tests, release
gates and release are next. Phase 4 (item 15) is built and merged to `main`; its manual tests,
release gates and release are next. Course-planner v2 (item 12) and the defect in item 11 are
done, and Phase 3 (item 14) is built and merged to `main`. Items 1 to 7
close Phase 1 and are blocked on an account or on wall clock. Item 8 closes
Phase 2 and is blocked on two keys; the user chose on 2026-11-21 to build
Phase 3 before it rather than wait for the keys. Every remaining item is a
manual run against real vendors, then release-mode. Item 9 stays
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
8. **Verify Phase 2 against the real vendors.** The code is complete as of
   2026-11-20: 525 tests pass, five import contracts hold, and migration 0002
   applies and reverses cleanly. What is left is the half no fake can do.

   **Two keys unblock everything else.** An OpenRouter key and an Exa key,
   both obtainable now and neither dependent on Phase 1 shipping. Without
   them the system still runs: the gateway and the search adapter fall back to
   fakes in development, each logging a CRITICAL line, and in production they
   refuse to start rather than fabricate a syllabus.

   Then manual tests 11 to 15 in docs/user_testing_documentation.md, in this
   order, because each one depends on the last having worked:

   - **Test 11**, one course end to end. It is the single most important
     manual test in the phase and it closes the live halves of MG-AC-1 and
     MR-AC-11 along with success criteria that no automated test can reach.
     Step 16 produces the first real cost figure.
   - **Test 12**, the three week warning, which also carries the band
     calibration in step 10.
   - **Tests 13 to 15**, approval behaviour, the spend ceiling, and the two
     new crash points.

   **Two release obligations are still open.** The backup and restore drill
   must be re-executed against both artifacts, because ADR 0010 made a
   complete restore two files rather than one and AC-20's claim is stale until
   it has been. And the four relevance band values in ADR 0006 parameter 19
   are calibrated against a real result set in manual test 12, since they are
   the least grounded numbers in the system. The third obligation, backfilling
   the worker handler's unit coverage, is discharged.

   **Two values stay assumptions until real data replaces them**: the 1.00 USD
   median cost target and the four band numbers above.

   **One thing the suite cannot tell you.** Every automated test runs against a
   fake model and a fake search adapter, so the whole suite is silent on
   whether a real syllabus is worth reading. `wiser plan-course --concept X`
   drives the real worker with real vendors when keys are present, and is the
   cheapest way to iterate on prompts before putting a course in front of
   anyone.

9. Add WhatsApp as a second channel if and when the product proves out.
   Registered on the checklist, deliberately unscheduled.
10. **Verify the minutes fix on the live bot.** Applied 2026-11-21 and green
    against fakes. Answer the minutes question with "1 hour a day. No days
    off", "half an hour", "30-45 minutes" and "5 hours a week", expecting 60,
    30, 38 and a re-ask. It needs the OpenRouter key from item 8, and is the
    only check that the provider accepts the new `intake_minutes` schema.
    Passing flips the fix plan to `verified`.
11. **Fix restates-concept-wipes-intake. Done 2026-11-21, verified.** The
    prefix heuristic is removed (docs/fixes/fix_plan_restates-concept-wipes-intake.md),
    so "No, about an hour" is read as 60 minutes rather than as a new
    concept. Fixed ahead of course-planner v2, as ADR 0016 required.
12. **Course-planner v2: active days per week. Built 2026-11-21.**
    docs/plans/implementation_plan_course-planner_2.md is `approved`, with
    ADR 0016 and a QA section (CP-AC-18 to 29, all blocking, all automated).
    It captures days per week from intake replies with no new question
    (default 7), sends a short reply that mentions days to the extraction
    slot, derives calendar length as study days x 7 / days, measures the
    three-week warning in calendar time, and converts weekly totals in the
    minutes answer. Phase 2 ships with v2. What remains is manual test 28
    with the real model, alongside item 8.
    **Added 2026-11-21 from the Phase 3 architecture review, resolved the
    same day:** v2 M3 redefined `scheduled_day` as a calendar day, but the
    Phase 3 session engine needs the study-day index, because a sliding
    schedule moves calendar dates. The user decided that `scheduled_day`
    stays the study-day index, with calendar dates derived for display. v2
    M3 and its success criterion 2 are clarified in place, and the ADR 0011
    amendment records it. v2's architecture review inherits this as a
    constraint, not an open question.
13. **Verify the Telegram Markdown fix on the live bot.** Applied 2026-11-21
    and green against fakes. Plan a course over Telegram and confirm the
    syllabus shows no `**`, `---` or `-` bullets, with blank lines between
    sections and `•` for subtopics. Passing flips the fix plan to `verified`.
14. **Phase 3 (M3, learning loop): built 2026-11-21; manual tests 16 to 27 and release are next.**
    **Built** on `feat/learning-loop` in commits 7992460, e416d92, 195f06b
    and 1c6afc0, after course-planner v2: the router, the session machine,
    the quiz engine, the memory layer and the slot picker, with hand-rolled
    Google Calendar and mem0 adapters behind ports. 875 tests pass. What is
    open: every Phase 3 manual test (they need the real gateway, mem0, a
    Google OAuth client and a Fernet key), a person confirming the 20 labels
    in backend/evals/grading_set.json before the QE-AC-12 gate is run, and
    live confirmation of the Google and mem0 API assumptions listed in the
    slot-picker and memory-layer feature docs. Deviations, all recorded in
    the feature docs: free-form questions are told from chatter by rule
    rather than a model, LangGraph is not used inside session steps, and
    preferences are recognised by a phrase pattern.
    Interviewed 2026-11-21 on branch `feat/learning-loop`, with architecture
    settled the same day in ADRs 0011 to 0015 and the Phase 3 amendment to
    ADR 0006 (parameters 23 to 37), QA defined, and four tracking plans
    written, all `draft` on the PostHog gate, with a shared review seven days
    after the first course's approved end date or 45 days after ship. Plans:
    docs/plans/implementation_plan_session-engine_2.md (the spine, v1
    superseded), and quiz-engine, memory-layer and slot-picker at v1, all
    `approved`. 72 acceptance criteria across SE-AC (27), QE-AC (15), ML-AC
    (14) and SP-AC (16), and manual tests 16 to 27, including the
    release-blocking grader gate (test 17, 17 of 20) and a compressed
    three-study-day course (test 18). Full PRD scope, including Google
    Calendar and hosted mem0. Choices made in discovery: stepwise sessions,
    reading-led lessons with a labelled generated fallback, three questions
    per session (one per format), sessions open until answered with a
    sliding schedule against an immutable approved end date, Leitner reviews
    (1, 2, 4, 8 days) riding on sessions, three-band grading scored 1, 0.5
    and 0, CLI loopback OAuth for the calendar, a preferred-window slot
    rule, and pause, snooze, skip and free-form questions as controls.
    **Decisions locked by the user on 2026-11-21, after metrics-mode:**
    `/endcourse` with a confirmation reply ends a course early (session-engine
    v2); "missed" is defined now as a recorded flag that nothing in Phase 3
    acts on (v2, chosen over deferring); picks are made at scheduling time
    and slot-picker S1, the fire-time re-check, is promoted to Must, so
    SP-AC-15 blocks release; every Should item in the four plans is committed
    to the build, with its criterion still advisory unless promoted; if mem0
    needs the account's own model key after its free period, one is supplied
    and its embedding spend sits outside the OpenRouter ledger (ADR 0013
    amendment, chosen over falling back to Postgres recall); the calendar
    account is a personal Gmail account (ADR 0015 amendment); and the PRD is
    updated to v1.7 to match the ADRs. **One fact still to confirm:**
    whether mem0 needs that key, and how it accepts one, when the account is
    created. **Sequencing, confirmed:** course-planner v2 (item 12) first,
    then Phase 2's real-vendor tests (item 8) against v2, then Phase 3
    implementation.
15. **Phase 4 (M4, accountability): built 2026-11-24; manual tests 29 to 36 and release are next.**
    **Built** on `feat/accountability` in commits 6358a24, 5bbf700, e21a99f,
    1d7d9c0 and c8eb0b5 (see Implementation state of Phase 4). Merged into
    `main` and pushed on 2026-11-24.
    **What is open, in order:**
    - A person confirms the drafted labelled sets in `backend/evals/`
      (`source_set.json`, `approval_set.json`, `verify_intent_set.json`) and
      sets `confirmed` to true; the gate commands refuse an unconfirmed set.
    - Manual tests 29 to 36 with the real gateway and search, including the
      gates in test 35 (`wiser verify-eval`, 8 of 10; `wiser approval-eval`,
      zero false approvals). These also need the Phase 1 to 3 prerequisites
      in items 1 to 8 and 14.
    - Release-mode for the three plans.
    The Could items (C1 in each plan) are deliberately not built.
    Phase 3 was merged into `main` by fast-forward on 2026-11-23, and Phase 4
    is planned on branch `feat/accountability`. Three plans, all `draft`:
    docs/plans/implementation_plan_nudge-policy_1.md,
    docs/plans/implementation_plan_weekly-replan_2.md (v1 superseded the same
    day) and docs/plans/implementation_plan_material-verifier_1.md. Built in
    PRD order: nudge-policy, then weekly-replan, then material-verifier.
    **Discovery (interview-mode):** one nudge a day for three days, then an
    automatic pause with reason `missed` and no end-date credit; nudges are a
    template per level plus one model line, with a template-only fallback; a
    session stalled mid-quiz gets the same cadence through a no-progress
    trigger, leaving `missed` as defined; the summary and re-plan go in one
    message every 7 active days, with one reminder; `/resume` from a `missed`
    pause proposes a re-plan, merged with a weekly one due within 2 days;
    verification by `/verify <n>` or plain language with a confirmation,
    read-list items only, up to two confirmed alternatives, and a skipped
    topic falls back to its alternatives or the lesson. Completion is
    measured against the latest approved re-plan (user decision).
    **Architecture (2026-11-24), ADRs 0017 to 0020, all accepted:** three new
    owners on the router, `nudge`, `replan` and `verifier` (the user chose
    this over nudges inside the session engine); one pending request per
    course; unknown timer kinds become routing errors; every Phase 4 call on
    the run budget, checking the ceiling first and degrading rather than
    pausing; nudge timers guarded at fire time against a new
    `last_progress_at`; `/resume` from `missed` re-sends the pending step;
    re-plans reinforce through existing reviews (box reset, review cap 3)
    rather than review sessions, which narrowed weekly-replan to v2; the
    end-date shift is 3 days in total from the first approval; plain-word
    re-plan approval and plain-language verify requests are read by model
    classifiers behind gates, with `/approve` and `/verify` as deterministic
    routes; the verifier grades the stored extract into one verdict, marks a
    skip with a separate `not_recommended` flag, and shares the researcher
    with the planner. ADR 0006 Part 5 adds parameters 38 to 48 and five task
    slots. ADR 0011 is amended, including a correction to decision 3 (the
    free-form path is a rule, not a model). ADR 0012 is amended for Phase 4
    spend. Migration 0005 carries every schema change.
    **Linked files updated the same day:** session-engine v2 M8 and M9
    clarified in place (the approved end date moves only by an approved
    re-plan; the `missed` resume branch), the session-engine tracking plan
    (latest approved end date and planned count, first-approval values, the
    `missed` pause reason, the review anchor fixed on the first approved end
    date), and the PRD to v1.8.
    **QA (2026-11-24):** 62 acceptance criteria. NP-AC-1 to 16 and the
    shared P4-AC-1 to 9 live in the nudge-policy plan; WR-AC-1 to 21 and
    MV-AC-1 to 16 in their plans. Manual tests 29 to 36 in
    docs/user_testing_documentation.md, including a release-blocking gate
    (test 35): at least 8 of 10 source verdicts matching a person's labels,
    a recorded deviation from the PRD's 85 percent chosen for the small
    sample, and zero false approvals on a labelled set of about 30 replies.
    Four edge cases promoted to blocking: progress racing a nudge, local day
    boundaries, an approval racing a lapse, and clashing pending requests.
    One new dev-only test aid, `wiser dev-seed-progress`, which seeds past
    sessions and back-dates approval so a weekly message can be reached
    without a week of sessions. Three new labelled sets to write and confirm:
    `source_set.json`, `approval_set.json` and `verify_intent_set.json`.
    The stale session-engine criteria were amended the same day: SE-AC-6,
    SE-AC-24, automated case 5, and manual tests 19 and 20 now say a slip or
    pause never moves the approved end date and only an approved re-plan
    does.
    **Metrics (2026-11-24):** three tracking plans, all `draft` on the shared
    PostHog gate. North stars chosen by the user: stall recovery rate for
    nudge-policy (stalls ending in progress before the end of day 3,
    provisional 60%), reinforced-topic recovery for weekly-replan (weak
    topics whose next two reviews after an approved re-plan are correct or
    partial, provisional 60%), and skip resolution rate for
    material-verifier (skip verdicts ending with a confirmed alternative,
    provisional 50%). One shared review, seven days after the first
    approved end date (`first_end_date`) of the first course run with
    Phase 4, or 45 days after ship. New events: five for nudges, seven for
    re-plans, six for the verifier, all content-free.
    **Approved by the user on 2026-11-24** after a check that no decision
    was pending: all three plans have no open questions.
    **Carried risk:** Phases 1 to 3 have not yet run against real vendors
    (items 1 to 8 and 14), so Phase 4 is a fourth layer verified only
    against fakes.

16. **Phase 5 (M5, surfaces): built 2026-11-25, every plan item included; manual tests 37 to 50, the release gates and release are next.**
    **Built** on `feat/surfaces` in commits 6186ed2 (schema, parameters,
    vendor settings), ce3195d (voice), b6176a2 (settings record), e9e112a
    (dashboard API), f68b9ca (Composio calendar), a2bc7c6 (front end and
    Caddy), 9ce995e (Octen fallback) and 359f155 (settings confirmation,
    `wiser octen-search`, the DA-AC-12 guard), documented in 2a65090. Later
    the same day, at the user's request that every Phase 5 item be built:
    96377fa and 8cf1bac (the remaining Should and Could items, migration
    0007, parameters 60 to 62), 1205e6a (their ADR amendments, criteria
    DA-AC-23 to 25, SF-AC-17 and 18, SP-AC-17 and 18, manual tests 48 to 50),
    7412b7e and 6d3a32e (the SF-AC-7 fix,
    docs/fixes/fix_plan_octen-empty-after-exa-error.md, and the completion
    figure PRD section 4 asks for), 97cb0f3 and a02c308 (tests for every
    blocking criterion an audit found untested or partly tested, the
    dashboard M17 local-development fakes, the startup single-process guard,
    and a secret scan fix), 881c0d7, and 09522aa (parameter 62 off by
    default, as the user chose). 1204 tests pass and eleven import
    contracts hold. Pushed and fast-forwarded into `main` on 2026-11-25; manual testing and vendor setup are deferred by the user to the end. The plans stay `approved` until
    release-mode.
    **Status against the plans:** every Must, Should and Could in the three
    Phase 5 plans and in slot-picker v2 is built: dashboard S1 (health
    strip), S3 (next check-in preview) and C1 (course log); search S2
    (per-provider counter) and C1 (Exa short circuit); slot-picker C1 (least
    busy day) and C2 (calendars that count as busy). An audit mapped every
    Must and criterion to code and tests; every blocking criterion now has an
    automated test, per the three test forks' reports and the spot checks
    after them, except those the plans assign to manual tests (VA-AC-17,
    VA-AC-18, DA-AC-19, SF-AC-15). Advisory criteria still without an
    automated test: VA-AC-6 (a lapsed request), VA-AC-16 (a mixed voice and
    typed batch) and DA-AC-21 (look, manual test 42). The test telemetry now
    keeps unscrubbed properties, so content-free assertions can fail.
    **Decisions taken with the user at the end:** parameters 60 and 61 kept
    (3 Exa errors, 10 minutes); parameter 62, slot-picker C1, **off by
    default**, because a check on repeated moves showed they compound (at 5
    days a week, 9 check-ins in 28 days instead of 20 in the worst case), so
    SP-AC-7 holds as written by default; the verifier's "no alternative
    found" after an Exa error and an empty Octen answer kept.
    **Changed behaviour to know:** SP-AC-11 now allows the list-calendars
    tool for C2; an Exa error followed by an empty Octen answer now
    reformulates (SF-AC-7) and, in the verifier, ends as "no alternative
    found" rather than a timer retry.
    **Implementation notes recorded in the feature docs:** the timezone fold
    runs on a `settings` timer at the local midnight; DA-AC-12's guard checks
    that only the settings record writes the live fields; the link code
    appears in its outbox row's body (only the hash is in `telegram_link`);
    the API process alone (`wiser.api`) would hold a stale settings holder,
    which is why production runs `wiser.run`.
    **What is open, in order:**
    - A person confirms the ten spoken items in `backend/evals/grading_set.json`
      and records and labels twenty voice notes in
      `backend/evals/voice_set_labels.json` (manual test 40, a release gate).
    - Accounts and keys: ElevenLabs, a Supabase project (sign-up off, the
      learner's user created, the code email template), a Composio account
      with a Google Calendar auth config, an Octen key, and a host with a
      domain for the dashboard.
    - Manual tests 37 to 50, starting test 44 Part A on day one for the
      8-day Composio gate, with the Phase 1 to 4 prerequisites still open
      (items 1 to 8, 14 and 15).
    - Interview-mode corrects two PRD passages the approved plans overtook:
      Octen for content extraction (PRD 6.1 and 9.1; a Won't in the
      search-fallback plan) and voice as a fourth quiz format (PRD 5.3 and
      8.1; built as a way of answering the existing formats). Also open
      against the PRD, outside every Phase 5 plan: separate source grades
      (PRD 5.4) and whether the learner responded to a nudge (PRD 7.2).
    - Release-mode for the three plans and slot-picker v2.
    Planned on branch `feat/surfaces`, cut from `main` after the Phase 4
    merge. Three plans, in PRD order:
    docs/plans/implementation_plan_voice-answers_1.md,
    docs/plans/implementation_plan_dashboard_1.md and
    docs/plans/implementation_plan_search-fallback_1.md.
    **Discovery (interview-mode, user decisions 2026-11-25):** the dashboard
    ships every PRD section 5.4 view; editable settings are exactly the set
    Phases 1 to 3 deferred (timezone, quiet hours, check-in window and fixed
    slot) plus calendar connect and disconnect; the calendar moves to
    Composio as a full replacement of the ADR 0015 path, so Wiser stores a
    Composio connection reference and no Google token, and the CLI loopback
    flow and Fernet cipher are retired; a voice transcript is accepted
    wherever typed text is, except approvals and pending confirmations,
    which stay typed only; Octen covers search only and runs inside the call
    when Exa errors or returns nothing, before any reformulation or timer
    retry.
    **Closed 2026-11-25 after vendor research (no open questions remain in
    any of the three plans):** ElevenLabs `scribe_v3` with the language
    fixed, confidence from mean word log probability, cost in the same
    ledger under the ceiling of the scope in force (2 USD planning, 3 USD
    run), vendor audio retention accepted; Composio's managed app with its
    default `calendar` and `calendar.events` scopes (accepted over a
    freebusy-only grant) and its one-year payload logs accepted, with only
    the free and busy tool ever called; a timezone change applies from the
    next local day; settings changes go through the inbox and the worker;
    the dashboard is a static export behind Caddy; Octen has no relevance
    score, so every Octen hit goes to the model judgement, the fallback
    lives in the researcher's search step, and every provider call counts
    against the course search cap.
    **Approved by the user on 2026-11-25** with no open questions in any
    of the three plans.
    **Architecture (2026-11-25), ADRs 0021 to 0024, all accepted:** a
    pre-routing voice stage in the same run; a live settings holder in the
    single process with changes applied through the inbox; held messages
    recomputed when quiet hours change; the link code exempt from quiet
    hours (ADR 0014 amended); the existing strict settings validator reused;
    Composio superseding ADR 0015 decisions 1 to 4; the Octen fallback in
    the researcher with the shared judgement cap raised from 10 to 30 and one
    verifier call reserved for Octen. ADR 0006 Part 6 adds parameters 49 to 59.
    Migration 0006 carries every schema change. The plans were corrected in
    place where the survey contradicted them (the voice ceiling is the scope
    in force, batch joining happens at grading, validation is the existing
    rule, Octen hits fetch directly).
    **QA (2026-11-25):** VA-AC-1 to 19, DA-AC-1 to 21, SF-AC-1 to 16 and
    the shared P5-AC-1 to 5 (in the voice-answers plan). The Phase 2 to 4
    release rule carries over with dashboard security added as blocking.
    Blocking real-world gates: voice threshold calibration on 20 real
    recordings (9 of 10 clear accepted, 8 of 10 muddled rejected), spoken
    answer grading at 8 of 10, and all three Composio gates, including a
    connection still working 8 days after connecting, started on the first
    day of manual testing. Two edge cases promoted to blocking: a settings
    change racing a due check-in, and a timezone change across local
    midnight or daylight saving. The front end is covered by API tests in
    pytest and manual tests, with no JavaScript test toolchain (user's
    pick). Manual tests 37 to 47 in docs/user_testing_documentation.md;
    test 16's connection steps are superseded by test 44. New test aids:
    `wiser transcribe`, `wiser voice-eval`, `wiser grade-eval --spoken`,
    `wiser next-slots --record-fixture` and `wiser octen-search`.
    **Metrics (2026-11-25):** three tracking plans, all `draft` on the
    shared PostHog gate, every choice a metrics-mode recommendation accepted
    under the user's delegation. North stars: voice answer success rate
    (spoken answers graded with no typed follow-up, provisional 80%),
    calendar-connected study days (provisional 90%, because the dashboard
    is now the only way to keep the calendar live), and outage-covered topic
    rate (70%, matching SF-AC-15). One shared review, seven days after the
    first approved end date of the first course run with Phase 5, or 45
    days after ship. Fifteen new events, all content-free; `modality` added
    to two quiz-engine events and `provider` to four researcher events, with
    the researcher's judgement ceiling raised to 30.
    **Blast radius to watch:** the settings record replaces environment
    reads of timezone and quiet hours in about a dozen modules, including
    the sender, the worker and the slot picker.
    **Carried risk:** Phases 1 to 4 have not shipped and have not run
    against real vendors (items 1 to 8, 14 and 15). Phase 5 adds three more
    vendors (ElevenLabs, Composio, Octen) plus Supabase, and is the first
    phase that needs a host for its main surface.

## Architecture Decisions

| ADR | Decision | Status | Feature |
| :---- | :---- | :---- | :---- |
| 0001 | Postgres-only event backbone, hand-rolled. No queue library, no execution engine. Amended 2026-11-18 with a fifth, non-backbone `system_state` table for operational cursors that cannot be derived or held in memory. Amended 2026-11-20: ADR 0010 adds a second backed-up artifact, so a complete restore is now the database dump plus the file archive from the same run. | accepted, amended | event-backbone |
| 0002 | Single application process across three Compose services, with a binding module boundary so a later split stays a config change. | accepted | event-backbone |
| 0003 | Out-of-band alerts. Originally a Telegram bot; amended 2026-11-18 to email, because ADR 0005 made Telegram the primary channel and destroyed the independence the alert path required. | accepted, amended | event-backbone |
| 0004 | PostHog Cloud for product analytics. Amends ADR 0001's single-datastore consequence; Postgres stays authoritative. Corrected 2026-11-20: its claim that a `pg_dump` restore recovers everything did not survive ADR 0010. | accepted, amended | event-backbone |
| 0005 | Telegram Bot API as the primary channel, replacing WhatsApp through Unipile. Both transports implemented, with the webhook drain as the recovery path. | accepted | event-backbone |
| 0006 | Stack selections (Python 3.13 with uv, GitHub Actions plus pre-commit, Resend, PostHog US) and concrete values for all seven operational thresholds. Amended 2026-11-20 with Part 3, fifteen Phase 2 parameters plus OpenRouter and Exa as vendors. Its obligation to revisit the claim lease was discharged there, not deferred again: the lease stays at 5 minutes because the 120 second step budget caps a run well inside it. Amended 2026-11-21 with Part 4, Phase 3 parameters 23 to 37 plus mem0, Google Calendar and `cryptography` (36 and 37, the missed cutoff and the end-course confirmation window, added later the same day). Amended 2026-11-24 with Part 5, parameters 38 to 48 for Phase 4 and five task slots. | accepted, amended | event-backbone, model-gateway, course-planner, material-researcher, session-engine, quiz-engine, memory-layer, slot-picker |
| 0007 | Planner execution is a Postgres step machine, one bounded step per run, chained by self-enqueued continuation events rather than timers. LangGraph adopted with no checkpointer, so there is one commit authority. The handler seam becomes async and `RunOutcome` carries domain writes into the existing single transaction. | accepted | course-planner |
| 0008 | OpenRouter gateway hand-rolled on httpx, default model plus per-task overrides, no fallback model. Provider-reported cost is authoritative. Fails closed in production and uses a fake in development. 2 USD per course ceiling that pauses for explicit resume. Amended 2026-11-20: spend commits in its own transaction, a deliberate exception to ADR 0007, because a ceiling enforced from spend recorded only on success cannot stop a crash loop. The same amendment names the model slots, Sonnet by default and Haiku for reply classification. Amended 2026-11-21: ADR 0012 adds a separate running budget. | accepted, amended | model-gateway, session-engine |
| 0009 | Exa for research, with relevance bands relative to the result set rather than absolute, because the score is query-dependent. Verified content is stored in Postgres so it inherits the existing backup and restore drill. Failure retries on a timer, then proceeds and names the topics with no material. | accepted | material-researcher |
| 0010 | Course state splits across Postgres for the structured spine and markdown for narrative, with markdown on a named Docker volume and the backup and restore path extended to cover it. | accepted | course-planner |
| 0011 | A session machine beside the planner, with an event router above both that assigns every event an owner. Deterministic command table, state-first routing inside a session, every model call (grading included) a step with a deadline, a new `session` timer kind, owner-tagged continuations. LangGraph stays within a step. Records the `scheduled_day` conflict with course-planner v2. Amended 2026-11-21: `/endcourse` with confirmation, the `missed` flag, and `scheduled_day` resolved as the study-day index. Amended 2026-11-24: three Phase 4 owners, a correction to decision 3 (free-form questions are told by rule), and the no-progress trigger beside decision 4. | accepted, amended | session-engine, quiz-engine, course-planner |
| 0012 | Separate spend budgets for planning (2 USD) and running (3 USD) a course, from an estimate of 0.10 to 0.14 USD per session uncached. A run breach pauses the course. Amended 2026-11-24: Phase 4 calls run on the run budget, check the ceiling first and degrade rather than pause. | accepted, amended | session-engine |
| 0013 | Learner facts recorded in Postgres with mem0 as a recall index called with `infer: false`, so every model call stays in the ledger. Course file entries upserted by marker. PRD 7.2 met by the log and backups rather than git, a recorded deviation. Amended 2026-11-21: if mem0 needs the account's own model key, one is supplied, with its embedding spend outside the ledger as a recorded deviation. | accepted, amended | memory-layer |
| 0014 | Replies to the learner's own message within 15 minutes are exempt from quiet hours. Check-ins and anything Wiser starts are always held. A recorded deviation from PRD 5.2's literal wording. Amended 2026-11-25: a Telegram link code requested from the dashboard is exempt the same way. | accepted, amended | session-engine, dashboard |
| 0016 | Course-planner v2: a keyword prefilter sends short intake replies that mention days to the extraction slot; the minutes call reports active days and weekly totals, divided in code; `estimated_days` read as study days, with calendar length derived. | accepted | course-planner |
| 0017 | Phase 4 owners on the event router: `nudge`, `replan` and `verifier` packages and timer kinds; unknown timer kinds become routing errors; one pending request per course; gated model classifiers for plain-word re-plan approval and verify requests, handing back to the session engine; every Phase 4 call on the run budget, checking the ceiling first and degrading rather than pausing. | accepted | nudge-policy |
| 0018 | Nudges on a no-progress trigger with a new `last_progress_at`, a pure policy registry selected by configuration, fire-time guards, drop rules applied before queueing, a `nudges` log, the `missed` pause reason, and a `/resume` branch that re-sends the pending step. The `missed` flag is unchanged. | accepted | nudge-policy |
| 0019 | The re-plan owner: weekly clock on active days, a deterministic summary, a validated structured proposal, reinforcement through Leitner resets and a review cap of 3, new write ops for topic spans and course plan fields, a 3-day total end-date cap from the first approval, and completion re-based on the latest approved plan with first-approval values kept. Amended 2026-11-24: the end date is fitted from today, within the same 3-day total cap. | accepted, amended | weekly-replan |
| 0020 | The material verifier: stored-extract grading into one verdict, a `not_recommended` flag separate from the ingest decision, alternatives through a researcher shared with the planner under per-request caps, and confirmed items inserted with course and topic ids. | accepted | material-verifier |
| 0015 | Google Calendar free and busy only, hand-rolled loopback OAuth with PKCE, the Personal user type (never Testing status, whose tokens expire in 7 days), and the refresh token encrypted at rest in Postgres. Amended 2026-11-21: the account is a personal Gmail account. Decisions 1 to 4 superseded 2026-11-25 by ADR 0023; decisions 5 to 7 stand. | accepted, partly superseded | slot-picker |
| 0021 | Voice answers: a pre-routing transcription stage in the same run, a typed-reply guard over every confirmation state, ElevenLabs `scribe_v3` behind a `wiser.speech` adapter, confidence from mean word log probability, a spoken-letter normaliser for multiple choice, a separate echo message, and spend in the ledger under the scope in force. | accepted | voice-answers |
| 0022 | A singleton settings row seeded from the environment, a live settings holder valid in the single process, changes applied by a `settings` owner through the inbox (held messages recomputed, next check-in re-picked, timezone from the next local day), PyJWT verification of Supabase tokens, a hashed Telegram link code, read-only views on existing readers, and a static export served by Caddy. | accepted | dashboard |
| 0023 | The calendar connection through Composio's managed app with default scopes, free and busy read through one tool, connection state written through the inbox, the Google OAuth code and token cipher removed, and release gates for the undocumented token lifetime and response shape. Supersedes ADR 0015 decisions 1 to 4. | accepted | dashboard, slot-picker |
| 0024 | Octen as a search fallback inside the researcher's search step, every provider call counted, Octen hits judged by the model with the shared judgement cap raised to 30, one verifier call reserved for Octen, a `provider` column, direct fetch shared by both adapters, and a search auth alert. | accepted | search-fallback |

## Changelog

- 2026-11-25: Every remaining Phase 5 plan item built, at the user's
  request: the dashboard's health strip, settings preview, course log and
  completion figure; the search counter and Exa short circuit; the slot
  picker's least busy day and calendar choice; and the dashboard's local
  development fakes (M17). An audit against the four plans found one blocking
  criterion failing (SF-AC-7, fixed) and blocking criteria without full
  tests, now covered. 1204 tests pass. Parameters 60 and 61 kept; 62
  (slot-picker C1) set off by default after repeated moves were shown to cost
  pace.

- 2026-11-25: Phase 5 built on `feat/surfaces`: voice answers, the settings
  record and settings owner, the dashboard API and front end with Supabase
  sign-in and the Telegram link, the Composio calendar connection replacing
  the Google token path, and the Octen search fallback. 1082 tests pass,
  eleven import contracts hold. Feature docs written for the three features;
  the slot-picker, session-engine, event-backbone, quiz-engine,
  material-researcher and material-verifier docs and DOCUMENTATION.md
  updated. Plans stay `approved` until release-mode.

- 2026-11-25: Phase 5 tracking plans written for voice-answers, dashboard
  and search-fallback, on the user's delegation to metrics-mode's
  recommendations. The quiz-engine and material-researcher tracking plans
  gain the `modality` and `provider` properties, `search_completed`, and the
  judgement ceiling of 30.

- 2026-11-25: Phase 5 QA defined. Acceptance criteria, evaluation rules,
  automated test cases and edge cases added to the three Phase 5 plans,
  with shared criteria P5-AC-1 to 5. Manual tests 37 to 47 added; test 16's
  connection steps and prerequisites 10 and 11 marked superseded.

- 2026-11-25: Phase 5 architecture recorded in ADRs 0021 to 0024, with ADR
  0006 Part 6 (parameters 49 to 59, accepted as a set) and amendments to
  ADRs 0002, 0014 and 0015. The three Phase 5 plans gain their chosen
  approach sections and in-place corrections. Linked files brought in line
  the same day: slot-picker plan v2 (v1 superseded), the slot-picker
  tracking plan, the PRD to v1.9, and `dashboard/README.md`. The slot-picker
  feature doc still describes the built ADR 0015 path and is updated by
  documentation-mode when the Composio change is built.

- 2026-11-25: Phase 5 planned on `feat/surfaces`. Three plans registered as
  v1 `draft`: voice-answers, dashboard and search-fallback. The dashboard
  scope adds the calendar connection through Composio as a full replacement
  of the ADR 0015 token path, which widens M5's dependencies to a Composio
  account and an Octen key. Later the same day every open question was
  closed after vendor research and user decisions, and all three plans were
  approved. Architecture-mode is next.

- 2026-11-21: Fix course-dates-anchored-at-planning-start applied and
  verified. A course's dates came from the day planning began, in UTC, while
  its first check-in came from approval, so a draft approved two days late
  marked every session two days behind and moved the approved end date out of
  reach. The planner now sets the start date the day after approval in local
  time, the first check-in reads it, and the syllabus says its dates are
  provisional. ADR 0011 gains a note. 878 tests pass.

- 2026-11-21: Phase 3 built: session-engine v2, quiz-engine, memory-layer and
  slot-picker, plus the Must fixes a crawl against the plans found missing
  (the reported log, explanations that worked, fact redaction, question
  source items, re-ask once, study day and week, review formats). Feature
  docs written for all four; DOCUMENTATION.md, the course-planner and
  event-backbone docs updated for the router, the quiet hours exemption and
  the worker's write order. 875 tests pass. Plans stay `approved` until
  release-mode.

- 2026-11-21: Course-planner v2 built. Active days per week is captured from
  any intake reply without a new question, stored on the course (migration
  0003), and drives the end date, the three-week warning, the weeks figure
  and the displayed topic dates, while `scheduled_day` stays a study-day
  index. Weekly totals in the minutes answer are divided in code. 608 tests
  pass. Manual test 28 added.

- 2026-11-21: Fix restates-concept-wipes-intake applied and verified. A reply
  beginning "No, ", "actually" or "instead" at any intake question cleared
  every answer and became the concept. The heuristic is removed, and `/setup`
  with a different concept now clears the answers given for the old one.
  ADR 0016 accepted for course-planner v2: a keyword prefilter for active
  days and estimates read as study days, with QA defined (CP-AC-18 to 29).
  539 tests pass.

- 2026-11-21: Phase 3 decisions locked. Session-engine scope change: plan v2
  adds `/endcourse` with a confirmation reply and a recorded `missed` flag,
  and supersedes v1. Slot-picker S1 promoted to Must. Every Should in the
  four Phase 3 plans committed to the build. The `scheduled_day` conflict
  resolved as the study-day index, clarified in course-planner v2 in place.
  ADRs 0011, 0013 and 0015 amended, ADR 0006 gains parameters 36 and 37,
  tracking plans and manual tests updated (tests 26 and 27 added), PRD moved
  to v1.7. Sequencing confirmed: item 12, then item 8, then Phase 3.
  Acceptance criteria recounted at 72.

- 2026-11-21: Fix telegram-plan-markdown applied, verification pending a
  live-bot check. The syllabus and the length warning were written in
  Markdown, and the Telegram adapter sends plain text, so learners saw
  literal `**`, `---` and `-` bullets. Both messages are now plain text, and
  the draft prompt asks the model for plain text. Bold was given up rather
  than enabling an HTML parse mode across every outbound message. 541 tests
  pass.

- 2026-11-21: Course-planner scope change. Plan v2 adds active days per week
  and supersedes v1, which remains the description of what is built. Plan
  status is `draft`; nothing of v2 is implemented. Phase 2 ships with v2.

- 2026-11-21: Fix minutes-natural-language applied, verification pending a
  live-bot check. Intake refused "1 hour a day" because the minutes answer was
  parsed by a regex that took the first digits it found and knew nothing of
  units. Every minutes reply is now read by the model on a new slot,
  `intake_minutes`, and bounded to 5 to 240 in code; a range resolves to its
  midpoint. One extra model call per course setup. 537 tests pass.

  This corrects the slot story in the 2026-11-20 entry below, which named
  `setup_classification` as the only slot added beyond the plan. Three were
  added: `setup_classification`, `intake_extraction` (concept, level and goal
  out of a long reply, unrecorded until now) and `intake_minutes`.

- 2026-11-20: Phase 2 implemented. Seventy-one Python modules against
  forty-nine, 525 passing tests against 173, and five import contracts where
  there were three. Migration 0002 adds seven tables and amends two Phase 1 columns on
  `events`: `available_at`, which gives the retry path the backoff ADR 0006
  parameter 14 specifies, and a widened source constraint admitting
  `internal`, which is the self-enqueued continuation ADR 0007 chose over a
  timer. The gateway, the researcher and the planner are all shared layers,
  so the four modules stay independent and the processing core imports
  neither vendor.

  Four things were found while building that the plans had not anticipated,
  and each is recorded at the point it bites rather than only here. The
  relevance band parameter and its own acceptance criterion disagree on a
  result set whose best score sits just over the floor; the criterion was
  taken as the intent, so a set that does not clear the floor by the accept
  margin now rejects outright rather than escalating to a paid judgement.
  `available_at` had to be supplied by the application clock rather than
  defaulting to the database one, because the compressed-clock tests would
  otherwise have found nothing claimable, which is the rule in `wiser.clock`
  restated. The ledger row has to be written once per answered call rather
  than inside the dispatch loop, or a schema violation followed by a re-ask
  counts the same money twice and the ceiling fires early. And the update log
  has to live on the planner record rather than being appended to the file,
  because the entries are written several runs before the file is and a
  read-modify-write would duplicate a line on every retry.

  Two task slots named during planning were never created: `concept_narrow`
  and `concept_split` folded into the estimate, which returns both proposals
  on every call, because one call is cheaper than three. A slot was added in
  their place, `setup_classification`, which open question 4 requires and
  which no slot existed for. Its spend attributes to a per-day unattributed
  scope, since no course exists at that point and a fixed scope would
  eventually reach its ceiling and refuse every classification forever.

  A review before declaring the phase done found one defect the suite had not
  reached, and it is recorded because the window is subtle. The planner
  session row commits in its own transaction, since the partial unique index
  can only enforce one open conversation against a committed row. That leaves
  a window where the session exists and the run's outcome does not, so the
  `/setup` message is claimable again, and the replay was being captured as an
  intake answer: the concept would have become the literal command string, or
  worse the stated level. A retry that produces a different result is the one
  thing M11 forbids, and the crash tests all live in neighbouring windows
  without touching this one. A replayed `/setup` now re-seeds the concept
  idempotently, an unrecognised command during intake is answered rather than
  stored, and three integration tests cover it, each confirmed to fail
  without the fix.

  A second defect surfaced while writing the local runbook, and it was in the
  suite rather than in the system. `Settings(_env_file=None)` disables the
  dotenv file and nothing else, so every exported `WISER_` variable still
  reached every Settings the tests build. Operating Wiser locally means
  exporting several of them, and the quiet hours override in particular made
  nine tests fail for reasons unrelated to the code under test. CI never saw
  it because CI exports exactly one variable. The suite now strips ambient
  `WISER_` configuration before collection, keeping only `WISER_TEST_DSN`,
  and names what it ignored so nobody wonders why their export had no effect.
  A static test asserts the guard is still there. Two other tests were fixed
  in the same pass: they imported the conftest as a module, which resolves
  under `python -m pytest` but not under the `uv run pytest` that the README,
  the documentation and CI all use.

  A third defect was found while writing the setup guide, and it blocked the
  phase entirely under Compose. ADR 0010 listed "the non-root uid in the
  Dockerfile" as a consequence of adding filesystem code and nothing acted on
  it. Docker initialises a new named volume from whatever the image holds at
  the mount point, ownership included, so with no directory in the image the
  course volume arrived owned by root while the process runs as uid 10001.
  The startup check then did exactly what it exists to do and refused to
  start. The image now creates the directory as its own user, and a static
  test asserts the Dockerfile, the Compose mount and the setting default all
  name the same path. An existing deployment needs the stale volume removed
  once, because Docker never re-initialises a volume that already has content.

  The documentation correction ADR 0007 required is applied: this repository
  claimed in two places that the worker handler is a pure function and that
  replacing it changes nothing about the transaction boundaries. The handler
  is now async and performs network I/O. The boundaries did not move, and
  DOCUMENTATION.md now names the three mechanisms that keep that true rather
  than asserting purity it no longer has.

  No scope change, so the three plans stay at v1 and their status stays
  `approved`: release-mode owns the flip to `shipped`. Feature documentation
  written to docs/features/ for all three, each with a traceability matrix and
  its deviations recorded.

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
