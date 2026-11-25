---
type: adr
id: 0015
status: accepted
supersedes: null
related_feature: slot-picker
created: 2026-11-21
---

# 0015. Google Calendar free and busy slot picking, with a loopback connection and an encrypted token

## Context

PRD section 5.3 has the agent pick each check-in from free calendar time
outside quiet hours. PRD decision 4 makes the calendar an optimisation with a
fixed daily slot as the fallback. docs/plans/implementation_plan_slot-picker_1.md
settled the shape in discovery: a fixed slot, a preferred window, the first
free gap in the window long enough for the day's minutes, and a one-time
`wiser connect-calendar` command that catches the OAuth redirect on
localhost, because the dashboard that will hold the connection is Phase 5.

Research on 2026-11-21 established the vendor facts.

- **An External OAuth app in Testing status issues refresh tokens that expire
  after 7 days**, for any scope beyond name, email and profile. Calendar
  scopes are covered. A two-week course would lose its calendar halfway
  through.
- **Google now offers a Personal user type** that limits sign-in to the
  project creator's own account, with no verification, no user cap, no
  7-day expiry and no warning screen. It can be chosen only when the app is
  created. An existing External or Internal app cannot be converted. A
  Workspace account may need an administrator to allow it.
- **`calendar.freebusy` is a valid scope** that authorises `freebusy.query`.
  It is the narrowest of the four scopes that do, and unlike
  `calendar.readonly` it does not allow reading event content. Its
  sensitivity classification could not be confirmed from public pages.
- **Loopback redirects (`http://127.0.0.1:port`) remain the recommended flow
  for desktop clients.** The out-of-band copy and paste flow is no longer
  supported.

The repository survey found no Google client, no `cryptography` package, no
slot or window settings, and no cross-field validation anywhere in
configuration. Every vendor adapter so far is hand-rolled on `httpx`.

## Options Considered

### Client

- **A. Hand-rolled on `httpx`.** The OAuth code exchange, token refresh and
  one `freebusy.query` call are three small HTTP requests. Consistent with
  every existing adapter.
- **B. Google's client libraries** (`google-auth`, `google-auth-oauthlib`,
  `google-api-python-client`). Less code for the flow, three new dependencies
  for three requests, and Google types to keep behind the boundary.

### Token storage

- **A. Postgres, plaintext.** Postgres is not exposed and the token reveals
  only availability.
- **B. Postgres, encrypted with a key from the environment.** A leaked backup
  reveals nothing. Adds the `cryptography` dependency. Losing the key means
  connecting again.
- **C. A file on the course volume.** Mixes a secret into the narrative store.

## Decision

**Client A and token storage B**, chosen on 2026-11-21. The user picked
encrypted storage over the plaintext recommendation.

1. **The OAuth app is created with the Personal user type** when the account
   allows it. If the account is a Workspace account that blocks it, the
   fallback is an External app moved to In production status without
   verification, which avoids the 7-day expiry at the cost of an unverified
   app warning on the one consent screen. An app left in Testing status is
   not acceptable for a course of more than a week.
2. **Scope: `https://www.googleapis.com/auth/calendar.freebusy` only.** Event
   titles, attendees and descriptions are never requested, so none can be
   stored.
3. **`wiser connect-calendar` runs a loopback flow** with PKCE on
   `127.0.0.1` and an ephemeral port, opens the consent page, exchanges the
   code, and stores the refresh token. `wiser disconnect-calendar` revokes it
   at Google and deletes it.
4. **The refresh token is encrypted at rest in Postgres** with Fernet from
   the `cryptography` package, using a key from `WISER_TOKEN_ENCRYPTION_KEY`.
   The key is added to `.env.example`, the secret scan and the startup
   checks. A stored token that cannot be decrypted with the current key is
   treated as disconnected: the fixed slot is used and the learner is asked
   once to reconnect.
5. **Slot choice is a pure function** of the free and busy result, the
   window, the fixed slot, quiet hours and the day's minutes, unit-tested with
   no network. The calendar call is bounded by ADR 0006 parameter 31, after
   which the fixed slot is used.
6. **Study days are chosen by a rolling quota** (parameter 26): the next study
   day is the next calendar day unless the course already had as many
   check-ins as its active days per week in the trailing seven days.
7. **Startup refuses** a fixed slot inside quiet hours, a window that overlaps
   quiet hours, or a window that does not contain the fixed slot. This is the
   first cross-field validator in configuration, not an existing pattern
   being followed.

## Consequences

**Positive**

- The narrowest scope Google offers for this call, so the connection can
  read availability and nothing else.
- No Google types or libraries in the codebase, and one new dependency rather
  than three.
- A leaked backup does not leak a working token.

**Negative**

- `cryptography` is a new dependency, and the encryption key is one more
  secret whose loss forces a reconnect.
- The Personal user type is new and its availability for this specific
  account is unconfirmed until the app is created.
- The sensitivity classification of `calendar.freebusy` is unconfirmed; the
  consent screen will show it.

**Obligations this creates**

- Create the Google Cloud project and OAuth client before slot-picker
  implementation begins, and record which user type was possible.
- A recorded contract test against a captured `freebusy.query` response.
- The S3 restore drill confirms a restored token decrypts with the
  production key.

## Amendment, 2026-11-21: account type confirmed

The user confirmed that the calendar belongs to a personal Gmail account, not
a Workspace account. Decision 1's first path applies: create the OAuth app
with the Personal user type. If it is not offered when the app is created,
use the stated fallback, an External app moved to In production. The
Workspace administrator caveat does not apply. The obligation to record which
user type was possible still stands.

## Note, 2026-11-25: decisions 1 to 4 superseded by ADR 0023

ADR 0023 moves the calendar connection to Composio. Decisions 1 to 4 (the
OAuth app, the freebusy-only scope, the CLI loopback flow and the encrypted
refresh token) are superseded. Decisions 5 to 7 stand unchanged, and this ADR
remains accepted for them.

## Amendment, 2026-11-25: slot-picker C1, the least busy day

Built at the user's request that every Phase 5 item be implemented. With a
calendar connected and fewer than seven study days a week, the next check-in
(not the first, a snooze or a re-check) may move from the quota's next study
day to a later one that is less busy. A later day is a candidate only if, with
every following check-in as early as the quota allows, the seven days from
the quota's day still hold as many check-ins as starting on time would.
Candidates run at most 7 minus the active days ahead. One free and busy call
covers every candidate; the day with the least busy time inside the window
and a free fit wins, the earliest on a tie. Any calendar failure keeps the
quota's day.

**Correction, the same day.** The candidate rule protects one decision, not
the pace: each move restarts the quota from a later day, so repeated moves
compound. Simulated over 28 days with the calendar always favouring the later day, a 5-day-a-week course gets 9 check-ins instead of 20. Under a rolling quota no move is free, so C1 is a trade of
pace for convenience. The user set ADR 0006 parameter 62 **off by default**;
an operator who turns it on accepts that cost.
