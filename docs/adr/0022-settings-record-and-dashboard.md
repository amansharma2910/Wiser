---
type: adr
id: 0022
status: accepted
supersedes: null
related_feature: dashboard
created: 2026-11-25
---

# 0022. The settings record, a live settings holder, and the dashboard's API and hosting

## Context

docs/plans/implementation_plan_dashboard_1.md requires a Postgres settings
row that replaces environment configuration for timezone, quiet hours, the
check-in window and the fixed slot; changes made on a Next.js dashboard and
applied through the event inbox; Supabase email OTP; a one-time Telegram link;
and read-only views of the course. The calendar move to Composio is ADR 0023.

The survey of 2026-11-25 found:

- `get_settings()` is cached, so every service holds the one `Settings` built
  at startup. `tz` and `quiet_hours` are synchronous properties read in about
  forty places, including the sender's one-second loop, the worker's commit,
  the session engine, the slot picker, nudges, re-plans, the gateway's daily
  spend boundary and the health view.
- The deployment runs one process, `python -m wiser.run`, with the API,
  scheduler, worker and sender in it.
- `EventSource.INTERNAL` exists and routes by `payload.owner`, but only the
  worker inserts internal events today. Writes are described as `DomainOp`s
  and applied in one transaction by the worker. The run lock is a Postgres
  advisory lock.
- Held outbox rows keep the `send_after` computed when they were queued.
- `config.py` already validates more strictly than plan M9: the fixed slot
  must sit inside the window, and the window may not overlap quiet hours
  (ADR 0015 decision 7).
- The API has two routes and no auth or CORS. Caddy proxies everything to the
  app and has no static mount. The image builds from `backend/` only.
- No SQL metric views exist (ADR 0004 chose PostHog). `topics.status` is
  never updated after insert. The weak-topic inputs are assembled in a
  private re-plan function.
- No JWT library is installed. `cryptography` is.
- A link code sent by the bot is not a reply, so ADR 0014 holds it in quiet
  hours.

## Options Considered

### Settings propagation

- **A. An in-process holder.** Loaded at startup, replaced by the worker
  after it commits a change. Readers keep their signatures. No extra reads.
  Correct only in one process.
- **B. A snapshot per run and per poll.** Works across processes. One small
  read per second and a per-run value threaded through every service.
- **C. Per-use reads, as plan M8 said.** About forty synchronous readers,
  including pure policy code, become asynchronous or take a connection.

### Hosting

- **A. A static export served by Caddy**, built in a Node stage of a Caddy
  image. No new long-running process. Same origin as the API, so no CORS.
- **B. A Next.js server as a new Compose service.** Server rendering that a
  one-user, API-backed dashboard does not need, and a second process.

## Decision

**Settings A and hosting A**, chosen by the user on 2026-11-25 (hosting A at
plan approval). The specifics below form part of the decision.

1. **Settings row.** A singleton table `settings` (migration 0006):
   `timezone`, `pending_timezone`, `pending_timezone_from` (a local date),
   `quiet_hours_start`, `quiet_hours_end`, `checkin_window_start`,
   `checkin_window_end`, `checkin_fixed_slot`, `version`, `updated_at`. The
   migration seeds it from the current environment values. An audit table
   `settings_changes` records old values, new values, source and time.
   **Precedence.** Once the row exists it is the only source for these
   values; the environment values are its seed. At startup a missing row (a
   fresh or truncated database, as in the test suite) is inserted from the
   environment with no alert. Startup validation applies to the environment
   seed and to the row it loads, with the same validator (decision 6). An
   unreadable row (a database error) falls back to the environment values
   with one alert. `WISER_QUIET_HOURS_ENABLED` stays an environment-only
   debug override applied on top of the row's quiet hours.
2. **Live holder.** `LiveSettings` holds the current effective values. It is
   loaded from the row at startup and replaced by the worker immediately
   after a commit that changed the row. `Settings.tz`, `Settings.quiet_hours`
   and the window and slot accessors read from it, so no reader changes
   signature. A static source test fails if any module reads the
   environment-backed fields directly. A startup guard records that the
   holder is valid only because ADR 0002's single process holds; splitting
   the process requires revisiting this decision.
3. **Timezone from the next local day.** A timezone change sets
   `pending_timezone` and `pending_timezone_from` to the next local date in
   the old timezone. The holder resolves the effective timezone from the
   current instant, and the worker folds the pending value into `timezone`
   on its first run after the boundary. No past day is reclassified.
4. **Write path.** The API validates a change with the existing
   `config.py` rule (decision 6), then inserts an internal event with
   `payload.owner = settings` and returns 202. This is the first inbox
   insert from the API, and it uses `insert_internal_event`. A new
   `settings` owner applies it under the run lock as new `DomainOp`s:
   save the row, write the audit entry, recompute `send_after` for held and
   unsent outbox rows under the new quiet hours (chosen by the user), and
   re-pick the next pending check-in through the session engine's existing
   re-pick. The dashboard shows the change as pending until the row's
   `version` moves.
5. **Optional confirmation.** Plan S5's Telegram confirmation is an ordinary
   non-reply message, held in quiet hours.
6. **Validation.** One rule for startup and the dashboard: the existing
   `config.py` validator (ADR 0015 decision 7), extracted to a pure
   function. Plan M9 is corrected to match, chosen by the user.
7. **Authentication.** `PyJWT` with its crypto extra is added. FastAPI
   verifies each request's Supabase access token against
   `https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json`,
   fetched with async `httpx` and cached for parameter 57, accepting ES256
   or RS256 only, and checking signature, `exp`, `aud` (`authenticated`),
   `iss`, and `email` against the configured address. Public sign-up is off
   in the Supabase project and the one user is created there. Verification
   is pure CPU after the key fetch and runs inline.
8. **Telegram link.** `telegram_link` (migration 0006) holds the code hash,
   expiry (parameter 54), attempt count (parameter 55), lockout until
   (parameter 56), and once linked the Supabase `sub` and the linked time.
   Requesting a code inserts an internal `settings` event; the worker writes
   the hash and queues the code to the allowlisted chat. **ADR 0014 is
   amended** (chosen by the user): a link code requested from the dashboard
   is treated as a reply to the learner's own action and is exempt within the
   same 15-minute window. Verifying a code is a read and a counter update in
   the API's own short transaction on `telegram_link`, the only table the
   API writes directly besides the inbox.
9. **Link gate.** Every course and settings route returns 409 with a
   link-first body until `telegram_link.linked_at` is set.
10. **Views.** Read-only routes under `/api/dashboard/`, built on the
    existing repository readers (`course_scores`, `graded_answers`,
    `review_states`, `course_read_list` widened to include not-recommended
    items, `learning_sessions`, `next_session_timer`, `next_nudge_timer`) and
    new readers for the nudge log and upcoming timers. Topic status is
    derived from sessions (not started, in progress, done), because
    `topics.status` is never updated. The weak-topic inputs move from the
    private re-plan function to a public function beside `weak_topics`, so
    the dashboard and the weekly summary call the same code. The paused
    reason comes from `courses.paused_reason`.
11. **Hosting.** `infra/` gains a Caddy Dockerfile with a Node build stage
    that runs the static export of `dashboard/`. Caddy serves the files and
    proxies `/api/*`, `/health` and the webhook path to the app. Same origin
    means no CORS middleware. Local runs use an `http://` site address.
12. **Import fences.** `wiser.api` may read repository and pure rule
    modules, and never imports the worker, scheduler or sender (the existing
    AC-23 contract).

## Consequences

**Positive**

- About forty readers keep working unchanged, with no per-read database
  cost on the sender's hot loop.
- Every settings change goes through the inbox and the run lock, so it
  cannot race a run that is scheduling the same check-in.
- One validation rule, already tested, for startup and the dashboard.
- No new process and no CORS surface.

**Negative**

- The holder is correct only in one process. It is guarded, not general.
- A settings save is applied within a worker poll rather than at once, so
  the dashboard has a pending state.
- `PyJWT` is a new dependency, and a Node toolchain enters the image build.
- The API now writes the inbox and `telegram_link`, a narrow widening of the
  webhook-only write surface.
- Recomputing held messages changes the rule that `send_after` is fixed at
  queue time, for this one case.

## Amendment, 2026-11-25: dashboard S1, S3 and C1

Built at the user's request that every Phase 5 item be implemented.

1. **Health strip (S1).** `GET /api/dashboard/health`, linked accounts only,
   reads through `wiser/api/health.py`, the same reader the operator's
   `/health` view now uses, so the two cannot disagree about whether Wiser is
   healthy. It shows the last successful run, inbound health (the webhook
   check, or "polling", which has no external signal), a stalled scheduler,
   and whether the course is paused and why. The front end never calls
   `/health` itself.
2. **Settings preview (S3).** `POST /api/dashboard/settings/preview` validates
   with the shared rule and then runs the worker's own re-pick
   (`SlotPicker.repick`, which `repick_checkin` also calls) on a read-only
   overlay of the proposed values. Nothing is written, the shared `Settings`
   object is never touched (decision 2 allows writes to it only under the run
   lock), and preview picks emit no telemetry. A timezone change follows
   decision 3: a check-in due today keeps its time, a later one is previewed
   in the new timezone, as the fold will pick it. The preview may call the
   calendar, bounded by parameter 31.
3. **Course log (C1).** `GET /api/dashboard/course-log` returns the file's
   append-only part: the planner's update log lines and every marked entry
   (sessions, re-plans, read list changes, what was reported), in file order
   with their sections. The file is read off the event loop and only from
   inside the course files directory.
