"""API entrypoint: the webhook receiver, the health view, and the watchdog.

Ingestion lives here in both transport modes, which is the point of M1: the
transport is a shim, and everything below it is one code path.

Transport switching is handled on startup rather than left to the operator,
because the edge case list is explicit that the two must never run at once.
Polling mode deletes the webhook **without** dropping pending updates, so
switching to polling is also the first half of the S5 drain rather than a way
to lose a backlog.
"""

from __future__ import annotations

import asyncio
import contextlib

import uvicorn

from wiser.api.app import create_app
from wiser.api.dashboard import build_dashboard_router
from wiser.api.watchdog import Watchdog
from wiser.config import TransportMode
from wiser.factories import build_channel
from wiser.ingest import Ingestor
from wiser.logging import get_logger
from wiser.runtime import Runtime, run_until_signalled
from wiser.settings_record import record_single_process
from wiser.transport.polling import PollingTransport
from wiser.transport.switch import configure_transport

log = get_logger(__name__)


async def main(runtime: Runtime) -> None:
    settings = runtime.settings
    # DA-AC-12. The API alone holds its own settings holder, which does not
    # see changes a worker in another process applies; production runs
    # wiser.run instead.
    record_single_process("api")
    adapter = build_channel(settings)
    ingestor = Ingestor(
        runtime.db,
        settings=settings,
        clock=runtime.clock,
        telemetry=runtime.telemetry,
    )
    watchdog = Watchdog(runtime.db, settings=settings, clock=runtime.clock, alerter=runtime.alerter)

    await configure_transport(adapter, settings)

    tasks: list[asyncio.Task[None]] = [asyncio.create_task(watchdog.run_forever(), name="watchdog")]
    if settings.transport_mode == TransportMode.POLLING:
        polling = PollingTransport(
            adapter,
            db=runtime.db,
            ingestor=ingestor,
            settings=settings,
            clock=runtime.clock,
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
    try:
        await server.serve()
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await adapter.close()


if __name__ == "__main__":
    run_until_signalled(main, name="api")
