"""The composition root for the single-process deployment (ADR 0002).

Three Compose services, one application process: this module runs the API,
scheduler, worker and sender together as concurrent asyncio tasks.

It is the only module permitted to import all four, and nothing imports it.
That asymmetry is what keeps the independence contract in pyproject.toml
satisfiable while still shipping one container. Splitting into separate
containers later is a Compose change plus four entrypoints that already
exist, not a rewrite.

Timer accuracy depends on code discipline here rather than on process
isolation, which is why every client in the process is async and why the
watchdog is not optional.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal

import uvicorn

from wiser.api.app import create_app
from wiser.api.dashboard import build_dashboard_router
from wiser.api.watchdog import Watchdog
from wiser.config import TransportMode
from wiser.factories import build_channel
from wiser.ingest import Ingestor
from wiser.logging import get_logger
from wiser.runtime import build_runtime
from wiser.scheduler.service import Scheduler
from wiser.sender.service import Sender
from wiser.settings_record import record_single_process
from wiser.transport.polling import PollingTransport
from wiser.transport.switch import configure_transport
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

log = get_logger(__name__)


async def amain() -> None:
    runtime = await build_runtime()
    record_single_process("run")
    settings = runtime.settings
    adapter = build_channel(settings)

    ingestor = Ingestor(
        runtime.db, settings=settings, clock=runtime.clock, telemetry=runtime.telemetry
    )
    watchdog = Watchdog(runtime.db, settings=settings, clock=runtime.clock, alerter=runtime.alerter)
    worker = Worker(
        runtime.db,
        settings=settings,
        clock=runtime.clock,
        telemetry=runtime.telemetry,
        alerter=runtime.alerter,
        # The composition root injects the planner, which is what keeps the
        # worker free of every vendor the planner reaches for.
        handler=Handler(runtime.planner, runtime.sessions, **runtime.owners()).handle,
    )
    sender = Sender(
        runtime.db,
        adapter,
        settings=settings,
        clock=runtime.clock,
        telemetry=runtime.telemetry,
        alerter=runtime.alerter,
    )
    scheduler = Scheduler(
        runtime.db,
        settings=settings,
        clock=runtime.clock,
        telemetry=runtime.telemetry,
        adapter=adapter,
        alerter=runtime.alerter,
    )

    await configure_transport(adapter, settings)

    tasks: list[asyncio.Task[None]] = [
        asyncio.create_task(watchdog.run_forever(), name="watchdog"),
        asyncio.create_task(scheduler.run_forever(), name="scheduler"),
        asyncio.create_task(worker.run_forever(), name="worker"),
        asyncio.create_task(sender.run_forever(), name="sender"),
    ]
    polling: PollingTransport | None = None
    if settings.transport_mode == TransportMode.POLLING:
        polling = PollingTransport(
            adapter, db=runtime.db, ingestor=ingestor, settings=settings, clock=runtime.clock
        )
        tasks.append(asyncio.create_task(polling.run_forever(), name="polling"))

    app = create_app(
        db=runtime.db,
        settings=settings,
        clock=runtime.clock,
        ingestor=ingestor,
        adapter=adapter,
        watchdog=watchdog,
        alerter=runtime.alerter,
        gateway=runtime.gateway,
        dashboard=build_dashboard_router(
            settings,
            db=runtime.db,
            clock=runtime.clock,
            telemetry=runtime.telemetry,
            watchdog=watchdog,
        ),
    )
    config = uvicorn.Config(
        app, host=settings.api_host, port=settings.api_port, log_config=None, access_log=False
    )
    server = uvicorn.Server(config)
    server_task = asyncio.create_task(server.serve(), name="api")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    log.info(
        "wiser started",
        extra={
            "transport": str(settings.transport_mode),
            "timezone": settings.timezone,
            "model": settings.model_default,
            "course_files": str(settings.course_files_dir),
            "quiet_hours": (
                f"{settings.quiet_hours_start} to {settings.quiet_hours_end}"
                if settings.quiet_hours_enabled
                else "disabled"
            ),
        },
    )

    stop_task = asyncio.create_task(stop.wait(), name="stop")
    try:
        await asyncio.wait({*tasks, server_task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        log.info("shutting down")
        stop_task.cancel()
        worker.stop()
        sender.stop()
        scheduler.stop()
        watchdog.stop()
        if polling is not None:
            polling.stop()
        server.should_exit = True
        for task in (*tasks, server_task):
            task.cancel()
        for task in (*tasks, server_task):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await adapter.close()
        await runtime.aclose()


def main() -> None:
    asyncio.run(amain())


if __name__ == "__main__":
    main()
