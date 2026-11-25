"""Shared process bootstrap.

Each of the four modules has its own entrypoint, per ADR 0002. They all need
the same five things first: logging, a clock, a database pool, telemetry and
an alerter. That wiring lives here so the entrypoints stay thin and so
changing it once changes it everywhere.

This module deliberately knows nothing about the four modules themselves. It
builds ports, not services.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from wiser.alerts.base import AlertSender
from wiser.alerts.service import Alerter
from wiser.calendar.actions import CalendarActions
from wiser.calendar.base import CalendarAdapter
from wiser.clock import Clock
from wiser.config import Settings, get_settings
from wiser.db import Database
from wiser.factories import (
    build_alert_sender,
    build_calendar_adapter,
    build_channel,
    build_clock,
    build_database,
    build_fallback_search,
    build_memory_adapter,
    build_phase_four,
    build_planner,
    build_session_engine,
    build_speech,
    build_telemetry,
)
from wiser.faults import warn_if_configured
from wiser.gateway.service import ModelGateway
from wiser.logging import configure_logging, get_logger
from wiser.memory.base import MemoryAdapter
from wiser.planner.service import Planner
from wiser.research.base import SearchAdapter
from wiser.session.service import SessionEngine
from wiser.settings_record import LiveSettings, SettingsOwner
from wiser.speech.base import SpeechToText
from wiser.speech.stage import VoiceStage
from wiser.telemetry.base import Telemetry

log = get_logger(__name__)


@dataclass
class Runtime:
    settings: Settings
    clock: Clock
    db: Database
    telemetry: Telemetry
    alert_sender: AlertSender
    alerter: Alerter
    # Phase 2. Built here rather than in each entrypoint so the four
    # entrypoints stay thin, and None when an entrypoint asked for no planner
    # because it has no use for one.
    planner: Planner | None = None
    gateway: ModelGateway | None = None
    search: SearchAdapter | None = None
    # Phase 5, ADR 0024. The fallback provider, closed with the rest.
    fallback_search: SearchAdapter | None = None
    # Phase 3, ADR 0011. Built beside the planner and sharing its gateway.
    sessions: SessionEngine | None = None
    calendar: CalendarAdapter | None = None
    memory: MemoryAdapter | None = None
    # Phase 4, ADR 0017. The three owners the router hands events to.
    nudges: Any = None
    replans: Any = None
    verifier: Any = None
    # Phase 5, ADR 0021. The voice stage downloads through its own channel
    # adapter, since the worker otherwise never talks to the channel.
    speech: SpeechToText | None = None
    voice_channel: Any = None
    voice: VoiceStage | None = None
    # Phase 5, ADR 0022. The live settings holder and the settings owner.
    live: LiveSettings | None = None
    settings_owner: SettingsOwner | None = None

    def owners(self) -> dict[str, Any]:
        """Keyword arguments for ``Handler``: the Phase 4 owners and the
        Phase 5 voice stage."""
        return {
            "nudges": self.nudges,
            "replans": self.replans,
            "verifier": self.verifier,
            "voice": self.voice,
            "settings_owner": self.settings_owner,
        }

    async def aclose(self) -> None:
        if self.speech is not None:
            await self.speech.close()
        if self.voice_channel is not None:
            await self.voice_channel.close()
        if self.calendar is not None:
            await self.calendar.close()
        if self.memory is not None:
            await self.memory.close()
        if self.gateway is not None:
            await self.gateway.close()
        if self.search is not None:
            await self.search.close()
        if self.fallback_search is not None:
            await self.fallback_search.close()
        await self.telemetry.close()
        await self.alert_sender.close()
        await self.db.close()


async def build_runtime(
    settings: Settings | None = None, *, connect: bool = True, planner: bool = True
) -> Runtime:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    warn_if_configured(settings.fault_injection)
    if not settings.quiet_hours_enabled:
        # Same reasoning as the fault injection warning above: a debug override
        # nobody should discover by accident, least of all from a user who got
        # a notification at 3am.
        log.critical(
            "QUIET HOURS ARE DISABLED. Outbound messages will send at any hour, "
            "including inside the configured window. Set "
            "WISER_QUIET_HOURS_ENABLED=true for normal operation.",
            extra={
                "suppressed_window": f"{settings.quiet_hours_start} to {settings.quiet_hours_end}"
            },
        )
    clock = build_clock(settings)
    db = build_database(settings)
    if connect:
        await db.connect()
    telemetry = build_telemetry(settings)
    await telemetry.start()
    alert_sender = build_alert_sender(settings)
    alerter = Alerter(alert_sender, telemetry=telemetry, db=db, clock=clock)
    runtime = Runtime(
        settings=settings,
        clock=clock,
        db=db,
        telemetry=telemetry,
        alert_sender=alert_sender,
        alerter=alerter,
    )
    # ADR 0022 decision 1. Before anything reads quiet hours or picks a slot,
    # the settings record replaces the environment values, which only seed it.
    runtime.live = LiveSettings(settings, clock)
    if connect:
        await runtime.live.load(db, alerter=alerter)
    if planner:
        # ADR 0008 can refuse to start here, and ADR 0010's writability check
        # can too. Both are meant to: a production process with no model key,
        # or with an unmounted course volume, must fail at startup rather than
        # at the first course.
        runtime.fallback_search = build_fallback_search(settings)
        runtime.planner, runtime.gateway, runtime.search = build_planner(
            settings,
            db=db,
            clock=clock,
            telemetry=telemetry,
            alerter=alerter,
            fallback_search=runtime.fallback_search,
        )
        runtime.calendar = build_calendar_adapter(settings)
        runtime.memory = build_memory_adapter(settings)
        runtime.sessions = build_session_engine(
            settings,
            db=db,
            clock=clock,
            telemetry=telemetry,
            gateway=runtime.gateway,
            files=runtime.planner.files,
            alerter=alerter,
            calendar=runtime.calendar,
            memory=runtime.memory,
        )
        runtime.nudges, runtime.replans, runtime.verifier = build_phase_four(
            settings,
            db=db,
            clock=clock,
            telemetry=telemetry,
            planner=runtime.planner,
            sessions=runtime.sessions,
            search=runtime.search,
        )
        runtime.speech = build_speech(settings)
        runtime.voice_channel = build_channel(settings)
        runtime.voice = VoiceStage(
            settings=settings,
            db=db,
            channel=runtime.voice_channel,
            speech=runtime.speech,
            gateway=runtime.gateway,
            telemetry=telemetry,
            clock=clock,
            alerter=alerter,
        )
        runtime.settings_owner = SettingsOwner(
            settings=settings,
            live=runtime.live,
            telemetry=telemetry,
            clock=clock,
            calendar=CalendarActions(
                adapter=runtime.calendar,
                db=db,
                telemetry=telemetry,
                alerter=alerter,
                user_id=settings.composio_user_id,
            ),
        )
    return runtime


def run_until_signalled(main: Callable[[Runtime], Awaitable[None]], *, name: str) -> None:
    """Run one module until SIGTERM or SIGINT, then shut down cleanly."""

    async def _run() -> None:
        runtime = await build_runtime()
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, stop.set)

        task = asyncio.create_task(main(runtime), name=name)
        waiter = asyncio.create_task(stop.wait(), name=f"{name}-stop")
        try:
            await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiter.cancel()
            if not task.done():
                task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            await runtime.aclose()
            # Not "module": logging reserves that attribute name on a
            # LogRecord and raises KeyError if an extra tries to take it.
            log.info("shut down", extra={"service": name})

    asyncio.run(_run())
