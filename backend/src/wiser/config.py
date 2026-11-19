"""Configuration.

Every operational parameter fixed by ADR 0006 is read from here, never
hard-coded, because the acceptance criteria assert the configured value rather
than a literal. Secrets live in environment variables only, per the plan's
non-functional requirements.
"""

from __future__ import annotations

import functools
from datetime import time
from enum import StrEnum
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from wiser.quiet_hours import QuietHours

# This is a monorepo: the backend package lives in backend/src/wiser, and the
# single .env sits at the repository root so Compose and the backend share it.
# Listing the root first and the cwd second means a local .env inside backend
# can still override for one-off work, because later entries win.
_REPO_ROOT = Path(__file__).resolve().parents[3]


class TransportMode(StrEnum):
    """M1. Two transports, one ingest path."""

    POLLING = "polling"
    WEBHOOK = "webhook"


def _parse_time(value: str | time) -> time:
    if isinstance(value, time):
        return value
    parts = value.strip().split(":")
    if len(parts) not in (2, 3):
        raise ValueError(f"expected HH:MM, got {value!r}")
    return time(*(int(p) for p in parts))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="WISER_",
        env_file=(_REPO_ROOT / ".env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ---------------------------------------------------------------- core
    database_url: str = "postgresql://wiser:wiser@127.0.0.1:5432/wiser"
    db_pool_min_size: int = 2
    db_pool_max_size: int = 10
    log_level: str = "INFO"
    environment: str = "development"

    # ------------------------------------------------------------- channel
    telegram_bot_token: str = ""
    telegram_api_base: str = "https://api.telegram.org"
    # M2. Numeric Telegram user IDs. Comma separated, tolerant of whitespace
    # and a stray plus prefix left over from the phone number era.
    # NoDecode: pydantic-settings would otherwise try to JSON decode the
    # environment value before the validator below ever sees it, and
    # "424242,999999" is not JSON.
    telegram_allowlist: Annotated[list[int], NoDecode] = Field(default_factory=list)
    transport_mode: TransportMode = TransportMode.POLLING
    webhook_url: str = ""
    webhook_secret_token: str = ""
    webhook_path: str = "/telegram/webhook"
    polling_timeout_seconds: int = 25

    # -------------------------------------------------------- quiet hours
    timezone: str = "Asia/Kolkata"
    quiet_hours_start: time = time(22, 0)
    quiet_hours_end: time = time(8, 0)
    # ADR 0006 parameter 7.
    quiet_hours_release_rate_seconds: int = 20
    # Testing and debugging override. Setting this false collapses the window
    # to zero length, which QuietHours already treats as off, so a developer
    # can exercise the send path at 02:00 without editing the window times and
    # forgetting to put them back. It must stay true in production, and the
    # process logs a CRITICAL line at startup when it is not.
    quiet_hours_enabled: bool = True

    # --------------------------------------------- ADR 0006 parameters 1-6
    debounce_seconds: int = 3
    claim_lease_seconds: int = 300
    ambiguous_send_recovery_seconds: int = 60
    # Five retries after the first attempt, so six sends at most. The backoff
    # schedule below has five entries and ADR 0006 describes it as spanning
    # roughly twelve minutes: 10 + 30 + 90 + 270 + 300 is 700 seconds, which
    # is only true if every delay is used. That arithmetic is what settles the
    # reading of "retried exactly 5 times" in AC-19.
    # C1. An event claimed this many times without completing stops being retried.
    event_max_attempts: int = 5
    outbox_max_retries: int = 5
    outbox_backoff_schedule: Annotated[list[int], NoDecode] = Field(
        default_factory=lambda: [10, 30, 90, 270, 300]
    )
    outbox_backoff_jitter: bool = True
    # Deliberately inside the 5 minute timer accuracy target, so the alert
    # precedes the breach. If that target moves, this moves with it.
    watchdog_threshold_seconds: int = 180

    # M14. Webhook health. A single transient blip is not a fault, so the
    # condition must hold for this many consecutive ticks before it alerts.
    webhook_pending_alert_threshold: int = 0
    webhook_error_recency_seconds: int = 600
    webhook_unhealthy_ticks: int = 2

    # ---------------------------------------------------------- loop rates
    scheduler_tick_seconds: int = 60
    worker_poll_seconds: float = 1.0
    sender_poll_seconds: float = 1.0
    watchdog_check_seconds: float = 30.0
    # M9. One fixed key, held on a dedicated connection for the run duration.
    advisory_lock_key: int = 0x57495345

    # Deliberate crash points for manual tests 6 and 7. Empty in normal
    # operation, and the process shouts at startup when it is not.
    # Values: crash_after_send, crash_before_commit.
    fault_injection: str = ""

    # ---------------------------------------------------------- telemetry
    posthog_api_key: str = ""
    posthog_host: str = "https://us.i.posthog.com"
    posthog_distinct_id: str = "wiser-backbone"

    # ------------------------------------------------------------- alerts
    resend_api_key: str = ""
    alert_from_email: str = "Wiser <onboarding@resend.dev>"
    alert_to_email: str = ""

    # --------------------------------------------------------------- http
    api_host: str = "0.0.0.0"  # noqa: S104  published only inside the Compose network
    api_port: int = 8000

    @field_validator("telegram_allowlist", mode="before")
    @classmethod
    def _parse_allowlist(cls, value: object) -> list[int]:
        if value is None or value == "":
            return []
        if isinstance(value, list):
            raw = [str(v) for v in value]
        else:
            raw = str(value).replace(";", ",").split(",")
        ids: list[int] = []
        for item in raw:
            cleaned = item.strip().strip("+").replace(" ", "")
            if not cleaned:
                continue
            if not cleaned.isdigit():
                raise ValueError(
                    f"allowlist entries must be numeric Telegram user IDs, got {item!r}"
                )
            ids.append(int(cleaned))
        return ids

    @field_validator("quiet_hours_start", "quiet_hours_end", mode="before")
    @classmethod
    def _coerce_time(cls, value: object) -> time:
        if isinstance(value, str):
            return _parse_time(value)
        return value  # type: ignore[return-value]

    @field_validator("outbox_backoff_schedule", mode="before")
    @classmethod
    def _parse_schedule(cls, value: object) -> list[int]:
        if isinstance(value, str):
            return [int(p.strip()) for p in value.split(",") if p.strip()]
        return value  # type: ignore[return-value]

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def quiet_hours(self) -> QuietHours:
        # A zero length window is how QuietHours spells "disabled", so the
        # override needs no branch at any call site: every consumer reads this
        # property and inherits the answer.
        end = self.quiet_hours_end if self.quiet_hours_enabled else self.quiet_hours_start
        return QuietHours(
            start=self.quiet_hours_start,
            end=end,
            timezone=self.tz,
        )

    @property
    def asyncpg_dsn(self) -> str:
        """asyncpg rejects the SQLAlchemy style driver suffix."""
        return self.database_url.replace("postgresql+asyncpg://", "postgresql://")

    @property
    def alembic_dsn(self) -> str:
        if self.database_url.startswith("postgresql+asyncpg://"):
            return self.database_url
        return self.database_url.replace("postgresql://", "postgresql+asyncpg://", 1)

    def is_allowlisted(self, telegram_user_id: int | None) -> bool:
        return telegram_user_id is not None and telegram_user_id in self.telegram_allowlist


@functools.lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
