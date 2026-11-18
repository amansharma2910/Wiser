---
type: adr
id: 0006
status: accepted
supersedes: null
related_feature: event-backbone
created: 2026-11-18
---

# 0006. Stack selections and operational parameters

## Context

An audit on 2026-11-18 found that five acceptance criteria in plan v4 could not be executed, because each tested against a threshold that no document defined: AC-6 (debounce window), AC-9 (lease window), AC-14 (watchdog threshold), AC-17 (release rate), and AC-19 (attempt budget). Two further parameters were described in prose without values: the ambiguous-send recovery threshold in ADR 0005 and the outbox backoff schedule.

Four stack choices were also unmade: no email provider was named despite ADR 0003 depending on one, no Python version or package manager existed despite the repository having no manifest at all, no CI platform was chosen despite QA mandating checks that run in CI, and the PostHog region was unselected despite being irreversible once a project exists.

This ADR closes all eleven. The stack choices were taken by the user; the parameter values are proposed engineering defaults.

## Options Considered

The four stack choices were each presented with alternatives and trade-offs, and are recorded under Decision with the reasoning that selected them. The seven parameters have no meaningful discrete alternatives: the question is what number, not which approach, so the reasoning for each value is given inline rather than as a options list.

## Decision

### Part 1: Stack and vendor selections

| Choice | Decision | Reasoning |
| :---- | :---- | :---- |
| Email provider | **Resend** | Free tier of 3,000 messages a month against an expected volume near zero. Simplest API of the candidates, and sending from their onboarding domain works before a custom domain is verified, so M14 is not blocked waiting on DNS. AWS SES was rejected because its sandbox requires a support request before it can mail an unverified address, which would sit between the project and a working alert path. Postmark was rejected on cost: its paid tier exceeds the VPS bill to deliver a handful of alerts a year. |
| Runtime | **Python 3.13** | Mature with complete ecosystem support across FastAPI, LangGraph, asyncpg, and Alembic. |
| Package manager | **uv** | Manages the interpreter as well as dependencies, so it replaces pyenv and makes the Dockerfile and local environment agree by construction rather than by discipline. Produces a real lockfile, which matters because a rebuild resolving different versions months later is precisely the kind of drift that makes a delivery bug unreproducible. |
| CI | **GitHub Actions, with pre-commit hooks** | The remote is already GitHub, so no new account and free at this scale. Two layers rather than one: pre-commit catches formatting and the ADR 0002 import check before a commit exists, Actions runs the full suite on push. On a solo project there is no reviewer to catch a skipped check, which is the same reasoning that rejected a review checklist for the module boundary. |
| PostHog region | **US Cloud** | PostHog's default and largest region. There is no EU nexus: one user, data the PRD classifies as low sensitivity, and multi-user is an explicit non-goal. Selecting EU would hedge against a scenario the current scope rules out. Revisit only if PRD section 7.3's condition is met and Wiser opens to other users. |

### Part 2: Operational parameters

Every value below is configurable. These are the defaults, and they are what the acceptance criteria assert against.

| # | Parameter | Value | Reasoning |
| :---- | :---- | :---- | :---- |
| 1 | Debounce window (AC-6) | **3 seconds** after the newest pending event | Long enough to coalesce the common case of a user sending two or three messages in quick succession, short enough that a single message does not feel abandoned. The cost is that every message waits 3 seconds before processing, which is acceptable for a learning agent and would not be for a chat product. |
| 2 | Claim lease timeout (AC-9) | **5 minutes** | Must exceed the worst-case run duration. Phase 1 runs are sub-second; Phase 3 adds model calls that may reach a minute or two. **This value is not safety-critical**, because the advisory lock, not the lease, prevents concurrent runs. A lease expiring under a live run cannot cause double processing, since no second run can acquire the lock. It only controls how quickly work is recovered after a crash. Revisit in Phase 3 if real run durations approach it. |
| 3 | Ambiguous-send recovery threshold | **60 seconds** in `sending` | A live send completes in a few seconds, so 60 gives roughly an order of magnitude of headroom before concluding the process died. On startup and periodically, rows older than this have the ADR 0005 redelivery policy applied. |
| 4 | Outbox attempt budget (AC-19) | **5 attempts**, then dead letter | Enough to ride out a transient outage; beyond this the system is hammering something that is genuinely broken, and a dead letter plus an alert is more useful than a sixth retry. |
| 5 | Outbox backoff schedule | **10s, 30s, 90s, 270s, 300s** (exponential, factor 3, capped at 300s), with full jitter | Spans roughly 12 minutes in total, which covers a restart, a brief network failure, or a short Telegram incident without extending so long that a dead letter arrives hours after the fact. Jitter prevents retries falling into lockstep with the scheduler tick. |
| 6 | Scheduler watchdog threshold (AC-14) | **3 minutes** without a completed tick | The tick is 60 seconds, so one missed tick is noise and three consecutive misses is a fault. **The value is chosen to sit inside the 5 minute timer accuracy target**, so the alert fires before the commitment is breached rather than after. That relationship is the point of the number, and if the accuracy target changes this must change with it. |
| 7 | Quiet hours release rate (AC-17) | **One message per 20 seconds** until the backlog clears | A normal overnight hold is one to three messages, so this is usually invisible. It matters after an outage, where it is the difference between a paced catch-up and waking to a wall of notifications, which is how an accountability agent gets muted. |

Two supporting values, recorded for completeness: webhook health is polled via `getWebhookInfo` on the same 60 second tick as the scheduler, and PostHog usage alerts at 10% of the free tier, as already stated in the tracking plan.

## Consequences

**Positive**

- The five blocked acceptance criteria become executable. AC-6, AC-9, AC-14, AC-17 and AC-19 now have concrete values to assert against.
- No external dependency remains unnamed. Every account needed for Phase 1 is now identified: a Telegram bot, a Resend account, a PostHog US project, and the existing GitHub remote.
- uv managing the interpreter removes an entire class of environment mismatch between local development and the container.

**Negative**

- Seven numbers chosen from reasoning rather than measurement. Each is defensible, and none is validated. Parameters 1, 5 and 7 shape user-visible behaviour and are the most likely to want adjusting once a real course runs.
- Resend, Telegram, PostHog and GitHub are now four external accounts for a single-user tool. Each is free at this scale, but each is a credential to hold and rotate.

**Obligations**

- Every value in Part 2 is read from configuration, never hard-coded. The acceptance criteria assert the configured value, not a literal, so tests do not need rewriting when a value is tuned.
- Parameter 6 is coupled to the 5 minute timer accuracy target. If that target moves, the watchdog threshold moves with it, and a comment in the configuration should say so.
- Parameter 2 is revisited in Phase 3 when real model-call run durations exist.
