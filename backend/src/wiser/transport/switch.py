"""Transport switching.

The edge case list is unambiguous: setWebhook disables getUpdates and vice
versa, and Telegram returns 409 if both are attempted. The switch must drain
cleanly in one direction before enabling the other, and the two must never run
at once.

Doing this on startup rather than by operator discipline is deliberate. The
failure it prevents is a 409 loop that looks like an outage.
"""

from __future__ import annotations

from wiser.channels.base import ChannelAdapter, ChannelError
from wiser.config import Settings, TransportMode
from wiser.logging import get_logger

log = get_logger(__name__)


async def configure_transport(adapter: ChannelAdapter, settings: Settings) -> None:
    try:
        if settings.transport_mode == TransportMode.POLLING:
            # Never with drop_pending_updates. That flag discards exactly the
            # backlog the S5 drain exists to recover, so switching to polling
            # is also the first half of the drain rather than a way to lose a
            # queue of updates.
            await adapter.delete_webhook(drop_pending_updates=False)
            log.info("transport set to polling; any registered webhook was removed")
        elif settings.webhook_url:
            await adapter.set_webhook(
                settings.webhook_url, secret_token=settings.webhook_secret_token or None
            )
            log.info("transport set to webhook", extra={"url": settings.webhook_url})
        else:
            log.error("webhook mode selected but no webhook URL is configured")
    except ChannelError as exc:
        log.error("could not configure the transport", extra={"error_class": type(exc).__name__})
