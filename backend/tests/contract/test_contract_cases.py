"""Automated test cases 20 to 23: contract tests against recorded Bot API
responses.

QA section 12.2 is blunt about why these exist: "A test that passes because
the fake adapter behaves differently from the real Bot API is a failed test."
Everything else in the suite runs against a fake. These run the production
adapter against responses recorded from the documented API shapes, and a
failure here blocks release even when every other test passes.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from wiser.channels.base import ChannelAuthError, ChannelConflictError, ChannelError
from wiser.channels.telegram import MAX_MESSAGE_LENGTH, TelegramAdapter
from wiser.models import EventKind, MessageReason, OutboundMessage

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
TOKEN = "123456:CONTRACT-TEST-TOKEN-NOT-A-REAL-CREDENTIAL"  # secret-scan:allow


def fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text())


def adapter_returning(payload: dict[str, Any], *, status: int = 200) -> TelegramAdapter:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=payload)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return TelegramAdapter(TOKEN, client=client)


# --------------------------------------------------------------- case 20


class TestCase20InboundUpdateShape:
    """Both inbound variants parse into the event the worker expects."""

    def test_a_text_update_parses(self):
        adapter = adapter_returning({})
        update = adapter.normalise(fixture("update_text.json"))

        assert update is not None
        assert update.update_id == 870123456
        assert update.kind is EventKind.TEXT
        assert update.chat_id == 424242
        assert update.sender_id == 424242
        assert update.text == "teach me about postgres advisory locks"
        assert update.voice_file_id is None
        assert update.sent_at == datetime(2026, 11, 18, 4, 0, tzinfo=UTC)

    def test_a_voice_update_keeps_its_file_id(self):
        """S1. The file_id is what Phase 5 transcribes, so losing it loses the answer."""
        adapter = adapter_returning({})
        update = adapter.normalise(fixture("update_voice.json"))

        assert update is not None
        assert update.kind is EventKind.VOICE
        assert update.text is None
        assert update.voice_file_id == (
            "AwACAgUAAxkBAAIBlGVZ9k3cQ1pQZ0xKb2pLa2hnbGtqAAJrCwACUFzhVmtcX3kAAbPvDzQE"
        )

    def test_an_update_with_no_message_is_classified_not_crashed(self):
        """A callback query has no message. It must still be acknowledgeable."""
        adapter = adapter_returning({})
        update = adapter.normalise(fixture("update_callback_query.json"))

        assert update is not None
        assert update.update_id == 870123458
        assert update.kind is EventKind.UNSUPPORTED
        assert update.chat_id is None

    def test_the_raw_payload_is_preserved_verbatim(self):
        """The audit trail in PRD 7.2 depends on storing what arrived."""
        adapter = adapter_returning({})
        raw = fixture("update_text.json")
        update = adapter.normalise(raw)

        assert update is not None
        assert update.raw == raw

    async def test_the_polling_transport_parses_the_same_shapes(self):
        """M19. One normaliser, so both transports cannot drift apart."""
        adapter = adapter_returning(fixture("get_updates_response.json"))
        updates = await adapter.fetch_updates(offset=None, timeout=0)

        assert [u.update_id for u in updates] == [870123456, 870123457]
        assert [u.kind for u in updates] == [EventKind.TEXT, EventKind.VOICE]

        # Byte for byte the same objects a webhook would deliver.
        assert updates[0].raw == fixture("update_text.json")
        assert updates[1].raw == fixture("update_voice.json")

    def test_an_edited_message_is_treated_as_a_message(self):
        adapter = adapter_returning({})
        raw = fixture("update_text.json")
        edited = {"update_id": raw["update_id"], "edited_message": raw["message"]}
        update = adapter.normalise(edited)

        assert update is not None
        assert update.kind is EventKind.TEXT

    def test_an_unknown_extra_field_does_not_break_parsing(self):
        """Forward compatibility. Telegram adds fields; that is not a failure."""
        adapter = adapter_returning({})
        raw = fixture("update_text.json")
        raw["message"]["some_future_field"] = {"nested": True}
        update = adapter.normalise(raw)

        assert update is not None
        assert update.kind is EventKind.TEXT


# --------------------------------------------------------------- case 21


class TestCase21SendMessageResponse:
    """The response shape must yield a usable message_id."""

    async def test_a_send_returns_the_provider_message_id(self):
        adapter = adapter_returning(fixture("send_message_response.json"))
        result = await adapter.send(OutboundMessage(target="424242", body="hello"))

        assert result.provider_message_id == "414"

    async def test_a_long_body_is_truncated_at_send_time(self):
        """The edge case is explicit that truncation happens here, not at ingest."""
        captured: dict[str, Any] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured.update(json.loads(request.content))
            return httpx.Response(200, json=fixture("send_message_response.json"))

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        adapter = TelegramAdapter(TOKEN, client=client)
        await adapter.send(OutboundMessage(target="424242", body="y" * 5000))

        assert len(captured["text"]) == MAX_MESSAGE_LENGTH
        assert captured["text"].endswith("...")

    async def test_the_target_is_passed_through_as_the_chat_id(self):
        captured: dict[str, Any] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured.update(json.loads(request.content))
            return httpx.Response(200, json=fixture("send_message_response.json"))

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        adapter = TelegramAdapter(TOKEN, client=client)
        await adapter.send(OutboundMessage(target="424242", body="hi", reason=MessageReason.NUDGE))

        assert captured["chat_id"] == "424242"
        assert captured["text"] == "hi"


# --------------------------------------------------------------- case 22


class TestCase22WebhookInfoResponse:
    """M14 depends on pending_update_count and last_error_date parsing."""

    async def test_a_healthy_webhook_parses(self):
        adapter = adapter_returning(fixture("get_webhook_info_healthy.json"))
        health = await adapter.transport_health()

        assert health.url_configured is True
        assert health.pending_count == 0
        assert health.last_error_at is None
        assert health.healthy is True

    async def test_a_failing_webhook_parses_its_backlog_and_error(self):
        adapter = adapter_returning(fixture("get_webhook_info_failing.json"))
        health = await adapter.transport_health()

        assert health.pending_count == 17
        assert health.last_error_message == "Connection timed out"
        assert health.last_error_at == datetime(2026, 11, 18, 4, 3, tzinfo=UTC)
        assert health.healthy is False

    async def test_no_webhook_configured_parses_as_such(self):
        """Polling mode reports an empty URL rather than an error."""
        adapter = adapter_returning(fixture("get_webhook_info_unset.json"))
        health = await adapter.transport_health()

        assert health.url_configured is False
        assert health.pending_count == 0


# --------------------------------------------------------------- case 23


class TestCase23UnexpectedShapesFailLoudly:
    """A changed field must raise, never be silently ignored.

    Silence here is the dangerous outcome: a missing message_id that returns
    None would mark a message sent that was never confirmed, and a missing
    pending_update_count that defaulted to zero would report a healthy webhook
    while a backlog aged toward Telegram's 24 hour deadline.
    """

    async def test_a_send_response_without_a_message_id_raises(self):
        adapter = adapter_returning({"ok": True, "result": {"date": 1763443320}})
        with pytest.raises(ChannelError, match="message_id"):
            await adapter.send(OutboundMessage(target="424242", body="hello"))

    async def test_a_send_response_that_is_not_an_object_raises(self):
        adapter = adapter_returning({"ok": True, "result": True})
        with pytest.raises(ChannelError, match="message_id"):
            await adapter.send(OutboundMessage(target="424242", body="hello"))

    async def test_webhook_info_without_a_pending_count_raises(self):
        adapter = adapter_returning({"ok": True, "result": {"url": "https://x.example"}})
        with pytest.raises(ChannelError, match="pending_update_count"):
            await adapter.transport_health()

    async def test_get_updates_returning_a_non_list_raises(self):
        adapter = adapter_returning({"ok": True, "result": {"update_id": 1}})
        with pytest.raises(ChannelError, match="non-list"):
            await adapter.fetch_updates(offset=None, timeout=0)

    async def test_an_api_level_failure_raises_rather_than_returning_empty(self):
        adapter = adapter_returning({"ok": False, "description": "Bad Request: chat not found"})
        with pytest.raises(ChannelError, match="chat not found"):
            await adapter.send(OutboundMessage(target="424242", body="hello"))

    async def test_a_revoked_token_is_a_distinct_error(self):
        """Retrying an auth failure cannot help, so it must not look transient."""
        adapter = adapter_returning(fixture("error_unauthorized.json"), status=401)
        with pytest.raises(ChannelAuthError):
            await adapter.send(OutboundMessage(target="424242", body="hello"))

    async def test_both_transports_active_is_a_distinct_error(self):
        adapter = adapter_returning(fixture("error_conflict.json"), status=409)
        with pytest.raises(ChannelConflictError):
            await adapter.fetch_updates(offset=None, timeout=0)

    async def test_a_non_json_body_raises(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<html>bad gateway</html>")

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        adapter = TelegramAdapter(TOKEN, client=client)
        with pytest.raises(ChannelError, match="non-JSON"):
            await adapter.send(OutboundMessage(target="424242", body="hello"))

    async def test_a_server_error_is_transient_and_therefore_retryable(self):
        from wiser.channels.base import ChannelTransientError

        adapter = adapter_returning({"ok": False, "description": "oops"}, status=502)
        with pytest.raises(ChannelTransientError):
            await adapter.send(OutboundMessage(target="424242", body="hello"))

    async def test_a_rate_limit_is_transient(self):
        from wiser.channels.base import ChannelTransientError

        adapter = adapter_returning({"ok": False, "description": "Too Many Requests"}, status=429)
        with pytest.raises(ChannelTransientError):
            await adapter.send(OutboundMessage(target="424242", body="hello"))

    def test_a_payload_that_is_not_an_update_returns_none(self):
        """The webhook path needs to tell this apart from a parse failure."""
        adapter = adapter_returning({})
        assert adapter.normalise({"hello": "world"}) is None
        assert adapter.normalise({"update_id": "not-a-number"}) is None


# ------------------------------------------------- the fake must not drift


class TestFakeAdapterAgreesWithTheRealOne:
    """M18's fake is a mirror. This is the test that keeps it honest."""

    @pytest.mark.parametrize(
        "name", ["update_text.json", "update_voice.json", "update_callback_query.json"]
    )
    def test_both_normalisers_agree(self, name):
        from wiser.channels.fake import FakeChannelAdapter

        raw = fixture(name)
        real = adapter_returning({}).normalise(raw)
        fake = FakeChannelAdapter().normalise(raw)

        assert real is not None and fake is not None
        assert (real.update_id, real.kind, real.chat_id, real.sender_id) == (
            fake.update_id,
            fake.kind,
            fake.chat_id,
            fake.sender_id,
        )
        assert real.text == fake.text
        assert real.voice_file_id == fake.voice_file_id
