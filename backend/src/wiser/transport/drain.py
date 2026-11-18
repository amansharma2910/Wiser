"""The webhook drain procedure (S5).

This is the recovery path a webhook-only system does not have, and it is the
operational justification for implementing both transports at all (ADR 0005).

The sequence is fixed and the order matters:

1. getWebhookInfo, to confirm a backlog exists and record its size.
2. deleteWebhook **without** drop_pending_updates. Passing that flag discards
   exactly the updates this procedure exists to recover.
3. Drain through getUpdates until it comes back empty.
4. setWebhook, to resume normal operation.

Updates are retained by Telegram for 24 hours. Past that they are genuinely
gone, which is why the health check alerts on a rising pending count rather
than waiting for someone to notice.
"""

from __future__ import annotations

from dataclasses import dataclass

from wiser.channels.base import ChannelAdapter
from wiser.logging import get_logger
from wiser.models import IngestOutcome
from wiser.telemetry.base import Event, Telemetry
from wiser.transport.polling import PollingTransport

log = get_logger(__name__)


@dataclass
class DrainReport:
    pending_before: int
    drained: int
    accepted: int
    duplicates: int
    rejected: int
    webhook_restored: bool


class WebhookDrain:
    def __init__(
        self,
        adapter: ChannelAdapter,
        *,
        polling: PollingTransport,
        telemetry: Telemetry,
    ) -> None:
        self._adapter = adapter
        self._polling = polling
        self._telemetry = telemetry

    async def run(
        self,
        *,
        webhook_url: str | None = None,
        secret_token: str | None = None,
        trigger: str = "manual",
        max_cycles: int = 100,
    ) -> DrainReport:
        health = await self._adapter.transport_health()
        pending_before = health.pending_count
        log.info("webhook drain starting", extra={"pending_before": pending_before})

        await self._adapter.delete_webhook(drop_pending_updates=False)

        drained = accepted = duplicates = rejected = 0
        for _ in range(max_cycles):
            results = await self._polling.poll_once(timeout=0)
            if not results:
                break
            drained += len(results)
            accepted += sum(1 for r in results if r.outcome is IngestOutcome.ACCEPTED)
            duplicates += sum(1 for r in results if r.outcome is IngestOutcome.DUPLICATE)
            rejected += sum(1 for r in results if r.outcome is IngestOutcome.REJECTED)

        restored = False
        if webhook_url:
            await self._adapter.set_webhook(webhook_url, secret_token=secret_token)
            restored = True

        self._telemetry.emit(
            Event.WEBHOOK_DRAIN_RUN,
            {
                "pending_count_before": pending_before,
                "drained_count": drained,
                "trigger": trigger,
            },
        )
        log.info(
            "webhook drain complete",
            extra={
                "pending_before": pending_before,
                "drained": drained,
                "accepted": accepted,
                "duplicates": duplicates,
                "rejected": rejected,
                "webhook_restored": restored,
            },
        )
        return DrainReport(
            pending_before=pending_before,
            drained=drained,
            accepted=accepted,
            duplicates=duplicates,
            rejected=rejected,
            webhook_restored=restored,
        )
