"""The fake channel adapter (M18).

Promoted to a Must in plan v3 because every automated test depends on it.
It implements the same protocol as the Telegram adapter and records what it
was asked to send, so the whole loop runs without touching the Bot API.

It can simulate three outcomes, which is the list M18 requires:

* success, the default;
* failure, transient or permanent, for the retry and dead letter paths;
* the ambiguous case, where the send genuinely lands but the caller never
  learns that. That case raises SimulatedProcessDeath, which derives from
  BaseException so ordinary error handling does not catch it. That is the
  point: the sender is not supposed to handle it, it is supposed to die and
  leave a row in ``sending`` for the recovery path to find.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from wiser.channels.base import ChannelAuthError, ChannelError, ChannelTransientError
from wiser.models import (
    ChannelIdentity,
    EventKind,
    NormalisedUpdate,
    OutboundMessage,
    SendResult,
    TransportHealth,
)


class SimulatedProcessDeath(BaseException):
    """Stands in for the process dying inside the send window."""


class FakeChannelAdapter:
    name = "fake"

    def __init__(self) -> None:
        self.sent: list[OutboundMessage] = []
        self.send_calls: int = 0
        self._message_id = 0

        # Fault configuration.
        self.fail_next: int = 0
        self.fail_forever: bool = False
        self.fail_with: type[Exception] = ChannelTransientError
        self.ambiguous_next: int = 0
        self.closed: bool = False

        # Inbound simulation.
        self.pending_updates: list[NormalisedUpdate] = []
        self.fetch_calls: list[int | None] = []
        self.webhook_url: str | None = None
        self.dropped_updates: int = 0
        self.health = TransportHealth(healthy=True, url_configured=False)

        # Voice downloads (ADR 0021). Each call pops a scripted error, if any.
        self.voice_audio: bytes = b"fake-ogg-audio"
        self.voice_errors: list[ChannelError] = []
        self.voice_downloads: list[str] = []

    # ------------------------------------------------------------- outbound

    async def send(self, message: OutboundMessage) -> SendResult:
        self.send_calls += 1

        if self.ambiguous_next > 0:
            self.ambiguous_next -= 1
            # The message lands. The caller never finds out.
            self._message_id += 1
            self.sent.append(message)
            raise SimulatedProcessDeath("process died after the send landed")

        if self.fail_forever or self.fail_next > 0:
            if not self.fail_forever:
                self.fail_next -= 1
            raise self.fail_with(f"simulated {self.fail_with.__name__}")

        self._message_id += 1
        self.sent.append(message)
        return SendResult(provider_message_id=f"fake-{self._message_id}")

    # -------------------------------------------------------------- inbound

    def normalise(self, raw: dict[str, Any]) -> NormalisedUpdate | None:
        """Mirrors the Telegram adapter closely enough for the loop to run.

        The contract tests in tests/contract exist precisely because this is a
        mirror and not the real thing.
        """
        if not isinstance(raw, dict) or "update_id" not in raw:
            return None
        message = raw.get("message") or {}
        kind = EventKind.UNSUPPORTED
        text = None
        voice_file_id = None
        voice_duration = None
        if isinstance(message.get("text"), str):
            kind = EventKind.TEXT
            text = message["text"]
        elif isinstance(message.get("voice"), dict):
            kind = EventKind.VOICE
            voice_file_id = message["voice"].get("file_id")
            duration = message["voice"].get("duration")
            voice_duration = duration if isinstance(duration, int) else None
        return NormalisedUpdate(
            update_id=int(raw["update_id"]),
            chat_id=(message.get("chat") or {}).get("id"),
            sender_id=(message.get("from") or {}).get("id"),
            kind=kind,
            text=text,
            voice_file_id=voice_file_id,
            raw=raw,
            voice_duration_secs=voice_duration,
        )

    async def download_voice(self, file_id: str) -> bytes:
        self.voice_downloads.append(file_id)
        if self.voice_errors:
            raise self.voice_errors.pop(0)
        return self.voice_audio

    async def fetch_updates(self, *, offset: int | None, timeout: int) -> list[NormalisedUpdate]:
        self.fetch_calls.append(offset)
        if offset is not None:
            # getUpdates offset semantics: confirming an offset discards
            # everything below it.
            self.pending_updates = [u for u in self.pending_updates if u.update_id >= offset]
        return list(self.pending_updates)

    def queue_update(self, update: NormalisedUpdate) -> None:
        self.pending_updates.append(update)

    # ------------------------------------------------------------ transport

    async def set_webhook(self, url: str, *, secret_token: str | None = None) -> None:
        self.webhook_url = url
        self.health = TransportHealth(healthy=True, url_configured=True)

    async def delete_webhook(self, *, drop_pending_updates: bool = False) -> None:
        self.webhook_url = None
        if drop_pending_updates:
            self.dropped_updates += len(self.pending_updates)
            self.pending_updates.clear()
        self.health = TransportHealth(healthy=True, url_configured=False)

    async def transport_health(self) -> TransportHealth:
        return self.health

    def set_health(
        self,
        *,
        healthy: bool = True,
        url_configured: bool = True,
        pending_count: int = 0,
        last_error_at: datetime | None = None,
        last_error_message: str | None = None,
    ) -> None:
        self.health = TransportHealth(
            healthy=healthy,
            url_configured=url_configured,
            pending_count=pending_count,
            last_error_at=last_error_at,
            last_error_message=last_error_message,
        )

    async def identity(self) -> ChannelIdentity:
        return ChannelIdentity(id="0", username="fake_bot", display_name="Fake")

    async def close(self) -> None:
        self.closed = True

    # --------------------------------------------------------------- helpers

    def fail_permanently(self) -> None:
        self.fail_forever = True
        self.fail_with = ChannelAuthError

    def reset(self) -> None:
        self.sent.clear()
        self.send_calls = 0
        self.fail_next = 0
        self.fail_forever = False
        self.ambiguous_next = 0
