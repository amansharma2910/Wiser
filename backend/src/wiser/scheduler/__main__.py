"""Scheduler entrypoint."""

from __future__ import annotations

from wiser.factories import build_channel
from wiser.runtime import Runtime, run_until_signalled
from wiser.scheduler.service import Scheduler


async def main(runtime: Runtime) -> None:
    adapter = build_channel(runtime.settings)
    try:
        scheduler = Scheduler(
            runtime.db,
            settings=runtime.settings,
            clock=runtime.clock,
            telemetry=runtime.telemetry,
            adapter=adapter,
            alerter=runtime.alerter,
        )
        await scheduler.run_forever()
    finally:
        await adapter.close()


if __name__ == "__main__":
    run_until_signalled(main, name="scheduler")
