"""Automated test case 16: the retry schedule, the dead letter, and exactly
one alert (AC-19).

ADR 0006 parameter 5 fixes the schedule at 10s, 30s, 90s, 270s and 300s with
full jitter, and describes it as spanning roughly twelve minutes. That total
is only reached if every delay is used, which is how AC-19's "retried exactly
5 times" is read here: one initial attempt plus five retries.
"""

from __future__ import annotations

import pytest

from wiser.alerts.base import AlertType
from wiser.channels.base import ChannelAuthError, ChannelTransientError
from wiser.models import Transport
from wiser.sender.backoff import backoff_delay
from wiser.telemetry.base import Event

pytestmark = pytest.mark.integration


async def _queue_one(ingestor, normaliser, text_update, worker, clock, settings, update_id):
    await ingestor.ingest_committed(
        normaliser.normalise(text_update(update_id)), transport=Transport.POLLING
    )
    clock.advance(seconds=settings.debounce_seconds)
    await worker.run_once()


# --------------------------------------------------------------- case 16


async def test_case16_a_failing_message_follows_the_schedule_then_dies(
    db,
    settings,
    worker,
    sender,
    adapter,
    telemetry,
    alert_sender,
    ingestor,
    normaliser,
    text_update,
    clock,
):
    """AC-19. Five retries on the documented schedule, then dead, then one alert."""
    await _queue_one(ingestor, normaliser, text_update, worker, clock, settings, 10001)

    adapter.fail_forever = True
    adapter.fail_with = ChannelTransientError

    delays: list[float] = []
    for _ in range(settings.outbox_max_retries + 1):
        before = clock.now()
        await sender.run_once()
        row = await db.fetchrow("select status, send_after, attempts from outbox")
        if row["status"] == "dead":
            break
        delays.append((row["send_after"] - before).total_seconds())
        clock.set(row["send_after"])

    assert delays == [10, 30, 90, 270, 300]
    assert sum(delays) == 700, "roughly twelve minutes, as ADR 0006 describes"
    assert adapter.send_calls == 6, "one initial attempt plus five retries"

    row = await db.fetchrow("select status, attempts from outbox")
    assert row["status"] == "dead"
    assert row["attempts"] == 6

    assert telemetry.count(Event.DEAD_LETTER_CREATED) == 1
    assert telemetry.properties_for(Event.DEAD_LETTER_CREATED)[0]["object_type"] == "message"
    failures = telemetry.properties_for(Event.MESSAGE_FAILED)
    assert len(failures) == 6
    assert [f["dead_lettered"] for f in failures] == [False] * 5 + [True]

    assert alert_sender.count(AlertType.DEAD_LETTER) == 1, "exactly one alert, not six"


async def test_case16_a_dead_message_is_never_retried_again(
    db,
    settings,
    worker,
    sender,
    adapter,
    alert_sender,
    ingestor,
    normaliser,
    text_update,
    clock,
):
    await _queue_one(ingestor, normaliser, text_update, worker, clock, settings, 10002)
    adapter.fail_forever = True

    for _ in range(10):
        await sender.run_once()
        clock.advance(seconds=400)

    assert await db.fetchval("select status from outbox") == "dead"
    assert adapter.send_calls == 6
    assert alert_sender.count(AlertType.DEAD_LETTER) == 1


async def test_case16_a_transient_failure_that_clears_is_delivered(
    db,
    settings,
    worker,
    sender,
    adapter,
    telemetry,
    ingestor,
    normaliser,
    text_update,
    clock,
):
    """The retry budget exists to ride out an outage, not only to give up."""
    await _queue_one(ingestor, normaliser, text_update, worker, clock, settings, 10003)
    adapter.fail_next = 2

    for _ in range(3):
        await sender.run_once()
        send_after = await db.fetchval("select send_after from outbox")
        if send_after is not None:
            clock.set(max(clock.now(), send_after))

    assert await db.fetchval("select status from outbox") == "sent"
    assert len(adapter.sent) == 1
    assert telemetry.count(Event.MESSAGE_SENT) == 1
    assert telemetry.properties_for(Event.MESSAGE_SENT)[0]["attempts"] == 3


async def test_case16_a_rejected_credential_keeps_the_queue_intact(
    db,
    settings,
    worker,
    sender,
    adapter,
    alert_sender,
    ingestor,
    normaliser,
    text_update,
    clock,
):
    """The failure table: a revoked token loses nothing and dead letters nothing."""
    await _queue_one(ingestor, normaliser, text_update, worker, clock, settings, 10004)
    adapter.fail_forever = True
    adapter.fail_with = ChannelAuthError

    for _ in range(8):
        await sender.run_once()
        clock.advance(seconds=400)

    row = await db.fetchrow("select status, attempts from outbox")
    assert row["status"] == "queued", "queued messages stay queued"
    assert row["attempts"] == 0, "an unusable credential must not burn the budget"
    assert alert_sender.count(AlertType.CHANNEL_AUTH_FAILED) == 1

    # Once a new token is issued the backlog goes out.
    adapter.fail_forever = False
    clock.advance(seconds=400)
    await sender.run_once()
    assert await db.fetchval("select status from outbox") == "sent"


async def test_case16_an_outbound_message_to_a_stranger_never_sends(
    db, settings, sender, adapter, clock, telemetry
):
    """Edge case: the system has exactly one legitimate recipient."""
    from wiser.ids import idempotency_key, new_run_id
    from wiser.models import MessageReason
    from wiser.repository import insert_outbox

    run_id = new_run_id()
    async with db.transaction() as conn:
        await insert_outbox(
            conn,
            idempotency_key=idempotency_key(run_id, 0, "999999", "leak"),
            target="999999",
            body="leak",
            reason=MessageReason.REPLY,
            send_after=clock.now(),
            held_for_quiet_hours=False,
            run_id=run_id,
            correlation_id="test",
            now=clock.now(),
        )

    await sender.run_once()

    assert adapter.sent == []
    assert await db.fetchval("select status from outbox") == "dead"
    assert telemetry.count(Event.DEAD_LETTER_CREATED) == 1


def test_case16_full_jitter_stays_within_the_documented_bounds():
    """Jitter must never exceed the base delay, or the schedule is a fiction."""
    schedule = [10, 30, 90, 270, 300]
    for attempt in range(1, len(schedule) + 1):
        base = schedule[attempt - 1]
        assert backoff_delay(attempt, schedule, jitter=False) == base
        for _ in range(200):
            value = backoff_delay(attempt, schedule, jitter=True)
            assert 0 <= value <= base

    # Past the end of the schedule the last value is reused rather than raising.
    assert backoff_delay(9, schedule, jitter=False) == 300
    with pytest.raises(ValueError, match="1 based"):
        backoff_delay(0, schedule)
