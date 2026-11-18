"""Automated test case 14: the webhook drain (AC-11) and transport
equivalence (AC-24).

These run the real TelegramAdapter against an in-memory Bot API rather than
the fake adapter, because what is under test is offset semantics, the 409
conflict, and the pending_update_count backlog. A mirror of those would
prove nothing.
"""

from __future__ import annotations

import pytest

from wiser.channels.base import ChannelConflictError
from wiser.ingest import POLLING_OFFSET_KEY
from wiser.models import Transport
from wiser.telemetry.base import Event
from wiser.transport.drain import WebhookDrain
from wiser.transport.polling import PollingTransport

pytestmark = pytest.mark.integration

WEBHOOK_URL = "https://wiser.example/telegram/webhook"

# Columns that may legitimately differ between two ingests of the same update.
# id is a sequence, and correlation_id is minted per ingest by design, because
# it identifies the delivery rather than the update.
NON_CONTENT_COLUMNS = {"id", "correlation_id"}


@pytest.fixture
def polling(telegram_adapter, db, ingestor, settings, clock) -> PollingTransport:
    return PollingTransport(
        telegram_adapter, db=db, ingestor=ingestor, settings=settings, clock=clock
    )


async def _event_content(db, update_id: int) -> dict:
    row = await db.fetchrow(
        "select *, payload::text as payload_text from events where update_id = $1", update_id
    )
    return {k: v for k, v in dict(row).items() if k not in NON_CONTENT_COLUMNS}


# --------------------------------------------------------------- case 14


async def test_case14_a_webhook_backlog_drains_without_loss(
    db, bot_api, telegram_adapter, polling, telemetry, settings
):
    """AC-11. Every pending update recovered, each processed exactly once."""
    await telegram_adapter.set_webhook(WEBHOOK_URL)
    for update_id in range(7001, 7006):
        bot_api.queue_update(bot_api.text_update(update_id, sender_id=424242, text="held"))

    health = await telegram_adapter.transport_health()
    assert health.pending_count == 5
    assert health.url_configured is True

    # Polling is impossible while the webhook is registered, which is the
    # whole reason the drain begins by removing it.
    with pytest.raises(ChannelConflictError):
        await polling.poll_once(timeout=0)

    drain = WebhookDrain(telegram_adapter, polling=polling, telemetry=telemetry)
    report = await drain.run(webhook_url=WEBHOOK_URL, trigger="manual")

    assert report.pending_before == 5
    assert report.drained == 5
    assert report.accepted == 5
    assert report.duplicates == 0
    assert report.webhook_restored is True

    assert await db.fetchval("select count(*) from events") == 5
    assert await db.fetchval("select count(distinct update_id) from events") == 5

    assert telemetry.count(Event.WEBHOOK_DRAIN_RUN) == 1
    emitted = telemetry.properties_for(Event.WEBHOOK_DRAIN_RUN)[0]
    assert emitted["pending_count_before"] == 5
    assert emitted["drained_count"] == 5

    # The backlog is genuinely gone, and the webhook is back.
    assert (await telegram_adapter.transport_health()).pending_count == 0


async def test_case14_a_second_drain_finds_nothing_and_duplicates_nothing(
    db, bot_api, telegram_adapter, polling, telemetry
):
    await telegram_adapter.set_webhook(WEBHOOK_URL)
    for update_id in (7101, 7102):
        bot_api.queue_update(bot_api.text_update(update_id, sender_id=424242, text="held"))

    drain = WebhookDrain(telegram_adapter, polling=polling, telemetry=telemetry)
    await drain.run(webhook_url=WEBHOOK_URL)
    second = await drain.run(webhook_url=WEBHOOK_URL)

    assert second.drained == 0
    assert await db.fetchval("select count(*) from events") == 2


async def test_case14_the_drain_never_drops_pending_updates(
    bot_api, telegram_adapter, polling, telemetry
):
    """S5 depends on deleteWebhook being called without drop_pending_updates.

    Passing that flag silently discards exactly what the procedure exists to
    recover, so this asserts the call shape rather than only the outcome.
    """
    await telegram_adapter.set_webhook(WEBHOOK_URL)
    for update_id in (7201, 7202, 7203):
        bot_api.queue_update(bot_api.text_update(update_id, sender_id=424242, text="held"))

    drain = WebhookDrain(telegram_adapter, polling=polling, telemetry=telemetry)
    report = await drain.run(webhook_url=WEBHOOK_URL)

    assert bot_api.dropped_pending == 0
    assert report.drained == 3


async def test_case14_dropping_pending_updates_really_does_lose_them(
    bot_api, telegram_adapter, polling
):
    """The counterfactual, so the previous test is not vacuous."""
    await telegram_adapter.set_webhook(WEBHOOK_URL)
    for update_id in (7301, 7302):
        bot_api.queue_update(bot_api.text_update(update_id, sender_id=424242, text="held"))

    await telegram_adapter.delete_webhook(drop_pending_updates=True)
    assert bot_api.dropped_pending == 2
    assert await polling.poll_once(timeout=0) == []


async def test_case14_a_rejected_update_still_advances_the_offset(
    db, bot_api, telegram_adapter, polling
):
    """Otherwise a stranger's message blocks the cursor forever."""
    bot_api.queue_update(bot_api.text_update(7401, sender_id=999999, text="let me in"))
    bot_api.queue_update(bot_api.text_update(7402, sender_id=424242, text="hello"))

    results = await polling.poll_once(timeout=0)
    assert [str(r.outcome) for r in results] == ["rejected", "accepted"]

    assert await polling.offset() == 7403
    assert await db.fetchval("select count(*) from events") == 1

    # The stranger's update is confirmed and never comes back.
    assert await polling.poll_once(timeout=0) == []


async def test_case14_the_offset_is_persisted_and_survives_a_restart(
    db, bot_api, telegram_adapter, polling, ingestor, settings, clock
):
    bot_api.queue_update(bot_api.text_update(7501, sender_id=424242, text="one"))
    await polling.poll_once(timeout=0)

    async with db.acquire() as conn:
        from wiser.repository import get_state

        stored = await get_state(conn, POLLING_OFFSET_KEY)
    assert stored == 7502

    fresh = PollingTransport(
        telegram_adapter, db=db, ingestor=ingestor, settings=settings, clock=clock
    )
    assert await fresh.offset() == 7502


# --------------------------------------------------------------- AC-24


async def test_case14_both_transports_store_identical_rows(
    db, client, bot_api, telegram_adapter, polling, text_update, ingestor, normaliser
):
    """AC-24. The mitigation for running two transports at all.

    The transport is deliberately absent from the events table: it is a
    telemetry property, not stored state. That is what lets this assertion be
    about every content column rather than about a hand-picked subset.
    """
    raw = text_update(7601, text="identical either way")

    response = await client.post("/telegram/webhook", json=raw)
    assert response.json()["outcome"] == "accepted"
    via_webhook = await _event_content(db, 7601)

    await db.execute("truncate events restart identity")

    bot_api.queue_update(raw)
    results = await polling.poll_once(timeout=0)
    assert [str(r.outcome) for r in results] == ["accepted"]
    via_polling = await _event_content(db, 7601)

    assert via_webhook == via_polling
    assert via_webhook["payload_text"] == via_polling["payload_text"]


async def test_case14_voice_updates_are_identical_across_transports_too(
    db, client, bot_api, polling, voice_update
):
    """S1 persistence must not depend on how the update arrived."""
    raw = voice_update(7701, file_id="AwACAgEAAxkBAAI")

    await client.post("/telegram/webhook", json=raw)
    via_webhook = await _event_content(db, 7701)
    assert via_webhook["kind"] == "voice"
    assert via_webhook["voice_file_id"] == "AwACAgEAAxkBAAI"

    await db.execute("truncate events restart identity")

    bot_api.queue_update(raw)
    await polling.poll_once(timeout=0)
    via_polling = await _event_content(db, 7701)

    assert via_webhook == via_polling


async def test_case14_a_voice_message_is_answered_rather_than_dropped(
    db, client, voice_update, worker, clock, settings, adapter, sender
):
    """S1 plus the edge case: saved, acknowledged, never silently dropped."""
    await client.post("/telegram/webhook", json=voice_update(7801, file_id="voice-xyz"))
    clock.advance(seconds=settings.debounce_seconds)
    await worker.run_once()
    await sender.run_once()

    assert await db.fetchval("select voice_file_id from events") == "voice-xyz"
    assert len(adapter.sent) == 1
    assert "not supported yet" in adapter.sent[0].body


async def test_case14_an_extremely_long_message_is_stored_in_full(
    db, client, text_update, worker, clock, settings, adapter, sender
):
    """Edge case: truncation happens at send time, never at ingest."""
    long_text = "x" * 4000
    await client.post("/telegram/webhook", json=text_update(7901, text=long_text))
    clock.advance(seconds=settings.debounce_seconds)
    await worker.run_once()
    await sender.run_once()

    assert await db.fetchval("select length(text) from events") == 4000
    assert len(adapter.sent) == 1


async def test_case14_polling_mode_ingests_through_the_same_path_as_webhook(
    db, bot_api, polling, ingestor, normaliser, text_update
):
    """M1. One ingest path, two shims. A replay by polling is still absorbed."""
    raw = text_update(8001)
    bot_api.queue_update(raw)
    await polling.poll_once(timeout=0)

    update = normaliser.normalise(raw)
    repeat = await ingestor.ingest_committed(update, transport=Transport.WEBHOOK)

    assert str(repeat.outcome) == "duplicate"
    assert await db.fetchval("select count(*) from events") == 1
