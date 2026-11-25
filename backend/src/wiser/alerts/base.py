"""The alert interface.

ADR 0003 as amended on 2026-11-18: alerts go by email, because Telegram is now
the primary channel and an alert that travels over the failing component is
not an alert. This is the only part of the system with no Telegram dependency.

Two properties are binding, both from QA section 12.4:

* An alert failure must never crash the caller and never block a run.
* A failure to alert is logged and surfaced on the health endpoint, because a
  silent alerting failure is the worst case of all.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from wiser.logging import get_logger

log = get_logger(__name__)


class AlertType(StrEnum):
    WEBHOOK_UNHEALTHY = "webhook_unhealthy"
    SCHEDULER_STALLED = "scheduler_stalled"
    DEAD_LETTER = "dead_letter"
    CHANNEL_AUTH_FAILED = "channel_auth_failed"
    DATABASE_UNAVAILABLE = "database_unavailable"
    # Phase 2. A permanent model failure is an operator problem that nothing
    # else in the system would mention, and the daily spend threshold is a
    # warning the gateway raises once per local day.
    MODEL_CALL_FAILED = "model_call_failed"
    DAILY_SPEND = "daily_spend"
    # Phase 3, slot-picker M10 and SP-AC-5. Once per token failure.
    CALENDAR_DISCONNECTED = "calendar_disconnected"
    # Phase 5. A rejected vendor key will not fix itself, so each raises one
    # deduplicated alert (ADR 0021 decision 10, ADR 0024 decision 9).
    SPEECH_AUTH = "speech_auth"
    SEARCH_AUTH = "search_auth"
    CALENDAR_REVOKE_FAILED = "calendar_revoke_failed"
    SETTINGS_UNREADABLE = "settings_unreadable"


@dataclass
class AlertResult:
    delivered: bool
    error: str | None = None


class AlertSender(Protocol):
    channel: str

    async def send(self, alert_type: AlertType, subject: str, body: str) -> AlertResult:
        """Deliver an alert. Returns a result rather than raising."""
        ...

    async def close(self) -> None: ...


class NullAlertSender:
    """Used when no email credential is configured. Logs and moves on."""

    channel = "log"

    def __init__(self) -> None:
        self.last_error: str | None = None

    async def send(self, alert_type: AlertType, subject: str, body: str) -> AlertResult:
        log.warning(
            "alert raised with no delivery channel configured",
            extra={"alert_type": str(alert_type), "subject": subject},
        )
        return AlertResult(delivered=False, error="no alert channel configured")

    async def close(self) -> None:
        return None


@dataclass
class RecordedAlert:
    alert_type: AlertType
    subject: str
    body: str
    at: datetime | None = None


class MemoryAlertSender:
    """Records alerts for assertion. AC-14, AC-18 and AC-19 count these."""

    channel = "memory"

    def __init__(self, *, fail: bool = False) -> None:
        self.alerts: list[RecordedAlert] = []
        self.fail = fail

    async def send(self, alert_type: AlertType, subject: str, body: str) -> AlertResult:
        if self.fail:
            return AlertResult(delivered=False, error="simulated alert failure")
        self.alerts.append(RecordedAlert(alert_type=alert_type, subject=subject, body=body))
        return AlertResult(delivered=True)

    def count(self, alert_type: AlertType | None = None) -> int:
        if alert_type is None:
            return len(self.alerts)
        return sum(1 for alert in self.alerts if alert.alert_type is alert_type)

    async def close(self) -> None:
        return None
