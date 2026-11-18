"""Alert raising with transition semantics.

AC-14 and AC-18 both assert that exactly one email is raised, not one per
check. A condition that stays true for an hour must not produce sixty alerts,
so the alerter records the last known state in system_state and fires only on
a change. Dead letters are different and alert per row, because each one is a
distinct piece of lost work.
"""

from __future__ import annotations

from wiser.alerts.base import AlertResult, AlertSender, AlertType
from wiser.clock import Clock
from wiser.db import Database
from wiser.logging import get_logger
from wiser.repository import get_state, set_state
from wiser.telemetry.base import Event, Telemetry

log = get_logger(__name__)


class Alerter:
    def __init__(
        self,
        sender: AlertSender,
        *,
        telemetry: Telemetry,
        db: Database | None = None,
        clock: Clock,
    ) -> None:
        self._sender = sender
        self._telemetry = telemetry
        self._db = db
        self._clock = clock
        self.last_error: str | None = None
        self.last_alert_at = None

    async def raise_alert(self, alert_type: AlertType, subject: str, body: str) -> AlertResult:
        result = await self._sender.send(alert_type, subject, body)
        self._telemetry.emit(
            Event.ALERT_RAISED,
            {
                "alert_type": str(alert_type),
                "channel": self._sender.channel,
                "delivered": result.delivered,
            },
        )
        if result.delivered:
            self.last_error = None
            self.last_alert_at = self._clock.now()
        else:
            # Surfaced on the health endpoint. A failure to alert is never
            # allowed to be silent, per QA section 12.4.
            self.last_error = result.error
            log.error(
                "alert delivery failed",
                extra={"alert_type": str(alert_type), "error": result.error},
            )
        return result

    async def raise_on_transition(
        self,
        state_key: str,
        *,
        unhealthy: bool,
        alert_type: AlertType,
        subject: str,
        body: str,
    ) -> bool:
        """Alert only when the condition changes. Returns True when it fired."""
        previous = False
        if self._db is not None and self._db.connected:
            async with self._db.acquire() as conn:
                previous = bool(await get_state(conn, state_key) or False)

        if unhealthy == previous:
            return False

        fired = False
        if unhealthy:
            await self.raise_alert(alert_type, subject, body)
            fired = True
        else:
            log.info("condition recovered", extra={"alert_type": str(alert_type)})

        if self._db is not None and self._db.connected:
            async with self._db.acquire() as conn:
                await set_state(conn, state_key, unhealthy, now=self._clock.now())
        return fired
