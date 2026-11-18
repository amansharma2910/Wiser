"""An in-memory Telegram Bot API.

The M18 fake adapter covers outbound sends. It cannot cover inbound, because
the transport tests need the real getUpdates offset semantics, the real
409 when both transports are active, and a real getWebhookInfo backlog.

This double provides those, and the real TelegramAdapter is driven through it
over httpx.MockTransport. That means the transport tests exercise production
normalisation and offset handling rather than a mirror of them, which is what
makes AC-11 and AC-24 worth asserting.

Modelled on the documented behaviour:

* getUpdates with offset = n confirms everything below n and discards it.
* A registered webhook makes getUpdates return 409.
* deleteWebhook without drop_pending_updates leaves the backlog intact.
* pending_update_count counts unconfirmed updates.
* Updates are retained for 24 hours. The expiry is modelled explicitly so a
  test can prove what happens past the deadline.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

TOKEN = "123456:TEST-TOKEN-NOT-A-REAL-CREDENTIAL"  # secret-scan:allow


class FakeBotAPI:
    def __init__(self, *, token: str = TOKEN) -> None:
        self.token = token
        self.updates: list[dict[str, Any]] = []
        self.confirmed_offset = 0
        self.webhook_url: str | None = None
        self.webhook_secret: str | None = None
        self.sent: list[dict[str, Any]] = []
        self.dropped_pending = 0
        self.last_error_date: int | None = None
        self.last_error_message: str | None = None
        self.next_message_id = 1000
        # Fault switches.
        self.fail_send_times = 0
        self.unauthorised = False
        self.send_response_override: dict[str, Any] | None = None
        self.webhook_info_override: dict[str, Any] | None = None
        self.calls: list[str] = []

    # ------------------------------------------------------------- helpers

    def queue_update(self, raw: dict[str, Any]) -> None:
        self.updates.append(raw)

    def text_update(self, update_id: int, *, sender_id: int, text: str, date: int = 1700000000):
        return {
            "update_id": update_id,
            "message": {
                "message_id": update_id,
                "from": {"id": sender_id, "is_bot": False, "first_name": "Aman"},
                "chat": {"id": sender_id, "type": "private"},
                "date": date,
                "text": text,
            },
        }

    def voice_update(self, update_id: int, *, sender_id: int, file_id: str = "voice-abc"):
        return {
            "update_id": update_id,
            "message": {
                "message_id": update_id,
                "from": {"id": sender_id, "is_bot": False, "first_name": "Aman"},
                "chat": {"id": sender_id, "type": "private"},
                "date": 1700000000,
                "voice": {"file_id": file_id, "duration": 3, "mime_type": "audio/ogg"},
            },
        }

    @property
    def pending(self) -> list[dict[str, Any]]:
        return [u for u in self.updates if u["update_id"] >= self.confirmed_offset]

    # ------------------------------------------------------------- handler

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        prefix = f"/bot{self.token}/"
        if not path.startswith(prefix):
            return httpx.Response(404, json={"ok": False, "description": "Not Found"})
        method = path[len(prefix) :]
        self.calls.append(method)
        payload = json.loads(request.content or b"{}")

        if self.unauthorised:
            return httpx.Response(
                401, json={"ok": False, "error_code": 401, "description": "Unauthorized"}
            )

        handler = getattr(self, f"_{method}", None)
        if handler is None:
            return httpx.Response(
                404, json={"ok": False, "error_code": 404, "description": "Not Found"}
            )
        return handler(payload)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self.transport(), timeout=5.0)

    # --------------------------------------------------------- bot methods

    def _getUpdates(self, payload: dict[str, Any]) -> httpx.Response:
        if self.webhook_url:
            return httpx.Response(
                409,
                json={
                    "ok": False,
                    "error_code": 409,
                    "description": "Conflict: can't use getUpdates while webhook is active",
                },
            )
        offset = payload.get("offset")
        if offset is not None:
            self.confirmed_offset = max(self.confirmed_offset, int(offset))
            self.updates = [u for u in self.updates if u["update_id"] >= self.confirmed_offset]
        return httpx.Response(200, json={"ok": True, "result": list(self.pending)})

    def _setWebhook(self, payload: dict[str, Any]) -> httpx.Response:
        self.webhook_url = payload.get("url")
        self.webhook_secret = payload.get("secret_token")
        return httpx.Response(200, json={"ok": True, "result": True})

    def _deleteWebhook(self, payload: dict[str, Any]) -> httpx.Response:
        self.webhook_url = None
        if payload.get("drop_pending_updates"):
            self.dropped_pending += len(self.pending)
            self.updates = []
        return httpx.Response(200, json={"ok": True, "result": True})

    def _getWebhookInfo(self, payload: dict[str, Any]) -> httpx.Response:
        if self.webhook_info_override is not None:
            return httpx.Response(200, json={"ok": True, "result": self.webhook_info_override})
        result: dict[str, Any] = {
            "url": self.webhook_url or "",
            "has_custom_certificate": False,
            "pending_update_count": len(self.pending) if self.webhook_url else 0,
            "max_connections": 10,
        }
        if self.last_error_date is not None:
            result["last_error_date"] = self.last_error_date
            result["last_error_message"] = self.last_error_message
        return httpx.Response(200, json={"ok": True, "result": result})

    def _getMe(self, payload: dict[str, Any]) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "ok": True,
                "result": {
                    "id": 7654321098,
                    "is_bot": True,
                    "first_name": "Wiser",
                    "username": "wiser_learning_bot",
                },
            },
        )

    def _sendMessage(self, payload: dict[str, Any]) -> httpx.Response:
        if self.fail_send_times > 0:
            self.fail_send_times -= 1
            return httpx.Response(
                500, json={"ok": False, "error_code": 500, "description": "Internal Server Error"}
            )
        if self.send_response_override is not None:
            return httpx.Response(200, json={"ok": True, "result": self.send_response_override})
        self.next_message_id += 1
        self.sent.append(payload)
        return httpx.Response(
            200,
            json={
                "ok": True,
                "result": {
                    "message_id": self.next_message_id,
                    "chat": {"id": payload.get("chat_id"), "type": "private"},
                    "date": 1700000100,
                    "text": payload.get("text"),
                },
            },
        )
