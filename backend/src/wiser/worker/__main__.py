"""Worker entrypoint. One of the four independent entrypoints ADR 0002 requires."""

from __future__ import annotations

from wiser.runtime import Runtime, run_until_signalled
from wiser.worker.handler import Handler
from wiser.worker.service import Worker


async def main(runtime: Runtime) -> None:
    worker = Worker(
        runtime.db,
        settings=runtime.settings,
        clock=runtime.clock,
        telemetry=runtime.telemetry,
        alerter=runtime.alerter,
        handler=Handler(runtime.planner, runtime.sessions, **runtime.owners()).handle,
    )
    await worker.run_forever()


if __name__ == "__main__":
    run_until_signalled(main, name="worker")
