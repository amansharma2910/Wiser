"""The settings record (ADR 0022 decisions 1 to 6).

Timezone, quiet hours, the check-in window and the fixed slot move from the
environment to one Postgres row. Three pieces live here, each small:

* ``validate_schedule``: the one validation rule, shared by startup (the
  environment seed) and the dashboard (decision 6, ADR 0015 decision 7).
* ``LiveSettings``: the in-process holder (decision 2). Every service holds
  the one ``Settings`` object built at startup, so the holder writes the
  current values into that object in place, and every existing reader of
  ``settings.tz``, ``settings.quiet_hours`` and the window and slot fields
  sees them with no change of signature. It is correct only because ADR 0002
  keeps everything in one process.
* ``SettingsOwner``: the router's owner for internal ``settings`` events
  (decision 4). The API validates a change and inserts the event; this owner
  applies it under the worker's run lock, in one commit with its audit entry,
  the held-message recompute and the re-pick of the next check-in.

Precedence (decision 1): once the row exists it is the only source; the
environment only seeds it. A missing row is inserted from the environment
with no alert; an unreadable row leaves the environment values in force and
raises one alert, so quiet hours are never unenforced.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from wiser.alerts.base import AlertType
from wiser.clock import Clock
from wiser.db import Database
from wiser.logging import get_logger
from wiser.models import (
    DomainOp,
    DomainWrite,
    EventRecord,
    MessageReason,
    OutboundMessage,
    RunOutcome,
    TimerRequest,
)
from wiser.repository import load_settings_row, seed_settings_row
from wiser.schedule_names import SETTINGS_TIMER_KIND
from wiser.schedule_rules import (
    SCHEDULE_FIELDS,
    SettingsInvalid,
    merged,
    next_local_date,
    parse_time,
    schedule_of,
    validate_schedule,
)
from wiser.telemetry.base import Event, Telemetry

log = get_logger(__name__)

SETTINGS_UNREADABLE_STATE = "settings_unreadable"

LINK_CODE_MESSAGE = (
    "Your Wiser dashboard link code is {code}. It expires in {minutes} minutes. "
    "If you did not ask for it, ignore this message."
)


# --------------------------------------------------------------- the holder


def record_single_process(entrypoint: str) -> None:
    """ADR 0022 decision 2's startup guard (DA-AC-12). The live holder is
    valid only because ADR 0002 keeps the API and the worker in one process,
    so every entrypoint says at startup whether that holds for it."""
    if entrypoint == "run":
        log.info(
            "settings holder shared by the API and the worker in one process",
            extra={"entrypoint": entrypoint, "single_process": True},
        )
    else:
        log.warning(
            "this process holds its own settings holder; dashboard changes applied "
            "by a worker in another process are not seen here until restart. "
            "Production runs wiser.run, one process (ADR 0002, ADR 0022)",
            extra={"entrypoint": entrypoint, "single_process": False},
        )


class LiveSettings:
    """ADR 0022 decision 2. See the module docstring."""

    def __init__(self, settings: Any, clock: Clock) -> None:
        self._settings = settings
        self._clock = clock
        self.pending_timezone: str | None = None
        self.pending_from: date | None = None
        self.version: int | None = None
        settings.attach_live(self)

    def tz(self) -> ZoneInfo:
        """Decision 3: a pending timezone takes effect from its local date,
        reckoned in the timezone it replaces, so today ends as it began."""
        base = ZoneInfo(self._settings.timezone)
        if self.pending_timezone and self.pending_from is not None:
            if self._clock.now().astimezone(base).date() >= self.pending_from:
                return ZoneInfo(self.pending_timezone)
        return base

    def apply(self, row: Any) -> None:
        """Write a row's values into the shared Settings object in place."""
        for name in SCHEDULE_FIELDS:
            setattr(self._settings, name, row[name])
        self.pending_timezone = row["pending_timezone"]
        self.pending_from = row["pending_timezone_from"]
        self.version = row["version"]

    async def load(self, db: Database, *, alerter: Any | None = None) -> None:
        """Startup. Seed a missing row from the environment; on an unreadable
        row keep the environment values and alert once."""
        try:
            async with db.transaction() as conn:
                row = await load_settings_row(conn)
                if row is None:
                    schedule = schedule_of(self._settings)
                    validate_schedule(
                        schedule, quiet_hours_enabled=self._settings.quiet_hours_enabled
                    )
                    row = await seed_settings_row(conn, schedule, now=self._clock.now())
        except SettingsInvalid:
            raise
        except Exception:
            log.exception("the settings row could not be read; using the environment values")
            if alerter is not None:
                try:
                    await alerter.raise_on_transition(
                        SETTINGS_UNREADABLE_STATE,
                        unhealthy=True,
                        alert_type=AlertType.SETTINGS_UNREADABLE,
                        subject="Wiser: the settings record could not be read",
                        body="Quiet hours and check-ins use the environment values until it can.",
                    )
                except Exception:
                    log.exception("could not raise the settings alert")
            return
        self.apply(row)


# ---------------------------------------------------------------- the owner


def hash_code(code: str, *, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(8)
    digest = hashlib.sha256(f"{salt}:{code}".encode()).hexdigest()
    return f"{salt}${digest}"


def code_matches(code: str, stored: str | None) -> bool:
    if not stored or "$" not in stored:
        return False
    salt = stored.split("$", 1)[0]
    return secrets.compare_digest(hash_code(code.strip(), salt=salt), stored)


class SettingsOwner:
    """The ``settings`` owner on the router (ADR 0022 decisions 4 and 8)."""

    def __init__(
        self,
        *,
        settings: Any,
        live: LiveSettings,
        telemetry: Telemetry,
        clock: Clock,
        calendar: Any | None = None,
    ) -> None:
        self._settings = settings
        self._live = live
        self._telemetry = telemetry
        self._clock = clock
        self._calendar = calendar

    async def handle(
        self,
        event: EventRecord,
        *,
        outcome: RunOutcome,
        sessions: Any | None,
        sctx: Any | None,
        now: datetime,
    ) -> None:
        action = event.payload.get("action") or (event.payload.get("payload") or {}).get("action")
        if action == "fold":
            await self._fold(outcome=outcome, sessions=sessions, sctx=sctx, now=now)
        elif action == "change":
            await self._change(event, outcome=outcome, sessions=sessions, sctx=sctx, now=now)
        elif action == "link_request":
            self._link_request(event, outcome=outcome, now=now)
        elif self._calendar is not None and action in self._calendar.actions:
            await self._calendar.handle(
                event, outcome=outcome, sessions=sessions, sctx=sctx, now=now
            )
        else:
            log.error("a settings event with an unknown action", extra={"action": str(action)})

    async def _change(
        self, event: EventRecord, *, outcome: RunOutcome, sessions, sctx, now: datetime
    ) -> None:
        current = schedule_of(self._settings)
        changes: dict[str, Any] = dict(event.payload.get("values") or {})
        try:
            proposed = merged(current, changes)
            validate_schedule(proposed, quiet_hours_enabled=self._settings.quiet_hours_enabled)
        except SettingsInvalid as exc:
            # The API validated against the same rule; this only happens if
            # settings changed between the request and this run.
            log.warning("a settings change was refused at apply", extra={"refusal": exc.refusal})
            return

        effective_tz = self._live.tz()
        row = proposed.as_json()
        pending_timezone, pending_from = self._live.pending_timezone, self._live.pending_from
        timezone_deferred = False
        if proposed.timezone != current.timezone:
            # Decision 3: the change applies from the next local day, in the
            # timezone it replaces. The current day keeps its timezone.
            row["timezone"] = current.timezone
            pending_timezone = proposed.timezone
            pending_from = next_local_date(now, effective_tz)
            timezone_deferred = True
        fields = sorted(
            name for name in SCHEDULE_FIELDS if getattr(proposed, name) != getattr(current, name)
        )
        row["pending_timezone"] = pending_timezone
        row["pending_timezone_from"] = pending_from.isoformat() if pending_from else None
        outcome.writes.append(
            DomainWrite(
                op=DomainOp.SAVE_SETTINGS,
                payload={
                    "row": row,
                    "old": current.as_json(),
                    "new": proposed.as_json(),
                    "source": "dashboard",
                },
            )
        )
        outcome.after_commit.append(lambda: self._live.apply(_row_from(row)))
        quiet_changed = (
            proposed.quiet_hours_start != current.quiet_hours_start
            or proposed.quiet_hours_end != current.quiet_hours_end
        )
        if quiet_changed and self._settings.quiet_hours_enabled:
            outcome.writes.append(
                DomainWrite(
                    op=DomainOp.RECOMPUTE_HELD,
                    payload={
                        "timezone": str(effective_tz),
                        "start": proposed.quiet_hours_start.strftime("%H:%M"),
                        "end": proposed.quiet_hours_end.strftime("%H:%M"),
                        "release_rate_seconds": self._settings.quiet_hours_release_rate_seconds,
                    },
                )
            )
        if timezone_deferred and pending_from is not None:
            # The next check-in is re-picked at the boundary, in the new
            # timezone, by the fold below. Today's stays as it is.
            outcome.timers.append(
                TimerRequest(
                    kind=SETTINGS_TIMER_KIND,
                    due_at=datetime.combine(pending_from, time(0), tzinfo=effective_tz),
                    payload={"action": "fold", "pending_timezone": pending_timezone},
                )
            )
        repicked = False
        schedule_changed = any(
            name in fields
            for name in ("checkin_window_start", "checkin_window_end", "checkin_fixed_slot")
        )
        if schedule_changed:
            repicked = await self._repick(
                sessions,
                sctx,
                now=now,
                values={n: getattr(proposed, n) for n in SCHEDULE_FIELDS if n != "timezone"},
            )
        submitted = event.payload.get("submitted_at")
        latency_ms = None
        if submitted:
            try:
                latency_ms = int((now - datetime.fromisoformat(submitted)).total_seconds() * 1000)
            except ValueError:
                latency_ms = None
        if fields and self._settings.telegram_allowlist:
            # Dashboard S5. Not a reply to a Telegram message, so quiet hours
            # hold it like any other message Wiser starts (ADR 0014).
            outcome.messages.append(
                OutboundMessage(
                    target=str(self._settings.telegram_allowlist[0]),
                    body=settings_confirmation(fields, timezone_deferred=timezone_deferred),
                    reason=MessageReason.REPLY,
                    idempotency_key=f"settings-confirm-{event.id}",
                )
            )
        self._telemetry.emit(
            Event.SETTINGS_CHANGE_APPLIED,
            {
                "fields": fields,
                "apply_latency_ms": latency_ms,
                "checkin_repicked": repicked,
                "held_recomputed": quiet_changed,
                "timezone_deferred": timezone_deferred,
            },
        )

    async def _repick(
        self, sessions, sctx, *, now: datetime, values: dict[str, Any], fold: bool = False
    ) -> bool:
        """Re-pick the next check-in under values not yet committed. Picks read
        the live settings, so the values go in first, on this in-memory object
        only, and are put back afterwards; the worker applies the committed
        row once the run commits."""
        if sessions is None or sctx is None:
            return False
        previous = {name: getattr(self._settings, name) for name in SCHEDULE_FIELDS}
        pending = (self._live.pending_timezone, self._live.pending_from)
        try:
            for name, value in values.items():
                setattr(self._settings, name, value)
            if fold:
                self._live.pending_timezone, self._live.pending_from = None, None
            return bool(await sessions.repick_checkin(sctx, now=now))
        finally:
            for name, value in previous.items():
                setattr(self._settings, name, value)
            self._live.pending_timezone, self._live.pending_from = pending

    async def _fold(self, *, outcome: RunOutcome, sessions, sctx, now: datetime) -> None:
        """Decision 3, at the boundary: the pending timezone becomes the
        timezone, and the next check-in is re-picked in it."""
        pending, pending_from = self._live.pending_timezone, self._live.pending_from
        if not pending or pending_from is None:
            return
        old_tz = ZoneInfo(self._settings.timezone)
        if now.astimezone(old_tz).date() < pending_from:
            return
        current = schedule_of(self._settings)
        row = current.as_json() | {
            "timezone": pending,
            "pending_timezone": None,
            "pending_timezone_from": None,
        }
        outcome.writes.append(
            DomainWrite(
                op=DomainOp.SAVE_SETTINGS,
                payload={
                    "row": row,
                    "old": current.as_json(),
                    "new": current.as_json() | {"timezone": pending},
                    "source": "fold",
                },
            )
        )
        outcome.after_commit.append(lambda: self._live.apply(_row_from(row)))
        await self._repick(sessions, sctx, now=now, values={"timezone": pending}, fold=True)

    def _link_request(self, event: EventRecord, *, outcome: RunOutcome, now: datetime) -> None:
        """Decision 8. The worker makes the code, stores only its hash, and
        sends it to the allowlisted chat as a reply to the learner's own
        dashboard request (ADR 0014 amendment)."""
        if not self._settings.telegram_allowlist:
            log.error("a link code was requested with no allowlisted Telegram user")
            return
        code = f"{secrets.randbelow(1_000_000):06d}"
        minutes = self._settings.link_code_minutes
        outcome.writes.append(
            DomainWrite(
                op=DomainOp.SAVE_LINK_CODE,
                payload={
                    "code_hash": hash_code(code),
                    "expires_at": (now + timedelta(minutes=minutes)).isoformat(),
                },
            )
        )
        requested_at = event.created_at or now
        outcome.messages.append(
            OutboundMessage(
                target=str(self._settings.telegram_allowlist[0]),
                body=LINK_CODE_MESSAGE.format(code=code, minutes=minutes),
                reason=MessageReason.REPLY,
                in_reply_to_at=requested_at,
                idempotency_key=f"link-code-{event.id}",
            )
        )
        self._telemetry.emit(Event.TELEGRAM_LINK_REQUESTED, {})


_FIELD_NAMES = {
    "timezone": "timezone",
    "quiet_hours_start": "quiet hours",
    "quiet_hours_end": "quiet hours",
    "checkin_window_start": "check-in window",
    "checkin_window_end": "check-in window",
    "checkin_fixed_slot": "fixed check-in time",
}


def settings_confirmation(fields: list[str], *, timezone_deferred: bool) -> str:
    names = sorted({_FIELD_NAMES[f] for f in fields if f in _FIELD_NAMES})
    changed = ", ".join(names) if names else "settings"
    tail = " The new timezone applies from tomorrow." if timezone_deferred else ""
    return f"Your Wiser settings were updated from the dashboard: {changed}.{tail}"


def _row_from(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"timezone": row["timezone"]}
    for name in SCHEDULE_FIELDS:
        if name != "timezone":
            out[name] = parse_time(row[name])
    out["pending_timezone"] = row.get("pending_timezone")
    pending_from = row.get("pending_timezone_from")
    out["pending_timezone_from"] = date.fromisoformat(pending_from) if pending_from else None
    out["version"] = row.get("version")
    return out
