"""Construction of the concrete adapters.

This is the only place that decides which implementation of each port is in
play. Keeping it separate from the four modules is what lets the M13 contract
in pyproject.toml forbid the processing core from importing the vendor at all:
a module entrypoint calls in here, gets a port back, and injects it.

Every adapter degrades to a safe no-op when its credential is absent, so the
system runs end to end on a laptop with nothing but a bot token.
"""

from __future__ import annotations

from wiser.alerts.base import AlertSender, NullAlertSender
from wiser.alerts.resend import ResendAlertSender
from wiser.channels.base import ChannelAdapter
from wiser.channels.fake import FakeChannelAdapter
from wiser.channels.telegram import TelegramAdapter
from wiser.clock import Clock, SystemClock
from wiser.config import Settings
from wiser.db import Database
from wiser.logging import get_logger
from wiser.telemetry.base import NullTelemetry, Telemetry
from wiser.telemetry.posthog import PostHogTelemetry

log = get_logger(__name__)


def build_clock() -> Clock:
    return SystemClock()


def build_database(settings: Settings) -> Database:
    return Database(
        settings.asyncpg_dsn,
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
    )


def build_telemetry(settings: Settings) -> Telemetry:
    if not settings.posthog_api_key:
        log.info("no PostHog key configured; telemetry emission is disabled")
        return NullTelemetry()
    return PostHogTelemetry(
        settings.posthog_api_key,
        host=settings.posthog_host,
        distinct_id=settings.posthog_distinct_id,
    )


def build_alert_sender(settings: Settings) -> AlertSender:
    if not (settings.resend_api_key and settings.alert_to_email):
        log.warning("no email alert channel configured; alerts will only be logged")
        return NullAlertSender()
    return ResendAlertSender(
        settings.resend_api_key,
        from_email=settings.alert_from_email,
        to_email=settings.alert_to_email,
    )


def build_channel(settings: Settings) -> ChannelAdapter:
    if not settings.telegram_bot_token:
        # Running without a token is useful for local schema work and for the
        # manual drill in docs/user_testing_documentation.md that does not
        # involve Telegram at all. It must never happen in production.
        log.warning("no bot token configured; using the fake channel adapter")
        return FakeChannelAdapter()
    return TelegramAdapter(settings.telegram_bot_token, api_base=settings.telegram_api_base)
