"""PostHog Cloud emission (ADR 0004).

The capture endpoint is documented at https://posthog.com/docs/api/capture:
POST {host}/i/v0/e/ with api_key, event, distinct_id and properties.

Emission is queued, never awaited by the caller. A full queue drops the event
and logs it, because losing an analytics event is always preferable to
delaying a message. ADR 0004 is explicit that a PostHog outage must have
exactly zero effect on delivery.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime
from typing import Any

import httpx

from wiser.logging import get_logger
from wiser.telemetry.base import Event, scrub

log = get_logger(__name__)


class PostHogTelemetry:
    def __init__(
        self,
        api_key: str,
        *,
        host: str = "https://us.i.posthog.com",
        distinct_id: str = "wiser-backbone",
        client: httpx.AsyncClient | None = None,
        queue_size: int = 1000,
    ) -> None:
        self._api_key = api_key
        self._url = f"{host.rstrip('/')}/i/v0/e/"
        self._distinct_id = distinct_id
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=10.0)
        self._queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=queue_size)
        self._task: asyncio.Task[None] | None = None
        self.dropped = 0

    def emit(self, event: Event, properties: dict[str, Any] | None = None) -> None:
        payload = {
            "api_key": self._api_key,
            "event": str(event),
            "distinct_id": self._distinct_id,
            "properties": scrub(properties),
            "timestamp": datetime.now(UTC).isoformat(),
        }
        try:
            self._queue.put_nowait(payload)
        except asyncio.QueueFull:
            self.dropped += 1
            log.warning("telemetry queue full, dropping event", extra={"event": str(event)})

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._drain(), name="telemetry-drain")

    async def _drain(self) -> None:
        while True:
            payload = await self._queue.get()
            try:
                await self._client.post(self._url, json=payload)
            except Exception as exc:  # noqa: BLE001  emission is best effort
                log.warning(
                    "telemetry emit failed",
                    extra={"error_class": type(exc).__name__, "event": payload.get("event")},
                )
            finally:
                self._queue.task_done()

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self._owns_client:
            await self._client.aclose()
