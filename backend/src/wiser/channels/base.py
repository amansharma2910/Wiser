"""The channel adapter interface.

M13 requires that the worker, sender and scheduler never see a Telegram type.
Everything they need is expressed here in neutral terms, including transport
health: on Telegram that is getWebhookInfo, but the scheduler only ever sees a
``TransportHealth``.

Adding WhatsApp later means writing one more implementation of this protocol,
which is the whole reason the abstraction exists.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from wiser.models import (
    ChannelIdentity,
    NormalisedUpdate,
    OutboundMessage,
    SendResult,
    TransportHealth,
)


class ChannelError(Exception):
    """Any channel failure."""


class ChannelTransientError(ChannelError):
    """Worth retrying: a timeout, a 5XX, a rate limit."""


class ChannelAuthError(ChannelError):
    """The credential is wrong or revoked. Retrying cannot help."""


class ChannelConflictError(ChannelError):
    """Both transports are active at once. Telegram returns 409 for this."""


class VoiceUnavailable(ChannelError):
    """ADR 0021 decision 1. The voice file can no longer be fetched, usually
    because its file_id expired. The learner is asked to send it again."""


@runtime_checkable
class ChannelAdapter(Protocol):
    name: str

    async def send(self, message: OutboundMessage) -> SendResult:
        """Deliver one message. Raises a ChannelError subclass on failure."""
        ...

    def normalise(self, raw: dict[str, Any]) -> NormalisedUpdate | None:
        """Turn one raw inbound update into the internal shape.

        Returns None when the payload is not an update at all. Both transports
        call this, which is what makes M19 hold by construction.
        """
        ...

    async def fetch_updates(self, *, offset: int | None, timeout: int) -> list[NormalisedUpdate]:
        """Long poll for updates. Polling transport only."""
        ...

    async def set_webhook(self, url: str, *, secret_token: str | None = None) -> None: ...

    async def delete_webhook(self, *, drop_pending_updates: bool = False) -> None: ...

    async def transport_health(self) -> TransportHealth:
        """M14. Inbound transport health in channel neutral terms."""
        ...

    async def identity(self) -> ChannelIdentity:
        """Who we are on this channel. Validates the credential as a side effect."""
        ...

    async def download_voice(self, file_id: str) -> bytes:
        """ADR 0021 decision 1. The audio of one voice message.

        Raises VoiceUnavailable when the file is gone, or another ChannelError
        subclass. The file address can carry a credential and is never logged.
        """
        ...

    async def close(self) -> None: ...
