# Slot Picker

Plan: docs/plans/implementation_plan_slot-picker_1.md (v1, approved). ADR
0015 with its amendment, ADR 0006 parameters 24 to 26 and 31. Built
2026-11-21, unshipped; the Google adapter has not yet been called against the
live API.

## What It Does

Chooses when each check-in is sent, and from Phase 4 when nudges 2 and 3
and the weekly message are sent (ADR 0006 parameter 39), through `pick_on`
with a `not_before` floor. With Google Calendar connected, it takes
the first free gap in the preferred window (18:00 to 21:00 local) at least as
long as the course's minutes per day. Without a calendar, or whenever the
calendar cannot answer, it uses the fixed 19:00 slot, so the course never
waits on the calendar (PRD decision 4). Study days come from the course's
active days per week as a rolling seven-day quota. When a check-in fires, the
slot is re-checked and moved later that day if it has become busy.

## Status Against the Plan

| Group | Count | Implemented |
| :---- | :---- | :---- |
| Must (M1 to M12, with S1 promoted) | 13 | 13 |
| Should (S2, S3) | 2 | 2: `wiser next-slots`, recorded contract tests |
| Acceptance criteria SP-AC-1 to 16 | 16 | 15 automated. SP-AC-16 (`next-slots` output) is exercised in manual test 16 |

## Implementation Detail

- **Pure rules.** `free_fit` walks busy blocks across the window and returns
  the first gap of at least the course's minutes; overlapping and touching
  blocks are merged as it goes, and an exact fit is taken. `next_study_day`
  applies the weekly quota. The configuration validator refuses a fixed slot
  or window that conflicts with quiet hours, which is what keeps every pick
  outside them.
- **The service.** `SlotPicker` loads the single calendar connection,
  decrypts the token, and asks the adapter for busy blocks with a 5 second
  bound. A revoked or undecryptable token gives the fixed slot and asks the
  learner once to reconnect, with one alert email; the request is remembered
  on the connection row. Errors and timeouts give the fixed slot with the
  reason in telemetry.
- **Requests.** `first_checkin` (the next local day from approval),
  `next_checkin` (the next study day), `later_today` (a snooze at least 30
  minutes ahead, or None for the next study day) and `recheck` (S1).
  `pick_on(course, day, purpose, not_before=None)` picks a slot on a given
  day; from Phase 4 the nudge and re-plan owners call it with
  `not_before=now`. The floor applies to calendar picks; the fixed slot is
  returned as is, and those callers clamp a past slot to now.
- **Connecting.** `wiser connect-calendar` runs a loopback OAuth flow with
  PKCE on `127.0.0.1` and an ephemeral port, asking for
  `calendar.freebusy` only, and stores the refresh token Fernet-encrypted.
  `wiser disconnect-calendar` revokes and deletes.

## Key Files and Entry Points

| File | What it holds |
| :---- | :---- |
| `backend/src/wiser/session/slots.py` | `SlotPicker`, `free_fit`, `next_study_day`, `Pick` |
| `backend/src/wiser/calendar/base.py` | The `CalendarAdapter` port, `BusyBlock`, `FREEBUSY_SCOPE` |
| `backend/src/wiser/calendar/google.py` | The httpx adapter and the loopback flow |
| `backend/src/wiser/calendar/tokens.py` | `TokenCipher` |
| `backend/src/wiser/cli_learning.py` | `connect-calendar`, `disconnect-calendar`, `next-slots` |

## Interfaces and Contracts

```python
class CalendarAdapter(Protocol):
    async def busy(*, refresh_token, start, end) -> list[BusyBlock]
    async def revoke(*, refresh_token) -> None
```

The token is passed per call rather than held by the adapter. Errors:
`CalendarTimeoutError`, `CalendarAuthError` (reconnect), `CalendarError`.
The import contract SP-M11 keeps `calendar.google` out of the processing
core. Settings: `WISER_CHECKIN_FIXED_SLOT`, `WISER_CHECKIN_WINDOW_START` and
`_END`, `WISER_CALENDAR_TIMEOUT_SECONDS`, `WISER_GOOGLE_CLIENT_ID` and
`_SECRET`, `WISER_TOKEN_ENCRYPTION_KEY`. Telemetry: the five events in
docs/metrics/slot-picker_tracking_plan.md; `slot_picked` carries a `moved`
property for the fire-time re-check.

## Deviations From the Plan

1. **The slot function takes no quiet-hours input.** The configuration
   validator guarantees the window lies outside quiet hours at startup, so a
   pick inside the window cannot fall inside them.

## Pointers for Developers

- Tests: `TestTheSlotFunction` and `TestTheWeeklyQuota` in
  `backend/tests/unit/test_session_unit_cases.py`,
  `TestSlotPickerWithACalendar` in the edge cases, and
  `backend/tests/contract/test_google_calendar_contract.py`.

## Open Obligations

- **Create the Google Cloud project and OAuth client** (personal Gmail, the
  Personal user type where offered, never Testing) and record which user
  type was possible, per ADR 0015.
- Confirm against the live API: the revoke endpoint accepting the token in a
  form body, the free and busy result keyed by `primary`, and the error
  shape for an already-revoked token.
