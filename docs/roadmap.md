---
type: roadmap
created: 2026-11-17
updated: 2026-11-18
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
- [ ] weekly-replan: Automatic weekly re-plan and WhatsApp summary, applied only after approval (plan: none, status: not_started)
- [ ] material-verifier: On-request three-band source grading with core idea summary and confirmed alternatives (plan: none, status: not_started)
- [ ] voice-answers: ElevenLabs speech to text for Telegram voice message quiz answers (plan: none, status: not_started)
- [ ] dashboard: Next.js progress and settings view, Supabase email OTP login, one-time Telegram account link (plan: none, status: not_started)
- [ ] search-fallback: Octen fallback when Exa fails or returns nothing (plan: none, status: not_started)
- [ ] nudge-experiments: A/B testing of nudge cadences against the policy ID log (plan: none, status: not_started)
- [ ] cost-tracking: Per-run token and cost accounting (plan: none, status: not_started)
- [ ] whatsapp-channel: WhatsApp as an additional channel behind the existing adapter, deferred from v1 by ADR 0005 (plan: none, status: not_started)

## Business Objective Coverage

| Objective | Status | Evidence |
| :---- | :---- | :---- |
| Course completion: at least 70 percent of planned sessions completed by the approved end date | Not started | No course exists. The event-backbone tracking plan is infrastructure-scoped by design and does not measure this. First measurable at M3. Target lowered from the PRD proposal of 80 percent on 2026-11-17. |
| Quiz score trend: positive week-one to final-week movement in the rolling average | Not started | No quizzes exist. First measurable at M3. Target softened from the PRD proposal of 15 points on 2026-11-17. |

Infrastructure measurement for M1 is covered by docs/metrics/event-backbone_tracking_plan.md: a clean-day rate north star, four leading indicators, four hard-zero guardrails, and a seventeen event taxonomy. Its review is due at the first completed course or 30 days after ship, whichever is first.

## Unplanned Work

None. Items with `unplanned: true` in their frontmatter appear here.

## Next Up

1. Make the first commit. A `.gitignore` covering the Python, Docker, Postgres and Next.js stack was added on 2026-11-18 and verified against the secret patterns Phase 1 introduces, but the repository still has zero commits and a configured remote at github.com/amansharma2910/Wiser.
2. Create the four accounts Phase 1 needs, none of which cost anything: a Telegram bot via BotFather (then send it `/start` once), a Resend account for alert email, a PostHog project in the **US** region, and nothing further for GitHub since the remote exists. No SIM, no subscription, and no host: polling mode needs none.
3. Begin implementation of event-backbone. QA defines 24 acceptance criteria and 25 automated test cases, and the manual suite must be run in both transport modes.
4. Add WhatsApp as a second channel if and when the product proves out. Registered below, deliberately unscheduled.

## Architecture Decisions

| ADR | Decision | Status | Feature |
| :---- | :---- | :---- | :---- |
| 0001 | Postgres-only event backbone, hand-rolled. No queue library, no execution engine. | accepted | event-backbone |
| 0002 | Single application process across three Compose services, with a binding module boundary so a later split stays a config change. | accepted | event-backbone |
| 0003 | Out-of-band alerts. Originally a Telegram bot; amended 2026-11-18 to email, because ADR 0005 made Telegram the primary channel and destroyed the independence the alert path required. | accepted, amended | event-backbone |
| 0004 | PostHog Cloud for product analytics. Amends ADR 0001's single-datastore consequence; Postgres stays authoritative. | accepted | event-backbone |
| 0005 | Telegram Bot API as the primary channel, replacing WhatsApp through Unipile. Both transports implemented, with the webhook drain as the recovery path. | accepted | event-backbone |
| 0006 | Stack selections (Python 3.13 with uv, GitHub Actions plus pre-commit, Resend, PostHog US) and concrete values for all seven operational thresholds. | accepted | event-backbone |

## Changelog

- 2026-11-18: decision audit closed eleven open Phase 1 items in ADR 0006. Four stack selections (Resend, Python 3.13 with uv, GitHub Actions plus pre-commit, PostHog US) and seven operational threshold values. Five acceptance criteria that referenced undefined thresholds are now executable. Fixed a stale reference in AC-14 and annotated the superseded webhook contract in ADR 0001.

- 2026-11-18: channel changed from WhatsApp through Unipile to the Telegram Bot API (ADR 0005). Plan bumped to v4 superseding v3. ADR 0003 amended to move alerts to email. Full documentation sweep: PRD to v1.5 with a new section 11.3, architecture diagram, tracking plan taxonomy, and all 10 manual test procedures. Three external dependencies eliminated; one remains.

- 2026-11-18: metrics-mode complete for event-backbone. Tracking plan written with a clean-day rate north star and a seventeen event taxonomy. ADR 0004 records PostHog Cloud as the analytics destination and amends ADR 0001.

- 2026-11-18: event-backbone plan bumped to v3, superseding v2. The fake channel adapter promoted from C2 (Could) to M18 (Must), because all 25 automated test cases depend on it.

- 2026-11-18: qa-mode complete for event-backbone. 23 acceptance criteria, 25 automated test cases, 12 edge cases, and one documented gap added as section 12 of plan v2. docs/user_testing_documentation.md written with 9 manual test procedures. Test strategy: fake adapter plus recorded contract tests, in-process fault injection, compressed clock plus production assertion, static import check.

- 2026-11-18: event-backbone plan bumped to v2, superseding v1. Added S5, a periodic reconciliation poll, as a Should. No Must changed. Added a `.gitignore` matched to the ADR 0001 and 0002 stack.

- 2026-11-17: architecture-mode complete for event-backbone. ADRs 0001, 0002 and 0003 accepted, chosen approach recorded in the plan, no scope change so the plan stays at v1. All four plan open questions and all three PRD 11.2 items closed. Unipile webhook retry policy confirmed as five bounded retries requiring HTTP 200 within 30 seconds.
- 2026-11-17: event-backbone plan v1 created and approved. All six milestones and sixteen feature items registered. PRD section 11 updated to record the eight resolved decisions and the three new open items that surfaced during Phase 1 planning.
