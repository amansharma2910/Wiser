"""Telegram Bot API adapter (ADR 0005).

The only module in the system that knows what a Telegram update looks like.
Everything it returns is a wiser.models type.

Two Bot API facts shape this file and are worth restating where they bite:

* There is no method for a bot to read back its own sent messages, so an
  ambiguous send cannot be resolved here. The policy lives in the sender.
* getUpdates and a registered webhook are mutually exclusive. Calling
  getUpdates while a webhook is set returns 409, which is raised as
  ChannelConflictError rather than retried.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx

from wiser.channels.base import (
    ChannelAuthError,
    ChannelConflictError,
    ChannelError,
    ChannelTransientError,
    VoiceUnavailable,
)
from wiser.logging import get_logger
from wiser.models import (
    ChannelIdentity,
    EventKind,
    NormalisedUpdate,
    OutboundMessage,
    SendResult,
    TransportHealth,
)

log = get_logger(__name__)

# The Bot API rejects a sendMessage body longer than this. The edge case in QA
# section 12.4 is explicit that inbound text is stored in full and truncation
# happens at send time, so this is the only place it may happen.
MAX_MESSAGE_LENGTH = 4096
_TRUNCATION_MARKER = "..."


class TelegramAdapter:
    name = "telegram"

    def __init__(
        self,
        token: str,
        *,
        api_base: str = "https://api.telegram.org",
        client: httpx.AsyncClient | None = None,
        timeout: float = 30.0,
    ) -> None:
        if not token:
            raise ValueError("a Telegram bot token is required")
        self._token = token
        self._base = f"{api_base.rstrip('/')}/bot{token}"
        # ADR 0021 decision 1. Holds the token, so it is never logged and no
        # exception raised from here quotes it.
        self._file_base = f"{api_base.rstrip('/')}/file/bot{token}"
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout)

    # ------------------------------------------------------------- plumbing

    async def _call(
        self,
        method: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> Any:
        url = f"{self._base}/{method}"
        try:
            response = await self._client.post(url, json=payload or {}, timeout=timeout)
        except httpx.TimeoutException as exc:
            raise ChannelTransientError(f"{method} timed out") from exc
        except httpx.HTTPError as exc:
            raise ChannelTransientError(f"{method} failed: {type(exc).__name__}") from exc

        if response.status_code == 401:
            raise ChannelAuthError("bot token rejected (401). A new token must be issued.")
        if response.status_code == 409:
            raise ChannelConflictError(
                "both transports appear active (409). Drain one before enabling the other."
            )
        if response.status_code == 429 or 500 <= response.status_code < 600:
            raise ChannelTransientError(f"{method} returned {response.status_code}")
        try:
            body = response.json()
        except ValueError as exc:
            raise ChannelError(f"{method} returned a non-JSON body") from exc
        if not body.get("ok", False):
            description = str(body.get("description", "unknown error"))
            if body.get("error_code") == 401:
                raise ChannelAuthError(description)
            if body.get("error_code") == 409:
                raise ChannelConflictError(description)
            raise ChannelError(f"{method} failed: {description}")
        return body.get("result")

    # ------------------------------------------------------------- outbound

    async def send(self, message: OutboundMessage) -> SendResult:
        body = message.body
        if len(body) > MAX_MESSAGE_LENGTH:
            body = body[: MAX_MESSAGE_LENGTH - len(_TRUNCATION_MARKER)] + _TRUNCATION_MARKER
        result = await self._call(
            "sendMessage",
            {"chat_id": message.target, "text": body, "disable_notification": False},
        )
        if not isinstance(result, dict) or "message_id" not in result:
            # Contract test 23: an unexpected shape fails loudly.
            raise ChannelError("sendMessage returned no message_id")
        return SendResult(provider_message_id=str(result["message_id"]))

    async def download_voice(self, file_id: str) -> bytes:
        """ADR 0021 decision 1: getFile, then fetch the file path.

        A refused getFile (an expired or unknown file_id) and a missing file
        both raise VoiceUnavailable. Errors name the exception class only,
        because the file address carries the bot token.
        """
        try:
            result = await self._call("getFile", {"file_id": file_id})
        except (ChannelTransientError, ChannelAuthError):
            raise
        except ChannelError as exc:
            raise VoiceUnavailable("the voice file is no longer available") from exc
        path = result.get("file_path") if isinstance(result, dict) else None
        if not isinstance(path, str) or not path:
            raise VoiceUnavailable("the voice file has no path")
        try:
            response = await self._client.get(f"{self._file_base}/{path}")
        except httpx.TimeoutException:
            # from None: the chained httpx error would quote the URL, token
            # and all, in any traceback that reached a log.
            raise ChannelTransientError("voice download timed out") from None
        except httpx.HTTPError as exc:
            raise ChannelTransientError(f"voice download failed: {type(exc).__name__}") from None
        if response.status_code in (400, 404):
            raise VoiceUnavailable("the voice file is no longer available")
        if response.status_code == 429 or 500 <= response.status_code < 600:
            raise ChannelTransientError(f"voice download returned {response.status_code}")
        if response.status_code >= 400:
            raise ChannelError(f"voice download returned {response.status_code}")
        return response.content

    # -------------------------------------------------------------- inbound

    def normalise(self, raw: dict[str, Any]) -> NormalisedUpdate | None:
        if not isinstance(raw, dict) or "update_id" not in raw:
            return None
        try:
            update_id = int(raw["update_id"])
        except (TypeError, ValueError):
            return None

        message = (
            raw.get("message")
            or raw.get("edited_message")
            or raw.get("channel_post")
            or raw.get("edited_channel_post")
        )
        if not isinstance(message, dict):
            # Callback queries, inline queries and the rest. Phase 1 has no
            # use for them, but the update still has to be acknowledged.
            return NormalisedUpdate(
                update_id=update_id,
                chat_id=None,
                sender_id=None,
                kind=EventKind.UNSUPPORTED,
                raw=raw,
            )

        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        sent_at = None
        if isinstance(message.get("date"), int):
            sent_at = datetime.fromtimestamp(message["date"], UTC)

        kind = EventKind.UNSUPPORTED
        text: str | None = None
        voice_file_id: str | None = None
        voice_duration: int | None = None
        if isinstance(message.get("text"), str):
            kind = EventKind.TEXT
            text = message["text"]
        elif isinstance(message.get("voice"), dict):
            # S1. The file_id is persisted at ingest and transcribed by the
            # worker's voice stage (ADR 0021).
            kind = EventKind.VOICE
            voice_file_id = message["voice"].get("file_id")
            duration = message["voice"].get("duration")
            voice_duration = duration if isinstance(duration, int) else None

        return NormalisedUpdate(
            update_id=update_id,
            chat_id=chat.get("id"),
            sender_id=sender.get("id"),
            kind=kind,
            text=text,
            voice_file_id=voice_file_id,
            sent_at=sent_at,
            raw=raw,
            voice_duration_secs=voice_duration,
        )

    async def fetch_updates(self, *, offset: int | None, timeout: int) -> list[NormalisedUpdate]:
        payload: dict[str, Any] = {"timeout": timeout}
        if offset is not None:
            payload["offset"] = offset
        result = await self._call("getUpdates", payload, timeout=timeout + 10)
        if not isinstance(result, list):
            raise ChannelError("getUpdates returned a non-list result")
        updates: list[NormalisedUpdate] = []
        for raw in result:
            normalised = self.normalise(raw)
            if normalised is None:
                log.warning("getUpdates returned an unparseable element")
                continue
            updates.append(normalised)
        return updates

    # ------------------------------------------------------------ transport

    async def set_webhook(self, url: str, *, secret_token: str | None = None) -> None:
        payload: dict[str, Any] = {"url": url, "max_connections": 10}
        if secret_token:
            payload["secret_token"] = secret_token
        await self._call("setWebhook", payload)

    async def delete_webhook(self, *, drop_pending_updates: bool = False) -> None:
        # S5 depends on this defaulting to False. Passing True silently
        # discards the backlog the drain exists to recover.
        await self._call("deleteWebhook", {"drop_pending_updates": drop_pending_updates})

    async def transport_health(self) -> TransportHealth:
        result = await self._call("getWebhookInfo")
        if not isinstance(result, dict):
            raise ChannelError("getWebhookInfo returned a non-object result")
        if "pending_update_count" not in result:
            raise ChannelError("getWebhookInfo is missing pending_update_count")
        url = result.get("url") or ""
        pending = int(result.get("pending_update_count", 0))
        last_error_at = None
        if isinstance(result.get("last_error_date"), int):
            last_error_at = datetime.fromtimestamp(result["last_error_date"], UTC)
        return TransportHealth(
            healthy=bool(url) and pending == 0 and last_error_at is None,
            url_configured=bool(url),
            pending_count=pending,
            last_error_at=last_error_at,
            last_error_message=result.get("last_error_message"),
        )

    async def identity(self) -> ChannelIdentity:
        result = await self._call("getMe")
        if not isinstance(result, dict) or "id" not in result:
            raise ChannelError("getMe returned no id")
        return ChannelIdentity(
            id=str(result["id"]),
            username=result.get("username"),
            display_name=result.get("first_name"),
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
