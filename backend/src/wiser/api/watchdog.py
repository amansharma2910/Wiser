"""The scheduler watchdog (ADR 0002, AC-14).

The single-process topology trades process isolation for code discipline, so
a blocking call anywhere in the process can starve the timer tick. The
watchdog converts that from a silent accuracy failure into a visible one.

It lives in the API module rather than the scheduler for the obvious reason:
a stalled scheduler cannot report that it has stalled. The API event loop is
a different task and keeps running.

The threshold, 3 minutes, sits deliberately inside the 5 minute timer
accuracy target so the alert precedes the breach. ADR 0006 is explicit that
if the accuracy target moves, this moves with it.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime

from wiser.alerts.base import AlertType
from wiser.alerts.service import Alerter
from wiser.clock import Clock
from wiser.config import Settings
from wiser.db import Database
from wiser.logging import get_logger
from wiser.repository import get_state
from wiser.state_keys import SCHEDULER_HEARTBEAT, SCHEDULER_STALLED_ALERTED

log = get_logger(__name__)

HEARTBEAT_KEY = SCHEDULER_HEARTBEAT
WATCHDOG_ALERT_KEY = SCHEDULER_STALLED_ALERTED


@dataclass
class SchedulerStatus:
    last_tick: datetime | None
    age_seconds: float | None
    stalled: bool
    threshold_seconds: int


class Watchdog:
    def __init__(
        self,
        db: Database,
        *,
        settings: Settings,
        clock: Clock,
        alerter: Alerter | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._clock = clock
        self._alerter = alerter
        self._started_at = clock.now()
        self._stopping = asyncio.Event()

    async def status(self, now: datetime | None = None) -> SchedulerStatus:
        now = now or self._clock.now()
        threshold = self._settings.watchdog_threshold_seconds
        async with self._db.acquire() as conn:
            raw = await get_state(conn, HEARTBEAT_KEY)

        if raw is None:
            # Nothing has ticked yet. Measure from process start so a cold
            # boot does not alert before the scheduler has had a chance.
            age = (now - self._started_at).total_seconds()
            return SchedulerStatus(None, age, age > threshold, threshold)

        last_tick = datetime.fromisoformat(str(raw))
        age = (now - last_tick).total_seconds()
        return SchedulerStatus(last_tick, age, age > threshold, threshold)

    async def check(self, now: datetime | None = None) -> SchedulerStatus:
        status = await self.status(now)
        if status.stalled:
            log.error(
                "scheduler tick is stalled",
                extra={
                    "age_s": round(status.age_seconds or 0, 1),
                    "threshold_s": status.threshold_seconds,
                },
            )
        if self._alerter is not None:
            await self._alerter.raise_on_transition(
                WATCHDOG_ALERT_KEY,
                unhealthy=status.stalled,
                alert_type=AlertType.SCHEDULER_STALLED,
                subject="Wiser: the scheduler has stalled",
                body=(
                    f"No completed scheduler tick for {round(status.age_seconds or 0)} seconds, "
                    f"against a threshold of {status.threshold_seconds}. The threshold sits "
                    "inside the 5 minute timer accuracy target, so check-ins are at risk but "
                    "have not necessarily been missed yet."
                ),
            )
        return status

    async def run_forever(self) -> None:
        log.info(
            "watchdog started",
            extra={"threshold_s": self._settings.watchdog_threshold_seconds},
        )
        while not self._stopping.is_set():
            try:
                await self.check()
            except Exception as exc:  # noqa: BLE001  the loop must not die
                log.warning("watchdog check failed", extra={"error_class": type(exc).__name__})
            try:
                await asyncio.wait_for(
                    self._stopping.wait(), timeout=self._settings.watchdog_check_seconds
                )
            except TimeoutError:
                pass

    def stop(self) -> None:
        self._stopping.set()
