# Dashboard

Plan: docs/plans/implementation_plan_dashboard_1.md (v1, approved). ADRs
0022 and 0023, amendments to ADRs 0002, 0014 and 0015, ADR 0006 Part 6
(parameters 54 to 57). Built 2026-11-25 on `feat/surfaces`, unshipped, and
not yet run against Supabase or Composio.

## What It Does

A web page, served on the same origin as the API, where the learner signs in
with an email code, links their Telegram account once with a code the bot
sends, and then sees the whole course: the syllabus with each topic's status,
mastery per topic, the score trend, session history, the read list with
source verdicts, upcoming timers, the nudge log, and past courses. The
settings page changes timezone, quiet hours, the check-in window and the
fixed check-in time, previews the next check-in the new values would give
before saving, connects or disconnects Google Calendar through Composio, and
chooses which calendars count as busy. A settings change is confirmed on
Telegram. The overview carries a health strip, and a course log tab shows the
course file's append-only log.

Behind it, timezone, quiet hours, the window and the fixed slot moved from
the environment to a Postgres settings row that the environment only seeds.

## Status Against the Plan

| Group | Count | Implemented |
| :---- | :---- | :---- |
| Must (M1 to M17) | 17 | 17 |
| Should (S1 to S5) | 5 | 5: S1 (health strip), S2 (trend by study week, the metric's own basis), S3 (next check-in preview), S4 (past courses), S5 (Telegram confirmation). S1 and S3 built later on 2026-11-25 |
| Could (C1, C2) | 2 | 2: C1 (course log view, built later on 2026-11-25), C2 (dark mode follows the system) |
| Acceptance criteria DA-AC-1 to 25 | 25 | 23 automated. DA-AC-19 (Composio release gates) and DA-AC-21 (look, advisory) are manual (tests 41 to 44); DA-AC-23 to 25 also have manual test 48 |

## Implementation Detail

**The settings record** (`wiser/settings_record.py`, ADR 0022 decisions 1 to
6). One row in `settings`, seeded by migration 0006 and, if missing at
startup (a fresh or truncated database), by `LiveSettings.load`, with no
alert. An unreadable row leaves the environment values in force and raises
one `SETTINGS_UNREADABLE` alert. Once the row exists it is the only source;
`WISER_QUIET_HOURS_ENABLED` stays an environment-only debug override.

**The live holder.** `LiveSettings` writes the row's values into the one
`Settings` object every service already holds, in place, so `settings.tz`,
`settings.quiet_hours`, the window and the slot need no change of signature
anywhere. `Settings.tz` asks the holder, which answers the pending timezone
once its local date arrives. This is correct only because ADR 0002 keeps
everything in one process; `wiser.run` is that process.

**Changing settings.** `POST /api/dashboard/settings` validates the change
with the one shared rule (`wiser/schedule_rules.py`, also used at startup),
inserts an internal `settings` event, and returns 202. The `SettingsOwner`
applies it in the worker under the run lock, in one commit:

- `SAVE_SETTINGS`: the row (version bumped) and a `settings_changes` entry;
- `RECOMPUTE_HELD` when quiet hours changed: held, unsent outbox rows get a
  new `send_after` under the new window;
- `REPICK_TIMER` when the window or slot changed: the next pending check-in is
  cancelled only if still pending and a new one set only then, so a change
  racing a fired check-in leaves exactly one;
- a timezone change is stored as pending until the next local date, with a
  `settings` timer at that midnight that folds it into the row and re-picks
  the next check-in in the new timezone;
- a Telegram confirmation (S5), held by quiet hours like anything Wiser
  starts.

The holder is updated through `RunOutcome.after_commit`, only after the run
commits.

**Sign-in.** `SupabaseVerifier` (`wiser/api/auth.py`) checks each bearer token
against the project's JWKS with PyJWT: ES256 or RS256 only, signature, `exp`,
`aud` = `authenticated`, `iss`, and the configured email (case-insensitive).
The key set is cached for parameter 57 and refetched once for an unknown
`kid`. Without `WISER_SUPABASE_URL` and `WISER_DASHBOARD_EMAIL`, every
dashboard route answers 503.

**The Telegram link.** `POST /link/request` inserts a `settings` event; the
worker draws a six-digit code, stores only a salted hash in `telegram_link`,
and sends the code to the allowlisted chat as a reply to the learner's own
request, so it is exempt from quiet hours (ADR 0014 amendment). `POST
/link/verify` checks it in its own transaction: single use, expiry
(parameter 54), and a lockout (parameters 55, 56) whose attempt count commits
before the refusal is raised. Until linked, course, settings and calendar
routes answer 409.

**Views.** Read-only routes on repository readers, never taking the run lock.
The overview shows sessions completed of planned (PRD section 4), counted as
the weekly summary counts them: completed sessions out of the course's
estimated days.
Topic status is derived from sessions. Mastery's weak flag comes from
`replan.rules.current_weak_topics`, the same function the weekly summary
uses. Each view takes `?course_id` for a past course.

**Health strip (S1).** `GET /health` on the dashboard API reads through
`wiser/api/health.py`, the reader the operator's `/health` view also uses
since 2026-11-25, so the two cannot disagree: last successful run, inbound
health (webhook check, or polling, which has no external signal), a stalled
scheduler (from the watchdog passed to the router), whether the course or
planner session is paused and why, and the search counter.

**Settings preview (S3).** `POST /settings/preview` validates with the shared
rule, then calls `SlotPicker.with_values(...).repick(...)`: the same re-pick
`repick_checkin` runs, over `ScheduleView`, a read-only overlay of the
proposed values on the live settings. Nothing is written, the shared
`Settings` object is untouched, and the overlay picker emits no telemetry. A
quiet-hours-only change previews as unchanged. A timezone change keeps a
check-in due today and previews a later one in the new timezone, as the fold
will (ADR 0022 amendment). The front end previews 600 ms after the last edit.

**Course log (C1).** `GET /course-log` reads the course file with
`CourseFiles.read_contained` (refuses any path outside the course files
directory) in a worker thread, and `session.entries.log_entries` returns the
planner's update log lines and every marked entry (session, replan, readlist,
reported) in file order with their section.

**The calendar** (ADR 0023). See also docs/features/slot-picker_doc.md.
`POST /calendar/connect` asks Composio for a link and records the pending
account through the inbox; `GET /calendar/status` polls the account and, on
`ACTIVE` or a terminal status, inserts the matching event; the worker applies
a connect idempotently (also within one batch) and re-picks the next
check-in through a follow-up event. `POST /calendar/disconnect` clears the
row whatever Composio does, revokes then deletes, and alerts once on a
failure. `GET` and `POST /calendar/calendars` list the connection's calendars
live and choose which count as busy (slot-picker C2).

**The front end** (`dashboard/`). A Next.js static export in plain
JavaScript: Supabase OTP sign-in with sign-up off, the link flow, a tab per
view, the settings form, and the calendar card, which polls after the
Composio redirect. It calls only `/api/dashboard/*` on its own origin.

**Local development (M17).** `WISER_DASHBOARD_FAKES=true`, refused in
production and logged CRITICAL, makes the API accept the fixed token
`wiser-dev-token` (`api/auth.py`, `DevTokenVerifier`) for the dashboard email,
and, with no Composio key, makes the calendar a `FakeCalendarAdapter` that
connects at once. The front end signs in with that token when built or run
with `NEXT_PUBLIC_WISER_DEV_TOKEN`. See dashboard/README.md.

**Hosting.** `infra/caddy/Dockerfile` builds the export in a Node stage with
the public Supabase URL and anon key and copies it into Caddy, which serves
the files and proxies `/api/*`, `/health` and the webhook path to the app.
Same origin, no CORS.

## Key Files and Entry Points

| Path | What is there |
| :---- | :---- |
| `backend/src/wiser/settings_record.py` | `LiveSettings`, `SettingsOwner`, the link code hash |
| `backend/src/wiser/schedule_rules.py` | `validate_schedule`, `Schedule`, `merged`, `SettingsInvalid` |
| `backend/src/wiser/schedule_names.py` | The `settings` owner and timer kind names |
| `backend/src/wiser/api/dashboard.py` | Every `/api/dashboard` route and `build_dashboard_router` |
| `backend/src/wiser/api/auth.py` | `SupabaseVerifier` |
| `backend/src/wiser/api/health.py` | `read_health`, `strip`, `degraded`: the one health reader (S1) |
| `backend/src/wiser/calendar/actions.py` | `CalendarActions` (worker) and `CalendarRoutes` (API) |
| `backend/src/wiser/calendar/composio.py` | The Composio adapter |
| `backend/src/wiser/session/service.py` | `repick_checkin` |
| `dashboard/app/page.jsx` | The whole front end |
| `infra/Caddyfile`, `infra/caddy/Dockerfile` | Routing and the image |

## Interfaces and Contracts

| Method | Path | Notes |
| :---- | :---- | :---- |
| GET | `/api/dashboard/me` | Email and whether linked. Token only |
| POST | `/api/dashboard/link/request` | 202; 429 while locked |
| POST | `/api/dashboard/link/verify` | `{code}`; 400 wrong, 410 expired, 423 locked |
| GET, POST | `/api/dashboard/settings` | POST `{values}`: 202 with the current version, or 422 `{refusal, message}` |
| GET | `/api/dashboard/course`, `/mastery`, `/trend`, `/history`, `/read-list`, `/timers`, `/nudges` | Optional `?course_id` |
| GET | `/api/dashboard/courses` | Every course |
| GET | `/api/dashboard/health` | The health strip (S1) |
| POST | `/api/dashboard/settings/preview` | `{values}`: the next check-in they would give, or 422 as for saving (S3) |
| GET | `/api/dashboard/course-log` | The course file's log entries; optional `?course_id` (C1) |
| POST | `/api/dashboard/calendar/connect` | `{redirect_url}` |
| GET | `/api/dashboard/calendar/status` | Polls a pending connection, returns the state and how many calendars count as busy |
| GET, POST | `/api/dashboard/calendar/calendars` | The connection's calendars; POST `{calendar_ids}` chooses, 202 or 422 (slot-picker C2) |
| POST | `/api/dashboard/calendar/disconnect` | 202 |

Every route: 401 without a valid token, 403 for another account, 503 without
Supabase settings; all but `/me` and `/link/*` answer 409 before linking.

Also: `EventKind.SETTINGS`; `DomainOp` `SAVE_SETTINGS`, `RECOMPUTE_HELD`,
`REPICK_TIMER`, `SAVE_LINK_CODE`, `CALENDAR_*`; `RunOutcome.after_commit`;
`Handler(..., settings_owner=)`; tables `settings`, `settings_changes`,
`telegram_link`; ten telemetry events (`calendars_chosen` since the C2 build); settings `WISER_SUPABASE_URL`,
`WISER_DASHBOARD_EMAIL`, `WISER_JWKS_CACHE_SECONDS`,
`WISER_LINK_CODE_MINUTES`, `_MAX_ATTEMPTS`, `_LOCKOUT_MINUTES`, the Composio
settings, and the build-only `WISER_SUPABASE_ANON_KEY`.

## Deviations From the Plan

- **The timezone fold** runs on a `settings` timer at the boundary rather
  than "on the worker's first run after it" (ADR 0022 decision 3). Same
  outcome, and it is what re-picks the next check-in in the new timezone.
- **DA-AC-12's guard** checks what the holder design needs: only the settings
  record assigns the live fields, and nothing reads them from the process
  environment. Reading `settings.tz` everywhere is the design, not a breach.
  Its "startup records the single-process guard" half is
  `settings_record.record_single_process`: `wiser.run` logs an INFO line that
  the holder is shared, `wiser.api` alone logs a WARNING that it is not.
- **The link code is in the outbox row's body**, because sending it requires
  it. `telegram_link` holds only the hash, which is what DA-AC-3 checks.

## Known Limits

- Running the API alone (`python -m wiser.api`) gives that process its own
  holder, which does not see changes the worker applies, and says so at
  startup. Production runs `wiser.run`, one process.
- A preview calls the calendar like a pick does, so a slow calendar delays it
  by up to parameter 31.
- Composio's token lifetime and response shape are verified only by manual
  test 44 (ADR 0023 decision 7).

## Pointers

Read `SettingsOwner._change` with `repository._write_repick_timer` for the
race guarantee, and `api/dashboard.py:link_verify` for the lockout. Tests:
`test_settings_cases.py`, `test_dashboard_api_cases.py`,
`test_calendar_connection_cases.py`, `test_dashboard_auth_unit_cases.py`,
`test_settings_unit_cases.py`, and for S1, S3 and C1
`test_surfaces_extras_cases.py` and `test_surfaces_extras_unit_cases.py`.
