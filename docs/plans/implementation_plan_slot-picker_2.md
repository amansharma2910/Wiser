---
type: implementation_plan
feature: slot-picker
version: 2
status: approved
unplanned: false
linear_issue: null
created: 2026-11-25
updated: 2026-11-25
---

# Implementation Plan: Slot Picker

**Version 2**, superseding docs/plans/implementation_plan_slot-picker_1.md
on 2026-11-25. The only change is the calendar connection: ADR 0023 moves it
from the CLI loopback flow and an encrypted Google refresh token to
Composio, connected from the dashboard
(docs/plans/implementation_plan_dashboard_1.md, M12 to M14), and the
settings it reads now come from the Phase 5 settings record (ADR 0022). Slot
choice, the study-day quota, the fire-time re-check and every fallback are
unchanged. Requirements changed in this version are marked v2.

Phase 3 of Wiser, per PRD section 9.3 and roadmap milestone M3.
The fourth of four Phase 3 plans. It chooses every check-in time that
docs/plans/implementation_plan_session-engine_2.md schedules, reading active
days per week from docs/plans/implementation_plan_course-planner_2.md and
free and busy times from Google Calendar.

## 1. Problem Statement

PRD section 5.3 says the agent reads the user's Google Calendar for each
session, picks a free slot outside quiet hours, and sets a timer. PRD section
5.2 says a check-in is scheduled only in a slot that is free on the calendar
and outside quiet hours. PRD decision 4 adds that the calendar is an
optimisation, never a hard dependency: when it is unconnected or has no free
slot, a fixed daily check-in slot is used instead, so the course cannot
silently stall.

Nothing chooses a check-in time today. There is no fixed slot setting, no
calendar connection, and course-planner v2 stores only a count of active days
per week, not which days they are. And because the dashboard that will hold
the calendar connection is Phase 5, Phase 3 needs its own way to connect.

## 2. Business Objective and End Goal

**Objective:** check-ins arrive when the learner can act on them, which is
the cheapest lever on course completion. A check-in that lands in a meeting
is a check-in that waits.

**End goal for this phase:** given a course and a point in time, the slot
picker returns the next check-in time: on a study day, inside the preferred
window, free on the calendar when one is connected, outside quiet hours, and
on the fixed slot whenever the calendar cannot answer.

## 3. Users and UX

One learner. Three touchpoints:

- **Connecting the calendar, once (v2).** From the dashboard's settings
  page, through Composio's hosted Google consent (ADR 0023). Wiser keeps a
  connection reference, never a token.
- **Check-ins that fit the day.** They arrive in the first free gap in the
  preferred window that is long enough for the day's minutes.
- **One message if the connection breaks.** If the connection stops working, the
  learner is told once to reconnect, and check-ins carry on at the fixed slot.

## 4. Functional Requirements

### Must

| ID | Requirement |
| :---- | :---- |
| M1 | A fixed daily check-in slot, in local time from the configured timezone, both read from the settings record from Phase 5 (v2, ADR 0022). Startup refuses a slot that falls inside quiet hours. |
| M2 | A configured preferred window (for example 18:00 to 21:00). Startup refuses a window that overlaps quiet hours or does not contain the fixed slot. |
| M3 | With a calendar connected, the picker reads free and busy times for the target day and takes the first free gap inside the preferred window at least as long as the course's minutes per day. If none fits, it uses the fixed slot. |
| M4 | Without a calendar, or when the calendar call fails, the picker uses the fixed slot. The course never waits on the calendar (PRD decision 4). |
| M5 | The picker decides which calendar days are study days from the stored count of active days per week. The rule is open question 1. At 7 days a week, every day is a study day. |
| M6 | The picker answers three requests from the session engine, plus a fourth since S1's promotion to Must on 2026-11-21 (the fire-time re-check): the next check-in after a given time (scheduling and resume), the next free slot later today (snooze, falling back to the next study day), and the first check-in on the start date. |
| M7 | **v2.** The calendar is connected and disconnected from the dashboard through Composio (ADR 0023, dashboard M12 to M14). Wiser stores the connected account and Composio user identifiers only. The CLI commands are removed. |
| M8 | Only free and busy times are read. Event titles, attendees and descriptions are never requested or stored (PRD section 7.1). |
| M9 | **v2.** Wiser holds no Google token. The Composio API key is a secret in the environment only, and Composio account responses, which can carry token fields, are never logged or stored. |
| M10 | A connection that is revoked, expired or failing authorisation sends the learner one Telegram message asking them to reconnect from the dashboard, not one per day, and the picker uses the fixed slot until they do. |
| M11 | **v2.** A calendar adapter interface taking a connection reference, with a Composio implementation that calls only `GOOGLECALENDAR_FREE_BUSY_QUERY`. No Composio type crosses the boundary, enforced by an import-linter contract. A fake adapter scripts busy days, free gaps, failures and revoked connections. |
| M12 | Telemetry for slot picked, with its source (calendar, or the fixed slot and why), and for calendar errors. Never event details. The taxonomy is owned by metrics-mode. |

### Should

| ID | Requirement |
| :---- | :---- |
| S1 | Promoted to Must on 2026-11-21, when the user confirmed that picks are made at scheduling time (open question 5). A pick can be a day old when it fires, so the re-check is what keeps it current. As first written: re-check at fire time. When a check-in timer fires, the slot is re-checked against the calendar. If it has become busy, the check-in moves to the next free gap in the window that day, or proceeds as planned if none exists. |
| S2 | `wiser next-slots` prints the next seven picks with their source, for inspection and tuning. |
| S3 | Recorded contract tests against captured Composio free and busy tool responses (v2), so a change in the response shape fails CI without a live call. |

S2 and S3 are committed to the Phase 3 build (decided 2026-11-21). They stay
Should requirements, and SP-AC-16 stays advisory: the Phase 2 rule
classifies criteria by what they protect, not by whether the work is
committed. SP-AC-15, S1's criterion, becomes blocking with the promotion.

### Could

| ID | Requirement |
| :---- | :---- |
| C1 | Prefer the least busy days as study days when fewer than seven are active. |
| C2 | Let the learner choose which calendars count toward busy time. Primary only by default. |

### Won't (this phase)

Writing to the calendar, including blocking the session time. Nudge timing
(Phase 4). Specific weekdays chosen by the learner.

## 5. Non-Functional Requirements

- **Latency:** a calendar call is bounded by a timeout well inside the step
  budget. A slow calendar falls back to the fixed slot rather than holding
  the step.
- **Privacy (v2):** Wiser requests and stores free and busy intervals only,
  and nothing but the chosen time and its source. The Composio grant is
  wider (`calendar` and `calendar.events`) and Composio logs call payloads
  for up to a year, both accepted by the user on 2026-11-25 (ADR 0023).
- **Determinism:** slot choice given a free and busy result is a pure
  function, unit-testable with no network.
- **Timezone (v2):** from the settings record (ADR 0022); a change applies
  from the next local day. Daylight saving changes must not move a check-in into
  quiet hours.
- **Offline test suite:** the full suite runs with no Google credentials.

## 6. Inputs and Outputs

| Direction | Item | Source or destination |
| :---- | :---- | :---- |
| In | Active days per week, minutes per day, start date | Postgres, from course-planner v2 |
| In | Fixed slot, preferred window, quiet hours, timezone | The settings record (v2) |
| In | Free and busy times | Composio's Google Calendar free and busy tool (v2) |
| In | Requests for the next slot | Session engine |
| Out | A check-in time and its source | Session engine |
| Out | One reconnect message when the connection fails | Outbox |
| Out | Telemetry events | PostHog |

## 7. Success Criteria

1. With no calendar connected, every check-in lands on the fixed slot of a
   study day.
2. With a scripted calendar busy from 18:00 to 19:00 and a 30 minute course,
   the check-in lands at 19:00 in an 18:00 to 21:00 window.
3. With the window fully busy, the check-in falls back to the fixed slot.
4. A calendar error, timeout or revoked token falls back to the fixed slot,
   and a revoked token produces exactly one reconnect message across several
   days.
5. No pick ever falls inside quiet hours, including across a daylight saving
   change in a timezone that has one.
6. At 5 active days a week, two days in every seven carry no check-in.
7. Snooze returns a later free slot today, or the next study day's slot when
   none remains.
8. The import contract holds and the suite passes offline.
9. **v2.** One manual connection from the dashboard against a real account,
   then `wiser next-slots`, produces picks that match the real calendar, and
   the connection still works 8 days later (ADR 0023 decision 7).

## 8. Failure Handling and Fallbacks

| Failure | Handling |
| :---- | :---- |
| Calendar not connected | Fixed slot. Not an error. |
| Calendar API error or timeout | Fixed slot for that pick, logged and counted in telemetry. |
| Connection revoked, expired or refused | Fixed slot, one reconnect message pointing to the dashboard, and an alert email through the ADR 0003 path. |
| No free gap in the window | Fixed slot (PRD decision 4). This knowingly relaxes PRD section 5.2's free-slot rule in favour of never stalling. |
| Fixed slot misconfigured into quiet hours | Startup refuses, as the quiet hours override does for its own misconfiguration. |
| Slot becomes busy after it was picked | Re-check at fire time (S1). |

## 9. Non-Goals

Carried forward from PRD section 1. Also out of scope: calendar writes,
multiple calendars by default, and any scheduling of nudges.

## 10. Open Questions

All closed. Questions 2 and 3 below, on the refresh token, are superseded by
ADR 0023 in v2 and kept as the record of v1.

1. **Choosing study days from a count.** Course-planner v2 stores a count and
   deliberately implies no weekdays. Recommendation: a rolling weekly quota.
   The next study day is the next calendar day unless the learner has already
   had that many check-ins in the trailing seven days. It is simple, works
   with a sliding schedule, and needs no weekday names. Owned by
   architecture-mode.
2. **Where the refresh token lives.** Postgres encrypted with a key from the
   environment (covered by the existing backup), or a file on the course
   volume. Owned by architecture-mode.
3. **Refresh token lifetime.** A Google OAuth app left in Testing status
   issues refresh tokens that expire after seven days. A two-week course
   would lose its calendar halfway through. The app likely needs to be moved
   to production status (unverified, single user), and the scope chosen
   accordingly, with the free and busy scope preferred over full read-only
   if it suffices. Must be confirmed in architecture-mode before
   `connect-calendar` is built.
4. **Fixed slot and window defaults.** Recommendation: a 19:00 fixed slot
   inside an 18:00 to 21:00 window, both outside the 22:00 to 08:00 quiet
   hours. Owned by architecture-mode, recorded in ADR 0006.
5. **When the pick is made.** At scheduling time, which can be a day ahead,
   or as late as possible. Recommendation: at scheduling time, with the S1
   re-check at fire time handling calendar changes.

## 11. Chosen Approach

Settled in architecture-mode on 2026-11-21 and recorded in ADR 0015, with the
numbers in the Phase 3 amendment to ADR 0006. **v2:** the OAuth app, scope,
connection and token storage rows are superseded by ADR 0023 (2026-11-25),
shown in the second table. The other rows stand.

| Decision | Choice | ADR |
| :---- | :---- | :---- |
| OAuth app | The Personal user type where the account allows it. The fallback is an External app moved to In production without verification. Never Testing status, whose refresh tokens expire after 7 days. | 0015 |
| Scope | `calendar.freebusy` only, the narrowest scope that authorises `freebusy.query`. | 0015 |
| Connection | `wiser connect-calendar` runs a loopback flow with PKCE on `127.0.0.1`. `wiser disconnect-calendar` revokes and deletes. | 0015 |
| Client | Hand-rolled on `httpx`. No Google libraries. | 0015 |
| Token storage | Encrypted at rest in Postgres with Fernet, key from `WISER_TOKEN_ENCRYPTION_KEY`. Adds the `cryptography` dependency. A token that will not decrypt is treated as disconnected. | 0015 |
| Slot rule | A pure function of free and busy times, the window, the fixed slot, quiet hours and minutes per day. 19:00 fixed slot, 18:00 to 21:00 window, 5 second calendar timeout. | 0006 params 24, 25, 31 |
| Study days | Rolling 7-day quota from the stored count. | 0006 param 26 |
| Startup checks | A new cross-field validator refuses a fixed slot or window that conflicts with quiet hours. The plan's comparison to the quiet hours override was wrong: that override logs CRITICAL and never refused anything, so this is the first such validator. | 0015 |

**v2, from ADR 0023:**

| Decision | Choice | ADR |
| :---- | :---- | :---- |
| Connection | Composio's managed Google app with its default `calendar` and `calendar.events` scopes, connected and disconnected from the dashboard; connection state written through the inbox by the worker. | 0023 |
| Client | A Composio adapter on `httpx` calling only `GOOGLECALENDAR_FREE_BUSY_QUERY`; busy `start` and `end` only. | 0023 |
| Storage | The connected account and Composio user identifiers. No token, no encryption key. An existing encrypted token is dropped and the learner reconnects once. | 0023 |
| Validation | The startup validator also validates dashboard settings changes. | 0022 |

**Open questions.**

1. **Choosing study days from a count. Closed as recommended**, parameter 26.
2. **Where the refresh token lives. Closed**: encrypted in Postgres, chosen
   over the plaintext recommendation.
3. **Refresh token lifetime. Closed**: the Personal user type, or production
   status, never Testing.
4. **Fixed slot and window defaults. Closed as recommended**, parameters 24
   and 25.
5. **When the pick is made. Closed** by the user on 2026-11-21 as
   recommended: at scheduling time, with the fire-time re-check, which S1's
   promotion to Must now guarantees. A fire-time call that fails or times out
   keeps the planned slot, under the same 5 second bound as any pick.

## 12. QA

Defined in qa-mode on 2026-11-21, under the rules set out in the
session-engine plan's section 12. Slot choice is a pure function, so most of
this feature is proven by unit tests over constructed free and busy results.

### 12.1 Acceptance Criteria

| ID | Criterion | Pass condition |
| :---- | :---- | :---- |
| SP-AC-1 | No calendar means the fixed slot | With no calendar connected, every check-in lands at 19:00 local on a study day |
| SP-AC-2 | The first free gap that fits | Busy 18:00 to 19:00 with a 30 minute course gives 19:00. A free gap of 20 minutes at 18:00 is skipped for a 30 minute course. A gap of exactly 30 minutes is taken |
| SP-AC-3 | A full window falls back | With the whole 18:00 to 21:00 window busy, the check-in lands on the fixed slot, per PRD decision 4 |
| SP-AC-4 | A failing calendar falls back | A calendar error, or no response within 5 seconds, gives the fixed slot for that pick and emits telemetry with the reason |
| SP-AC-5 | A dead connection is announced once | **v2.** A revoked or expired connection, or an auth refusal from Composio, gives the fixed slot, exactly one reconnect message over five study days, and exactly one alert email |
| SP-AC-6 | Never inside quiet hours, across daylight saving | No pick falls inside quiet hours, including on both daylight saving transition days in a timezone that has them |
| SP-AC-7 | The weekly quota holds | At 5 active days a week, every trailing seven-day window over 28 days holds exactly 5 check-ins when nothing is held or paused. At 7, every day has one. **Scoped 2026-11-25:** this holds with no calendar or with parameter 62 off. With C1 moving a check-in later, no trailing window ever holds more than 5, and the seven days from the quota's day keep their count (SP-AC-17) |
| SP-AC-8 | Snooze finds a later slot or the next day | A snooze returns the next free fit later today, or the next study day's pick when none remains |
| SP-AC-9 | Bad configuration refuses startup | A fixed slot inside quiet hours, a window overlapping quiet hours, and a window that does not contain the fixed slot each refuse startup with an error naming the setting |
| SP-AC-10 | No token is held, and account responses are never kept | **v2.** No column holds a Google token. A Composio account response containing token fields appears in no log line, no telemetry property and no `pg_dump` output |
| SP-AC-11 | Only the free and busy tool is called | **v2.** The adapter executes `GOOGLECALENDAR_FREE_BUSY_QUERY` and no other Composio tool, except `GOOGLECALENDAR_LIST_CALENDARS` for C2's choice since 2026-11-25. The scope narrowing this criterion guarded in v1 is replaced by ADR 0023's accepted wider grant |
| SP-AC-12 | Only availability is read | **v2.** Only busy `start` and `end` values are read from the tool's response. No event fields are requested or stored |
| SP-AC-13 | Disconnect leaves nothing | **v2.** Disconnecting from the dashboard clears the identifiers, then revokes and deletes the connection at Composio. Picks return to the fixed slot. A failed remote call still clears the local row and alerts once |
| SP-AC-14 | The vendor stays behind its port, and the suite is offline | The import contract holds, and the suite passes with no Composio credentials (v2) |
| SP-AC-15 | A slot that became busy moves | At fire time, a slot that is now busy moves to the next free fit that day, or proceeds if none exists. A re-check that errors or exceeds 5 seconds proceeds at the planned slot. A moved check-in is never moved into quiet hours. Blocking since S1's promotion on 2026-11-21 |
| SP-AC-16 | `wiser next-slots` explains itself | It prints the next seven picks, each with its source. Advisory |
| SP-AC-17 | A less busy day takes the check-in, never at the cost of the week | **Added 2026-11-25 (C1).** With a calendar connected and fewer than 7 active days, the next check-in moves to the least busy candidate day with a free fit, the earliest on a tie, where candidates keep the coming week's count of check-ins. One calendar call covers every candidate. A course studied daily, a calendar failure, or parameter 62 off keeps the quota's day. The first check-in, a snooze and a re-check are unchanged. Advisory |
| SP-AC-18 | The learner chooses which calendars count | **Added 2026-11-25 (C2).** The dashboard lists the connection's calendars live, primary selected by default. Only listed ids, at least one, can be chosen; the worker stores them for the connected account and re-picks the next check-in. One free and busy call covers every chosen calendar; one Google cannot read is free with a warning, all failing is a calendar error. A new connection resets to the primary calendar. No calendar id or name reaches telemetry or logs. Advisory |

### 12.2 Evaluation Criteria

- **SP-AC-1 to SP-AC-15 are release blocking.** SP-AC-16 is advisory.
  SP-AC-15 became blocking on 2026-11-21 with S1's promotion to Must: picks
  are made a day ahead, so without the re-check a meeting booked afterwards
  lands the check-in inside it.
- SP-AC-3, SP-AC-4 and SP-AC-5 are the guarantee from PRD decision 4 that the
  calendar can never stall the course. Each is a separate test because each
  reaches the fallback by a different path.
- SP-AC-10 and SP-AC-11 are the privacy criteria. In v2, SP-AC-11 asserts
  the exact tool slug, because a broader tool would still work and would
  never fail functionally.
- SP-AC-6 runs in a timezone with daylight saving, such as Europe/London,
  even though the default timezone has none, because the learner can change
  it.

### 12.3 Automated Test Cases

**Unit, fast, no I/O**

1. SP-AC-1, SP-AC-2, SP-AC-3: the slot function over constructed free and busy results, including back-to-back busy blocks and a gap at the window's end
2. SP-AC-6: picks on both daylight saving transition days
3. SP-AC-7: the rolling quota over 28 days at 1, 3, 5 and 7 active days
4. SP-AC-8: snooze from several times of day
5. SP-AC-9: each configuration refusal
6. SP-AC-11 (v2): the adapter's request names only the free and busy tool

**Integration, fake calendar plus Postgres**

7. SP-AC-4: an error, and a response slower than 5 seconds
8. SP-AC-5 (v2): a revoked connection over five study days, then an auth refusal
9. SP-AC-10 (v2): a scripted account response carrying token fields, then scan the row, the captured logs, the telemetry and a `pg_dump`
10. SP-AC-13: disconnect

**Contract**

11. A recorded Composio free and busy tool response, with `data` as a string and as an object, parses through the adapter, and an error envelope maps to the right class (v2)

**Static**

12. SP-AC-14 (v2): the import contract and source-scan test include the Composio adapter. The Composio key is in `.env.example` and the secret scan; the Google and encryption key settings are gone

**Added 2026-11-21** (numbered on, so earlier references hold)

13. SP-AC-15, integration: a fire-time re-check against a now-busy slot with a later free fit, with none, with a calendar error, and with a response slower than 5 seconds

**Added 2026-11-25**, in `test_surfaces_extras_cases.py` and `test_surfaces_extras_unit_cases.py`

14. SP-AC-17: the pure rules (busy minutes, the least busy day, the coming week's capacity), a less busy later day chosen with one calendar call, a daily course, a calendar failure, and the parameter off
15. SP-AC-18: listing and choosing calendars, a chosen calendar's busy time moving the check-in, unknown and empty choices refused, a new connection resetting the choice; contract cases for several calendars in one query, per-calendar errors, the list across pages, and the recorder replacing ids

### 12.4 Edge Cases to Handle

| Edge case | Required behaviour |
| :---- | :---- |
| The minutes per day exceed the whole window | No free fit is possible, so the fixed slot is used |
| An all-day event on the calendar | Busy for the whole day, so the fixed slot is used |
| The learner travels and changes timezone on the dashboard | Picks follow the new timezone from the next local day (v2, ADR 0022) |
| The calendar is connected twice | The second connection replaces the first. One row (v2) |
| The consent screen is closed without granting | The connection never reaches `ACTIVE`; nothing is stored as connected (v2) |
| A learner connected under v1 | The stored token is dropped by migration 0006 and the learner is asked once to reconnect from the dashboard (v2) |
