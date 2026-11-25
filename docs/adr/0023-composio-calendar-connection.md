---
type: adr
id: 0023
status: accepted
supersedes: null
related_feature: dashboard
created: 2026-11-25
---

# 0023. The calendar connection through Composio

Supersedes ADR 0015 **in part**: decisions 1 to 4 (the OAuth app, the
freebusy-only scope, the CLI loopback flow and the encrypted refresh token).
ADR 0015 decisions 5 to 7 (slot choice as a pure function, the rolling study
day quota, and the startup validation) stand unchanged, and ADR 0015 stays
accepted with a note pointing here.

## Context

The approved dashboard plan moves the calendar connection to the dashboard
through Composio, as a full replacement of the ADR 0015 token path. The user
accepted Composio's managed Google app with its default `calendar` and
`calendar.events` scopes, and Composio's free-plan payload logs for up to a
year, on 2026-11-25.

Vendor documentation read on 2026-11-25:

- `GOOGLECALENDAR_FREE_BUSY_QUERY` takes `items`, `timeMin`, `timeMax` and
  `timeZone`, and wraps Google's freebusy query, whose response holds busy
  ranges only. Composio documents its own response only as `data`,
  `error` and `successful`, with `data` typed as a string.
- Tools run over `POST /api/v3.1/tools/execute/{slug}` with `x-api-key`,
  `connected_account_id` and `user_id`.
- A connection starts with `POST /api/v3.1/connected_accounts/link`, which
  returns `redirect_url` and `connected_account_id` at once. The callback's
  query parameters are described differently on two pages, and the safe
  pattern is to poll the account until `ACTIVE`. Terminal states are
  FAILED, EXPIRED, INACTIVE and REVOKED. The account GET can include token
  fields.
- Delete and revoke are separate calls, and the documentation does not say
  whether delete revokes at Google.
- Whether the managed app's grant lapses after 7 days is not documented.

The survey found the calendar adapter takes a refresh token per call, the
`calendar_connections` singleton has non-null `token_ciphertext` and `scope`,
the reconnect message tells the learner to run the CLI, and static tests and
the SP-M11 contract name the Google module.

## Options Considered

The vendor and the replacement were decided at plan approval. The only
open choice was how the connection state reaches Postgres.

- **A. The API writes the connection row directly** when the poll reaches
  `ACTIVE`.
- **B. The API inserts an internal event and the worker writes it**, the same
  path as settings (ADR 0022 decision 4).

B is taken because it keeps every course-affecting write under the run lock,
and a connection change re-picks the next check-in.

## Decision

1. **Adapter.** `CalendarAdapter` changes from a refresh token to a
   `CalendarConnection` value (connected account id, Composio user id). A
   `ComposioCalendarAdapter` hand-rolled on `httpx` implements `busy()` by
   executing `GOOGLECALENDAR_FREE_BUSY_QUERY` for the primary calendar, and
   `revoke()` by calling revoke and then delete. It parses `data` whether it
   arrives as a JSON string or an object, reads only `start` and `end` of
   busy ranges, and raises `CalendarError` on anything else. The SP-M11
   import fence moves to `wiser.calendar.composio`.
2. **Never log or store account responses.** The account GET is read for
   `status` only. Its body is not logged, stored or passed on.
3. **Connect.** `POST /api/dashboard/calendar/connect` calls the link
   endpoint with the configured auth config id and a stable Composio user id
   for the one learner, inserts an internal `settings` event carrying the
   returned `connected_account_id` as pending, and returns `redirect_url`.
   The worker stores it in `calendar_connections.pending_account_id`.
   `GET /api/dashboard/calendar/status` reads that pending id and polls the
   account. On `ACTIVE` it inserts a `calendar_connected` event; the worker
   applies it idempotently (a repeat for the same id is a no-op), moves the
   id from pending to connected, and re-picks the next check-in. A terminal
   status clears the pending id and is shown as not connected.
4. **Disconnect.** An internal event; the worker clears the row, then the
   adapter revokes and deletes at Composio. A failed remote call is logged
   and alerted once; the local row is cleared regardless, so Wiser stops
   using it.
5. **Storage.** Migration 0006 drops `token_ciphertext`, adds
   `connected_account_id`, `pending_account_id` and `composio_user_id`, and makes `scope` nullable.
   An existing row is converted to "needs reconnecting": its connected
   account id is null, so the slot picker uses the fixed slot and the
   existing once-only reconnect message fires, reworded to point to the
   dashboard.
6. **Removed.** `calendar/google.py`, `calendar/tokens.py`, the
   `connect-calendar` and `disconnect-calendar` commands, and the
   `google_client_id`, `google_client_secret` and `token_encryption_key`
   settings, with their `.env.example` entries, secret scan notes and static
   tests. `cryptography` stays, because `PyJWT` needs it (ADR 0022).
7. **Fail-safe for the unknowns.** Any calendar failure, including an expired
   or revoked grant, uses the fixed slot and asks once to reconnect, exactly
   as ADR 0015 already specifies. qa-mode gates release on a manual check of
   a connection at least 8 days old, a recorded `data` payload replayed in a
   contract test, and a disconnect confirmed at Google's account permissions
   page.
8. **Data handling.** Wiser holds busy intervals only. Composio holds a
   grant wider than free and busy and logs call payloads for up to a year.
   PRD sections 6.1, 7.1, 9.1 and 10 are updated to say so.

## Consequences

**Positive**

- Wiser stores no Google token and no encryption key for one.
- The connection is made from the dashboard, not a terminal on the host.
- Slot choice, the study-day quota, and every calendar fallback are
  unchanged.

**Negative**

- The granted scope is wider than ADR 0015's freebusy-only grant, and a third
  party holds both the grant and a year of free and busy logs.
- Composio's response shape and token lifetime are verified only by the
  release gates in decision 7, not by documentation.
- A learner already connected the old way must reconnect once.

## Amendment, 2026-11-25: slot-picker C2, the calendars that count as busy

Built at the user's request that every Phase 5 item be implemented. Checked
against Composio's Google Calendar toolkit page on 2026-11-25: the list tool is
`GOOGLECALENDAR_LIST_CALENDARS` (`page_token`, `max_results`,
`min_access_role`), the free and busy tool accepts several calendar ids in
`items`, and the default auth config's `calendar` scope covers both. The
per-calendar fields (`id`, `summary`, `primary`) come from Google's calendar
list resource and are parsed defensively; manual test 44 confirms them.

1. **Listing.** `GET /api/dashboard/calendar/calendars` lists the calendars
   live, with `min_access_role` `freeBusyReader`, at most 5 pages. Names are
   shown on the dashboard and stored nowhere.
2. **Choosing.** `POST /api/dashboard/calendar/calendars` accepts only ids the
   connection lists at that moment, at least one, and inserts a `settings`
   event. The worker stores the ids on the connection row
   (`calendar_connections.busy_calendars`, migration 0007; null means the
   primary calendar) for the account connected now, and re-picks the next
   check-in. A new connection resets the choice to the primary calendar.
3. **Querying.** One free and busy call covers every chosen calendar. A
   calendar Google reports an error for is treated as free with a warning
   that carries counts only; if every chosen calendar errors, the call is a
   calendar error and the fixed slot is used.
4. **Privacy.** A calendar id can be an email address, so ids and names never
   reach telemetry or logs (`calendar_id`, `calendar_ids` and `calendar_name`
   are on the scrub list), and the fixture recorder replaces chosen ids.
