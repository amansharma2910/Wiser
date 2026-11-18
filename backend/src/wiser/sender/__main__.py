"""Outbox sender entrypoint."""

from __future__ import annotations

from wiser.factories import build_channel
from wiser.runtime import Runtime, run_until_signalled
from wiser.sender.service import Sender


async def main(runtime: Runtime) -> None:
    adapter = build_channel(runtime.settings)
    try:
        sender = Sender(
            runtime.db,
            adapter,
            settings=runtime.settings,
            clock=runtime.clock,
            telemetry=runtime.telemetry,
            alerter=runtime.alerter,
        )
        await sender.run_forever()
    finally:
        await adapter.close()


if __name__ == "__main__":
    run_until_signalled(main, name="sender")
