"""The scheduler.

M7: a 60 second tick claims every due timer, writes a timer event into the
inbox, and marks the timer fired in the same transaction. A long outage
produces a catch-up burst on the next tick rather than lost work, which is
success criterion 7.

M14: webhook health is polled on the same tick. The scheduler never sees the
word getWebhookInfo; the adapter returns a channel neutral TransportHealth, so
this stays inside the M13 boundary.

The tick also writes a heartbeat. The scheduler cannot detect its own stall,
so the watchdog that reads that heartbeat lives in the API module, which is
still running when this loop is wedged.
"""

from __future__ import annotations

import asyncio
from datetime import datetime

from wiser.alerts.base import AlertType
from wiser.alerts.service import Alerter
from wiser.channels.base import ChannelAdapter, ChannelError
from wiser.clock import Clock
from wiser.config import Settings, TransportMode
from wiser.db import Database
from wiser.logging import get_logger
from wiser.models import TransportHealth
from wiser.repository import claim_due_timers, get_state, insert_timer_event, set_state
from wiser.state_keys import (
    SCHEDULER_HEARTBEAT,
    WEBHOOK_HEALTH,
    WEBHOOK_UNHEALTHY_ALERTED,
    WEBHOOK_UNHEALTHY_STREAK,
)
from wiser.telemetry.base import Event, Telemetry

log = get_logger(__name__)

HEARTBEAT_KEY = SCHEDULER_HEARTBEAT
WEBHOOK_HEALTH_KEY = WEBHOOK_HEALTH
WEBHOOK_STREAK_KEY = WEBHOOK_UNHEALTHY_STREAK
WEBHOOK_ALERT_KEY = WEBHOOK_UNHEALTHY_ALERTED


class Scheduler:
    def __init__(
        self,
        db: Database,
        *,
        settings: Settings,
        clock: Clock,
        telemetry: Telemetry,
        adapter: ChannelAdapter | None = None,
        alerter: Alerter | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._clock = clock
        self._telemetry = telemetry
        self._adapter = adapter
        self._alerter = alerter
        self._stopping = asyncio.Event()

    async def run_forever(self) -> None:
        log.info("scheduler started", extra={"tick_s": self._settings.scheduler_tick_seconds})
        while not self._stopping.is_set():
            try:
                await self.tick()
            except Exception as exc:
                log.exception("scheduler tick failed", extra={"error_class": type(exc).__name__})
            try:
                await asyncio.wait_for(
                    self._stopping.wait(), timeout=self._settings.scheduler_tick_seconds
                )
            except TimeoutError:
                pass

    def stop(self) -> None:
        self._stopping.set()

    # --------------------------------------------------------------- tick

    async def tick(self) -> int:
        now = self._clock.now()
        fired = await self.fire_due_timers(now)
        await self.check_transport_health(now)
        await self.heartbeat(now)
        return fired

    async def fire_due_timers(self, now: datetime) -> int:
        """M7. Claim, convert to events, and mark fired, all in one transaction."""
        async with self._db.transaction() as conn:
            rows = await claim_due_timers(conn, now=now)
            fired = []
            for row in rows:
                payload = row["payload"] or {}
                await insert_timer_event(
                    conn,
                    timer_id=row["id"],
                    kind=row["kind"],
                    payload=payload,
                    due_at=row["due_at"],
                    correlation_id=row["correlation_id"] or f"timer-{row['id']}",
                    now=now,
                )
                fired.append((row["kind"], (now - row["due_at"]).total_seconds()))

        for kind, lateness in fired:
            catch_up = lateness > self._settings.scheduler_tick_seconds
            log.info(
                "timer fired",
                extra={"kind": kind, "lateness_s": round(lateness, 3), "catch_up": catch_up},
            )
            # The primary source for the timer accuracy indicator.
            self._telemetry.emit(
                Event.TIMER_FIRED,
                {"kind": kind, "lateness_s": round(lateness, 3), "catch_up": catch_up},
            )
        return len(fired)

    async def heartbeat(self, now: datetime) -> None:
        async with self._db.transaction() as conn:
            await set_state(conn, HEARTBEAT_KEY, now.isoformat(), now=now)

    # ------------------------------------------------------ transport health

    async def check_transport_health(self, now: datetime) -> TransportHealth | None:
        """M14. The replacement for session health, which no longer exists."""
        if self._adapter is None:
            return None
        if self._settings.transport_mode != TransportMode.WEBHOOK:
            # In polling mode there is no webhook to be unhealthy, and asking
            # would raise an alert about a URL we deliberately did not set.
            return None

        try:
            health = await self._adapter.transport_health()
        except ChannelError as exc:
            log.warning("transport health check failed", extra={"error_class": type(exc).__name__})
            return None

        unhealthy_now = (
            not health.url_configured
            or health.pending_count > self._settings.webhook_pending_alert_threshold
            or (
                health.last_error_at is not None
                and (now - health.last_error_at).total_seconds()
                <= self._settings.webhook_error_recency_seconds
            )
        )

        async with self._db.acquire() as conn:
            streak = int(await get_state(conn, WEBHOOK_STREAK_KEY) or 0)
        streak = streak + 1 if unhealthy_now else 0
        verdict_unhealthy = streak >= self._settings.webhook_unhealthy_ticks

        async with self._db.transaction() as conn:
            previous = await get_state(conn, WEBHOOK_HEALTH_KEY) or {}
            await set_state(conn, WEBHOOK_STREAK_KEY, streak, now=now)
            await set_state(
                conn,
                WEBHOOK_HEALTH_KEY,
                {
                    "healthy": not verdict_unhealthy,
                    "url_configured": health.url_configured,
                    "pending_update_count": health.pending_count,
                    "last_error_at": (
                        health.last_error_at.isoformat() if health.last_error_at else None
                    ),
                    "last_error_message": health.last_error_message,
                    "checked_at": now.isoformat(),
                },
                now=now,
            )

        if previous.get("healthy", True) != (not verdict_unhealthy):
            self._telemetry.emit(
                Event.WEBHOOK_HEALTH_CHANGED,
                {
                    "pending_update_count": health.pending_count,
                    "last_error_message": health.last_error_message,
                    "healthy": not verdict_unhealthy,
                },
            )

        if self._alerter is not None:
            await self._alerter.raise_on_transition(
                WEBHOOK_ALERT_KEY,
                unhealthy=verdict_unhealthy,
                alert_type=AlertType.WEBHOOK_UNHEALTHY,
                subject="Wiser: webhook delivery is failing",
                body=(
                    f"pending_update_count is {health.pending_count}. "
                    f"Last error: {health.last_error_message or 'none reported'}.\n\n"
                    "Telegram retains undelivered updates for 24 hours. Run the drain "
                    "procedure (wiser drain-webhook) before that window closes, or the "
                    "pending updates are lost."
                ),
            )
        return health
