# Slot Picker

Plan: docs/plans/implementation_plan_slot-picker_2.md (v2, approved; v1
superseded on 2026-11-25). ADR 0015 decisions 5 to 7 and its amendment, ADR
0023 (the Composio connection, superseding ADR 0015 decisions 1 to 4), ADR
0022 (the settings record), ADR 0006 parameters 24 to 26 and 31. Built
2026-11-21, moved to Composio on 2026-11-25 on `feat/surfaces`, unshipped;
the Composio adapter has not yet been called against the live API.

## What It Does

Chooses when each check-in is sent, and from Phase 4 when nudges 2 and 3
and the weekly message are sent (ADR 0006 parameter 39), through `pick_on`
with a `not_before` floor. With Google Calendar connected through Composio,
it takes the first free gap in the preferred window (18:00 to 21:00 local by
default) at least as long as the course's minutes per day. Without a
calendar, or whenever the calendar cannot answer, it uses the fixed slot
(19:00 by default), so the course never waits on the calendar (PRD decision
4). Study days come from the course's active days per week as a rolling
seven-day quota. When a check-in fires, the slot is re-checked and moved
later that day if it has become busy.

The window, the fixed slot, quiet hours and the timezone come from the
settings record since Phase 5 (ADR 0022); the learner changes them on the
dashboard, and a change re-picks the next pending check-in.

## Status Against the Plan

| Group | Count | Implemented |
| :---- | :---- | :---- |
| Must (M1 to M12, with S1 promoted) | 13 | 13, M7, M9 and M11 in their v2 form |
| Should (S2, S3) | 2 | 2: `wiser next-slots` (with `--record-fixture` since v2), recorded Composio contract tests |
| Acceptance criteria SP-AC-1 to 16 | 16 | 15 automated. SP-AC-16 (`next-slots` output) and the live halves of SP-AC-5, SP-AC-11 and SP-AC-13 are in manual test 44 |

## Implementation Detail

- **Pure rules.** `free_fit` walks busy blocks across the window and returns
  the first gap of at least the course's minutes; overlapping and touching
  blocks are merged as it goes, and an exact fit is taken. `next_study_day`
  applies the weekly quota. The shared settings validator
  (`wiser/schedule_rules.py`) refuses a fixed slot or window that conflicts
  with quiet hours, at startup and on every dashboard change, which is what
  keeps every pick outside them.
- **The service.** `SlotPicker` reads the single `calendar_connections` row.
  With a connected account it asks the adapter for busy blocks with a 5 second
  bound. A row with no connected account (a v1 token dropped by migration
  0006) or an auth refusal gives the fixed slot with reason
  `connection_invalid` and asks the learner once to reconnect from the
  dashboard, with one alert email; the request is remembered on the row.
  Errors and timeouts give the fixed slot with the reason in telemetry.
- **Requests.** `first_checkin` (the course's start date), `next_checkin`
  (the next study day), `later_today` (a snooze at least 30 minutes ahead,
  or None for the next study day) and `recheck` (S1). `pick_on(course, day,
  purpose, not_before=None)` picks a slot on a given day; from Phase 4 the
  nudge and re-plan owners call it with `not_before=now`.
- **Connecting.** From the dashboard only (docs/features/dashboard_doc.md):
  Composio's managed Google app, polled until active, written by the worker.
  Wiser stores a connected account id and the Composio user id, never a
  Google token.
- **The adapter** (`wiser/calendar/composio.py`) executes
  `GOOGLECALENDAR_FREE_BUSY_QUERY` over Composio's REST API, reads `data`
  whether it arrives as JSON text or an object, and keeps only busy `start`
  and `end` values. A failed query on an account in a terminal status is an
  auth failure; anything else, including a rejected Composio key, is an
  ordinary error.

## Key Files and Entry Points

| File | What it holds |
| :---- | :---- |
| `backend/src/wiser/session/slots.py` | `SlotPicker`, `free_fit`, `next_study_day`, `Pick` |
| `backend/src/wiser/calendar/base.py` | The `CalendarAdapter` port, `CalendarConnection`, `BusyBlock` |
| `backend/src/wiser/calendar/composio.py` | The Composio adapter and `busy_ranges` |
| `backend/src/wiser/calendar/actions.py` | The connect, status and disconnect flow |
| `backend/src/wiser/cli_learning.py` | `next-slots` |

## Interfaces and Contracts

```python
class CalendarAdapter(Protocol):
    async def busy(*, connection: CalendarConnection, start, end) -> list[BusyBlock]
    async def revoke(*, connection: CalendarConnection) -> None
```

Errors: `CalendarTimeoutError`, `CalendarAuthError` (reconnect),
`CalendarError`. The import contract SP-M11 keeps `calendar.composio` out of
the processing core. Settings: `WISER_COMPOSIO_API_KEY` (optional; empty
means the fixed slot), `_BASE_URL`, `_AUTH_CONFIG_ID`, `_USER_ID`,
`WISER_CALENDAR_TIMEOUT_SECONDS`, and the window and slot, which seed the
settings record. Telemetry: the events in
docs/metrics/slot-picker_tracking_plan.md (amended for v2); `fallback_reason`
`token_invalid` is now `connection_invalid`.

## Deviations From the Plan

1. **The slot function takes no quiet-hours input.** The shared validator
   guarantees the window lies outside quiet hours, so a pick inside the
   window cannot fall inside them.

## Pointers for Developers

- Tests: `TestTheSlotFunction` and `TestTheWeeklyQuota` in
  `backend/tests/unit/test_session_unit_cases.py`,
  `TestSlotPickerWithACalendar` in the edge cases,
  `backend/tests/contract/test_composio_calendar_contract.py`, and
  `backend/tests/integration/test_calendar_connection_cases.py`.

## Open Obligations

- **Create the Composio account and a Google Calendar auth config** on its
  managed app.
- The three ADR 0023 release gates in manual test 44: a connection still
  working 8 days after connecting, a recorded free and busy payload replayed
  in the contract test (`next-slots --record-fixture`), and a disconnect
  confirmed at Google's third-party access page.
