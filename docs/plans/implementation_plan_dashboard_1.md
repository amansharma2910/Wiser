---
type: implementation_plan
feature: dashboard
version: 1
status: approved
unplanned: false
linear_issue: null
created: 2026-11-25
updated: 2026-11-25
---

# Implementation Plan: Dashboard

**Version 1.** Phase 5 of Wiser, per PRD section 9.3 and roadmap milestone M5.
The second of three Phase 5 plans, after
docs/plans/implementation_plan_voice-answers_1.md and before
docs/plans/implementation_plan_search-fallback_1.md. It delivers the settings
record that Phases 1 to 3 deferred here (ADR 0002 configuration, event-backbone
open question 3, slot-picker non-goals, ADR 0015 context) and moves the
calendar connection from the CLI to the dashboard through Composio.

## 1. Problem Statement

Wiser has no surface outside Telegram. Three gaps follow:

1. **Settings are deployment configuration.** Timezone, quiet hours, the
   check-in window and the fixed slot live in environment variables
   (`config.py`), so changing quiet hours means editing `.env` and restarting.
   PRD decision 3 and section 5.1 say the learner sets them on the dashboard.
2. **The calendar connects from a terminal.** `wiser connect-calendar` runs a
   loopback OAuth flow on the host and stores an encrypted refresh token
   (ADR 0015). That was a stopgap for a dashboard that did not yet exist.
3. **Progress is only visible in fragments.** The weekly summary on Telegram
   is deliberately short. Mastery per topic, the score trend, session history,
   read list status with source grades, upcoming timers and the nudge log
   (PRD section 5.4) are in Postgres with nowhere to read them but `psql`.

## 2. Business Objective and End Goal

**Objective:** support both success measures (course completion and a
positive quiz score trend) by making progress visible in detail, and remove
the operator steps that stand between the learner and their own settings.

**End goal:** the learner signs in with an email code, links their Telegram
account once, sees the whole course at a glance, and changes their settings
and calendar connection without touching the host.

## 3. Users and UX

One learner, in a desktop or phone browser, over HTTPS.

1. **Sign in.** Email address, then a one-time code by email (Supabase email
   OTP, PRD decision 2). Only the configured email can sign in.
2. **Link Telegram, once.** After the first sign-in the dashboard asks the
   learner to link Telegram. The bot sends a short code to the allowlisted
   Telegram account; the learner enters it on the dashboard. Until the link
   is made, no course data is shown.
3. **Overview.** The active course: syllabus and timeline with each topic's
   status, mastery per topic, the score trend, and the next check-in.
4. **Detail views.** Session history, read list with status and source
   verdicts, upcoming timers, and the nudge log with policy IDs.
5. **Settings.** Timezone, quiet hours, check-in window and fixed slot, with
   validation messages in plain language. Saving shows what changes and when
   it takes effect.
6. **Calendar.** Connect or disconnect Google Calendar through Composio, with
   the current state shown ("connected", "not connected, using the fixed
   slot", "needs reconnecting").

## 4. Functional Requirements

### Must

| ID | Requirement |
| :---- | :---- |
| M1 | **Front end.** A Next.js app in `dashboard/`, built as a static export and served as files by the existing Caddy reverse proxy with TLS, so no new long-running process is added and ADR 0002's single-process rule holds. It holds no database credentials and reads and writes only through the FastAPI API (PRD section 9.2: no separate backend; ADR 0002 single writer). |
| M2 | **API.** Dashboard routes live in the FastAPI app beside the webhook receiver, under their own prefix. They never sit on the webhook path and never slow its acknowledgement. |
| M3 | **Sign in.** Supabase email OTP, with the email template carrying the code rather than a link. FastAPI verifies the Supabase access token on every dashboard request against the project's JWKS (`/auth/v1/.well-known/jwks.json`, keys fetched with async `httpx` and cached for at most 10 minutes), accepting only ES256 or RS256 and never HS256, and checks the signature, `exp`, `aud` equal to `authenticated`, `iss` equal to the project's auth URL, and `email` equal to the configured email. Any other identity gets a 403 and a log line. Public sign-up is off in the Supabase project and the learner's user is created there once before first sign-in. |
| M4 | **Telegram link.** A one-time link binds the signed-in identity to the allowlisted Telegram user ID. The code is sent through the bot via the outbox, exempt from quiet hours as a reply to the learner's own action (ADR 0014 amendment), expires after a configured time, is single use, and locks after a configured number of wrong attempts. The link is stored with a timestamp. Only the allowlisted Telegram ID can ever be linked. |
| M5 | **Link gate.** Until the link exists, every course data and settings route returns a "link Telegram first" response. |
| M6 | **Views.** All PRD section 5.4 dashboard views for the active course: syllabus and timeline with topic status, mastery per topic, score trend, session history, read list status with source verdicts, upcoming timers, and nudge log with policy IDs. All read-only. Topic status is derived from sessions, because `topics.status` is never updated. Mastery per topic is the topic's current Leitner box, its graded answers by band, and a weak flag computed by the same rule the weekly summary uses (`replan/rules.py`, `weak_topics`), so the two surfaces cannot disagree. |
| M7 | **Settings record.** A single settings row in Postgres holds timezone, quiet hours start and end, check-in window start and end, and the fixed check-in slot. The current environment values seed it on first migration and remain only as defaults. This supersedes the ADR 0002 configuration rule as that ADR anticipated. |
| M8 | **One accessor.** Every reader of timezone, quiet hours, window or fixed slot reads through one live settings holder backed by the settings record, loaded at startup and replaced by the worker in the same process right after it commits a change, so no reader changes signature and none acts on stale settings. Blast radius: `settings.tz` and `settings.quiet_hours()` are read today in about a dozen modules, including the sender, worker, scheduler-facing nudge code, slot picker, planner, gateway and session engine. None may keep reading the environment directly; a static source test enforces it, since import-linter cannot see attribute reads. |
| M9 | **Settings validation.** Timezone must be a valid IANA name. The existing startup rule applies unchanged (ADR 0015 decision 7): the fixed slot lies inside the check-in window, and the window does not overlap quiet hours. One validator serves startup and the dashboard. Invalid input is refused with a plain message and nothing is saved. |
| M10 | **When a change takes effect.** The API validates the change (M9) and records it as a settings event in the event inbox, as PRD section 5.1 requires of every input, and returns at once. The worker applies it under its single-run lock, in one commit with the audit entry and a re-pick of the next pending check-in, so it cannot race a run scheduling the same timer and no calendar call sits on the request path. Quiet hours apply to every send from that commit, because the sender checks at send time, and messages already held for quiet hours have their release time recomputed under the new window in the same commit. A timezone change applies from the learner's next local day: today finishes under the old timezone and no past day is reclassified. Other scheduled timers keep their instants. The dashboard shows the change as pending until applied. |
| M11 | **Settings audit.** Each settings change is recorded with old values, new values and a timestamp (PRD section 7.2 style). |
| M12 | **Calendar through Composio, full replacement.** Connecting calls Composio's connected account link endpoint with Composio's managed Google Calendar app and its default scopes (`calendar` and `calendar.events`, accepted by the user on 2026-11-25 over a freebusy-only grant), redirects the learner to the returned URL, and polls the connection status until `ACTIVE`; any terminal status (failed, expired, inactive, revoked) is shown as not connected. Wiser stores only the connected account identifier and its Composio user identifier, never a Google token. Free and busy times are read only through the `GOOGLECALENDAR_FREE_BUSY_QUERY` tool over Composio's REST execute endpoint. Disconnecting revokes the connection at Composio and then deletes it, and clears the identifiers. |
| M13 | **Calendar adapter.** The Composio implementation sits behind the existing `CalendarAdapter` protocol, with the signature changed from a refresh token to a connection reference. No Composio type crosses the boundary. The slot picker still reads busy blocks and nothing else, and the fixed slot fallback (PRD decision 4, ADR 0015) is unchanged for every failure. |
| M14 | **Retire the old path.** The CLI loopback flow, the Fernet token cipher and the `calendar_connections.token_ciphertext` storage are removed once the Composio path is in. A learner connected the old way is shown "needs reconnecting" and is asked once on Telegram to reconnect from the dashboard. |
| M15 | **Event details never stored.** Wiser requests and holds only busy intervals, as PRD section 7.1 requires today, even though the granted scope is wider. Composio logs tool call payloads, including those intervals, for up to a year on its free plan; accepted by the user on 2026-11-25 and recorded in PRD section 7.1. |
| M16 | **Telemetry.** Sign-in, link completed, view opened, settings changed (which fields, not values), calendar connected and disconnected. Never course or message content. Taxonomy owned by metrics-mode. |
| M17 | **Fakes and local run.** The API runs against a fake auth verifier and a fake Composio adapter for tests and local development, with no network calls. The dashboard runs locally under Docker Compose over plain HTTP. |

### Should

| ID | Requirement |
| :---- | :---- |
| S1 | A health strip on the overview: last successful run, webhook or polling health, and whether the course is paused and why, reusing the existing health view data. |
| S2 | Score trend uses the same rolling quiz average that success criterion 5 is measured against, so the chart and the metric cannot disagree. |
| S3 | Settings show the next check-in time that the new values would produce before saving. |
| S4 | Past courses are listed and viewable read-only. |
| S5 | A short Telegram confirmation of each settings change. It is not a reply to the learner's message, so quiet hours hold it like any other message. |

### Could

| ID | Requirement |
| :---- | :---- |
| C1 | A read-only view of the course file's append-only log. |
| C2 | Dark mode. |

### Won't (this phase)

Course actions from the web (pause, resume, end, approve). Nudge policy
selection. Editing the syllabus or read list. Spend and cost views (Phase 6,
`cost-tracking`). Multiple users or more than one linked Telegram account.
Native mobile app.

## 5. Non-Functional Requirements

- **Security:** HTTPS only through Caddy. Postgres stays unreachable from the
  internet. The dashboard and API share one origin, so no CORS is enabled.
  Every API route
  authenticated (M3) and link-gated (M5). Secrets for Supabase and Composio
  in the environment only.
- **Hosting:** the dashboard needs the VPS, a domain and TLS (event-backbone
  M17). Polling-mode laptop runs keep working without it.
- **Performance:** each view loads in under 2 seconds on a single course's
  data. Views read existing tables through repository readers; no SQL
  views exist and no copy of the data is kept for the dashboard.
- **Isolation:** a dashboard request never takes the worker's single-run
  lock and never delays a timer or the webhook acknowledgement.
- **Data handling:** Composio becomes a new processor of calendar free and
  busy data, holding a grant wider than free and busy (M12) and logging
  payloads for up to a year (M15). PRD sections 6.1, 7.1, 9.1 and 10 are
  updated when architecture-mode records the Composio ADR.
- **Accessibility:** readable at phone width; charts have text equivalents.

## 6. Inputs and Outputs

**Inputs:** the Supabase session token, the link code, settings form values,
Composio connection callbacks, and existing course, session, quiz, read list,
timer, nudge and run data in Postgres.

**Outputs:** dashboard pages, the settings row and its audit entries, a
re-picked next check-in, the Telegram link record, a Composio connection
identifier, Telegram confirmations through the outbox, and telemetry events.

## 7. Success Criteria

1. The configured email signs in with a code; any other email is refused.
2. Telegram links once with a bot-delivered code; a wrong or expired code
   does not link, and no course data is visible before linking.
3. Every PRD section 5.4 view shows the active course's real data.
4. Changing quiet hours on the dashboard changes what the sender holds from
   the next send, with no restart (PRD section 8.1).
5. Changing the fixed slot or window re-picks the next check-in, and an
   invalid combination is refused.
6. Connecting the calendar through Composio makes the next check-in avoid a
   busy block; disconnecting returns to the fixed slot.
7. No module reads timezone or quiet hours from the environment after the
   settings record exists.
8. No Google token is stored anywhere in Wiser.

## 8. Failure Handling and Fallbacks

| Failure | Behaviour |
| :---- | :---- |
| Supabase unreachable | Sign-in fails with a plain message. Telegram and the agent are unaffected. |
| Session token invalid or expired | 401, back to sign-in. |
| Link code wrong, expired or locked out | Not linked. Learner can request a new code after the lockout period. |
| Settings row missing or unreadable | Readers fall back to the environment defaults and an alert is raised, so quiet hours are never unenforced. |
| Composio unreachable, connection revoked or expired | The slot picker uses the fixed slot, as for any calendar failure. The dashboard shows "needs reconnecting" and the learner is told once on Telegram. This also covers the unconfirmed risk that the managed app's grant lapses after 7 days, which a manual check of a connection 8 days old verifies before release. |
| Dashboard down | No effect on the agent. Telegram remains the primary surface. |
| Save fails mid-transaction | Settings and audit entry commit together or not at all, and the next check-in is never left reflecting half a change. |

## 9. Non-Goals

Carried forward from PRD section 1: multiple users, more than one course at a
time, payments, long-running subjects, a native mobile app, and any component
from TheAgentic library. Also out of scope: web course actions, nudge policy
selection, syllabus editing, spend views, and any calendar data beyond free
and busy intervals.

## 10. Open Questions

None open. Resolved on 2026-11-25:

1. **Views.** All PRD section 5.4 views (user, M6).
2. **Editable settings.** Timezone, quiet hours, check-in window and fixed
   slot, plus calendar connect and disconnect (user, M7, M12).
3. **Calendar vendor.** Composio as a full replacement of the ADR 0015 token
   path (user, M12 to M14).
4. **Composio scope.** The managed app's default scopes, `calendar` and
   `calendar.events`, accepted over a freebusy-only grant; Wiser calls only
   the free and busy tool (user, M12, M15). This supersedes ADR 0015
   decision 2 and is recorded in a new ADR by architecture-mode.
5. **Composio retention.** Payload logs for up to a year on the free plan,
   accepted (user, M15).
6. **7-day expiry.** Not confirmed either way by Composio's documentation.
   Handled by the reconnect path and verified by a manual check before
   release (section 8).
7. **Timezone change mid-course.** Applies from the next local day (user,
   M10).
8. **Settings write path.** A settings event through the inbox, applied by
   the worker under its run lock (M10).
9. **Settings propagation.** A live holder in the single process, replaced
   after each applied change (M8, user's pick in architecture-mode over
   per-use reads, which would have changed about forty synchronous readers).
10. **Deployment shape.** Static export served by Caddy (M1).
11. **Mastery.** Leitner box, answers by band, and the weekly summary's weak
    rule (M6).
12. **Supabase verification.** JWKS with ES256 or RS256 and an email check
    (M3).
13. **Linked files.** PRD sections 6.1, 7.1, 9.1 and 10; slot-picker v1 (a
    version bump for its CLI loopback and encrypted token requirements); its
    roadmap line; its feature doc and tracking plan; and
    `dashboard/README.md` (which lists nudge cadence as a setting) need
    updating for the Composio ADR (ADR 0023). The feature doc describes
    built code and is updated by documentation-mode when the change is
    built. The timing of the rest is recorded on the roadmap.
14. **Should items.** Past courses (S4) and the Telegram confirmation of a
    settings change (S5) are Should, and nudge cadence is not a setting this
    phase (confirmed by the user at plan approval, 2026-11-25).

## 11. Chosen Approach

Decided in architecture-mode on 2026-11-25. ADR 0022 (settings, API,
hosting) and ADR 0023 (Composio), with ADR 0006 Part 6 and amendments to
ADRs 0002, 0014 and 0015.

- **Settings.** A singleton `settings` row seeded from the environment, an
  audit table, and a `LiveSettings` holder read by the existing synchronous
  accessors. A timezone change is stored as pending until the next local
  day.
- **Write path.** The API validates and inserts an internal `settings`
  event; a new `settings` owner applies it under the run lock: row, audit,
  held-message release times, and a re-pick of the next check-in.
- **Auth.** `PyJWT` verification against Supabase's JWKS (ES256 or RS256),
  with `aud`, `iss`, `exp` and the configured email checked.
- **Link.** A `telegram_link` row with a hashed code, expiry, attempt count
  and lockout; the code is exempt from quiet hours (ADR 0014 amendment).
- **Views.** Read-only routes on existing repository readers, topic status
  derived from sessions, and the weak-topic rule shared with the weekly
  summary.
- **Hosting.** A static export built in a Node stage of a Caddy image; Caddy
  serves it and proxies `/api/*`, `/health` and the webhook. Same origin, so
  no CORS.
- **Calendar.** A Composio adapter behind `CalendarAdapter`, connection
  state written through the inbox, the Google OAuth code, token cipher and
  CLI commands removed, and an existing connection converted to "needs
  reconnecting".
- **Migration 0006** carries the settings, audit and link tables and the
  calendar column changes.

## 12. QA

Defined in qa-mode on 2026-11-25. Test strategy: every dashboard API route is
tested in the existing pytest suite through `httpx.ASGITransport` against
`create_app`, with a fake Supabase verifier, a fake Composio adapter, the
fake channel adapter, Postgres and the injectable clock. The browser front
end is covered by the manual tests only, chosen by the user on 2026-11-25
over a new JavaScript test toolchain. Shared Phase 5 criteria (P5-AC) live
in docs/plans/implementation_plan_voice-answers_1.md and apply here.

**Release rule** (user, 2026-11-25): the Phase 2 to 4 rule plus dashboard
security as blocking. Two edge cases are promoted to blocking: a settings
change racing a due check-in, and a timezone change across local midnight or
a daylight saving change. Look and copy are advisory. All three Composio
release gates from ADR 0023 decision 7 are blocking, with the 8-day clock
started on the first day of manual testing so it runs in parallel.

**Test aids.** `wiser next-slots --record-fixture <path>` writes the raw
Composio free and busy response, with account identifiers redacted, so the
DA-AC-19 contract test replays a real payload. A signed test token helper for the fake verifier, so API
tests can present valid, expired, wrong-audience, wrong-issuer, HS256 and
wrong-email tokens. The existing clock offset for the timezone tests.

### 12.1 Acceptance Criteria

| ID | Criterion | Pass condition |
| :---- | :---- | :---- |
| DA-AC-1 | Only the learner gets in | A valid ES256 or RS256 token for the configured email gets 200. A token for another email gets 403 and a log line naming no token. An HS256 token, a wrong `aud`, a wrong `iss`, an expired token and no token each get 401 |
| DA-AC-2 | Keys are fetched, cached and rotated safely | The JWKS is fetched with `httpx`, cached for at most parameter 57, and a token with an unknown `kid` triggers one refetch before rejection |
| DA-AC-3 | The link code is short-lived and guarded | Requesting a code queues one message to the allowlisted chat, sent even inside quiet hours within the ADR 0014 window. The stored value is a hash. The code expires after parameter 54, works once, and after parameter 55 wrong attempts the link locks for parameter 56. No Telegram ID other than the allowlisted one can be linked |
| DA-AC-4 | Nothing is shown before linking | Before the link exists, every course, settings and calendar route answers 409 with the link-first body |
| DA-AC-5 | Every view shows the real course | For a seeded course, each route returns the syllabus and timeline with topic status derived from sessions, mastery per topic (box, answers by band, weak flag), score trend, session history, the read list including not-recommended items with verdicts, upcoming timers, and the nudge log with policy IDs. The weak flag equals the weekly summary's `weak_topics` for the same data |
| DA-AC-6 | A settings save goes through the inbox | A valid change returns 202 and inserts exactly one internal `settings` event and nothing else. The worker applies it in one commit: the row, an audit entry with old and new values, and a `version` bump. The dashboard reports pending until the version moves |
| DA-AC-7 | The change is live without a restart | After the commit, the sender holds a new message under the new quiet hours and the worker's ADR 0014 check uses them, with no restart. The live holder matches the row |
| DA-AC-8 | Held messages follow the new window | Outbox rows held for quiet hours and unsent at the commit have `send_after` recomputed under the new window in the same commit |
| DA-AC-9 | A settings change and a due check-in yield one check-in | A change applied while the next check-in timer is due or firing leaves exactly one check-in, at a time valid under the new settings. Promoted edge case, blocking |
| DA-AC-10 | A timezone change starts on the next local day | A change saved at 23:50 local ends today under the old timezone and applies from the next local date. No session is marked missed or not missed differently, no study day is lost or doubled, including when the change or the next day crosses a daylight saving transition. Promoted edge case, blocking |
| DA-AC-11 | Invalid settings are refused | An unknown timezone, a fixed slot outside the window, and a window overlapping quiet hours each return 422 with a plain message and insert no event. The same validator refuses the same values at startup |
| DA-AC-12 | Nothing reads settings from the environment | A static source test fails if any module outside the settings code reads the environment-backed timezone, quiet hours, window or slot fields. Startup records the single-process guard |
| DA-AC-13 | An unreadable settings row never disables quiet hours | With the row unreadable at startup (a database error), readers use the environment values and one alert is raised |
| DA-AC-14 | Connecting is idempotent | Connect returns the redirect URL and records the pending account id through the inbox. An `ACTIVE` status applies `calendar_connected` once, even when the status route is polled twice, and re-picks the next check-in. A terminal status clears the pending id |
| DA-AC-15 | Disconnecting always stops use | Disconnect clears the identifiers, then revokes and deletes at Composio. With the remote calls failing, the row is still cleared, picks use the fixed slot, and one alert is raised |
| DA-AC-16 | A v1 connection is retired once | After migration 0006, a learner connected under ADR 0015 sees "needs reconnecting" and receives exactly one Telegram message pointing to the dashboard |
| DA-AC-17 | The dashboard never waits on the worker | A view request made while a worker run holds the lock returns while the lock is still held |
| DA-AC-18 | Same origin, no CORS | Caddy serves the static export and proxies `/api/*`, `/health` and the webhook path to the app. No response carries CORS headers |
| DA-AC-19 | The Composio gates hold | A recorded free and busy payload, with `data` as a string and as an object, replays through the adapter in a contract test; a connection still returns calendar picks at least 8 days after connecting; a disconnect removes Wiser from Google's connected apps page. Manual, test 44 |
| DA-AC-20 | Past courses and change confirmations | Past courses are listed read-only (S4), and a settings change sends one Telegram confirmation that quiet hours hold (S5). Advisory |
| DA-AC-22 | The row wins, the environment seeds | With no row at startup (fresh or truncated database), one is inserted from the environment and no alert is raised. Once it exists, a different environment value has no effect on the effective settings. `WISER_QUIET_HOURS_ENABLED=false` still suppresses quiet hours on top of the row |
| DA-AC-21 | The dashboard reads well | Readable at phone width, charts with text equivalents, plain-language validation messages. Advisory |
| DA-AC-23 | The health strip agrees with the health view | **Added 2026-11-25 (S1).** `/api/dashboard/health` answers only a linked account and shows the last successful run, inbound health, a stalled scheduler, and whether the course is paused and why. Its status equals `/health`'s for the same data, because both read through one reader. Advisory |
| DA-AC-24 | The preview is what saving gives | **Added 2026-11-25 (S3).** For a window or slot change, the preview's next check-in equals the check-in the worker sets after the same change is saved. A preview writes no event and no row and leaves the live settings unchanged. A refused value gets the same 422 as saving. With a timezone change, a check-in due today is shown unchanged with the date the new timezone applies from. Advisory |
| DA-AC-25 | The course log is read-only and contained | **Added 2026-11-25 (C1).** The log view returns the update log lines and every marked entry in file order with their sections. A stored path outside the course files directory is never read. Advisory |

Slot picking under a Composio failure, the reconnect message and the absence
of any stored token are proven by the slot-picker v2 criteria SP-AC-4,
SP-AC-5, SP-AC-10 to SP-AC-14, which this plan relies on.

### 12.2 Evaluation Criteria

- **Blocking:** DA-AC-1 to DA-AC-19 and DA-AC-22, the slot-picker v2 criteria named
  above, and P5-AC-1 to P5-AC-5. **Advisory:** DA-AC-20 (Shoulds) and
  DA-AC-21 (look and copy).
- DA-AC-1 to DA-AC-4 are the security criteria added to the release rule. A
  failure in any of them is a design defect, not a test to adjust.
- DA-AC-9 and DA-AC-10 are the two promoted edge cases. They run on the
  fake clock in a timezone with daylight saving, such as Europe/London.
- DA-AC-19's 8-day check starts on the first day of manual testing. If it
  fails, the release waits for a decision on ADR 0023; it is not waived.
- IDs are appended, never renumbered. Flakiness is failure.

### 12.3 Automated Test Cases

**Unit, fast, no I/O**

1. Token verification over the DA-AC-1 token set (DA-AC-1)
2. JWKS cache expiry and the unknown `kid` refetch (DA-AC-2)
3. The shared settings validator over valid and invalid combinations (DA-AC-11)
4. The live holder's effective timezone around a pending change, at midnight and across both daylight saving transitions (DA-AC-10)
5. Topic status derivation and the shared weak-topic function (DA-AC-5)

**Integration, API through ASGI plus Postgres plus fakes**

6. Auth and the link gate across every route (DA-AC-1, DA-AC-4)
7. The link code: request in quiet hours, hash at rest, expiry on the fake clock, single use, lockout and recovery (DA-AC-3)
8. Each view against a seeded course with reviews, nudges, a skipped source and pending timers (DA-AC-5)
9. A settings save through to the worker commit and the audit row; a sender hold before and after (DA-AC-6, DA-AC-7)
10. Held outbox rows recomputed (DA-AC-8)
11. A change applied while the check-in timer is due, and while it is firing (DA-AC-9)
12. Timezone changes at 23:50 and across a daylight saving change over three local days (DA-AC-10)
13. Invalid settings at the API and at startup (DA-AC-11)
14. An unreadable settings row at startup (DA-AC-13)
15. Connect, double status poll, terminal status, disconnect with remote failure (DA-AC-14, DA-AC-15)
16. Migration of a v1 calendar row and the one reconnect message (DA-AC-16)
17. A view request during a held run lock (DA-AC-17), and startup with no row, with a row and a different environment value, and with the debug override (DA-AC-22)

**Contract**

18. Recorded Composio link, account status, tool execute (string and object `data`), revoke and delete responses (DA-AC-19, slot-picker v2 S3)
19. A recorded Supabase JWKS document

**Static**

20. The settings source guard (DA-AC-12)
21. The Caddyfile routes and the absence of CORS middleware (DA-AC-18)

**Added 2026-11-25** (numbered on, so earlier references hold), in
`test_surfaces_extras_cases.py` and `test_surfaces_extras_unit_cases.py`

22. The health strip against `/health`, a paused course, and no token (DA-AC-23)
23. A preview then the same change saved, a quiet-hours-only change, a refusal, and a timezone change with today's and with a later check-in (DA-AC-24)
24. The course log from a real course file, the log parser's order and sections, and a path outside the directory (DA-AC-25)

### 12.4 Edge Cases to Handle

| Edge case | Required behaviour |
| :---- | :---- |
| Two settings saves within one worker poll | Applied in arrival order; the second audit entry's old values are the first's new values |
| A save that changes nothing | Accepted, audited, no re-pick |
| Quiet hours narrowed so a held message is now outside them | Its release time moves to now and it sends on the next sender poll (DA-AC-8) |
| A timezone change while a session is open | The session is not interrupted; its day boundary follows DA-AC-10 |
| A second timezone change before the first takes effect | The pending value is replaced; only one change takes effect at the boundary |
| The learner signs in on a second device | Both sessions are valid tokens for the same email; no state is per-device |
| Link requested twice | The second code replaces the first; the first no longer works |
| The Composio consent is abandoned | The account never reaches `ACTIVE`; the pending id is cleared on a terminal status or left pending, and the dashboard offers to start again |
| The calendar is connected while a check-in is due | Covered by DA-AC-9's re-pick rule |
| Supabase is down | Sign-in fails with a plain message; the agent and Telegram are unaffected |
