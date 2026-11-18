"""Automated test case 15: quiet hours are absolute, held rather than
dropped, and released at a pace (AC-15, AC-16, AC-17).

This is the guardrail that protects the product from being muted, so the
assertions are about exact send timestamps rather than about ordering.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from wiser.models import Transport
from wiser.repository import insert_timer
from wiser.sender.service import Sender
from wiser.telemetry.base import Event
from wiser.worker.service import Worker

pytestmark = pytest.mark.integration

# 02:00 UTC, inside the default 22:00 to 08:00 window with the test timezone
# set to UTC. The window therefore closes at 08:00 the same day.
MIDDLE_OF_THE_NIGHT = datetime(2026, 11, 19, 2, 0, tzinfo=UTC)
WINDOW_END = datetime(2026, 11, 19, 8, 0, tzinfo=UTC)


@pytest.fixture
def night_worker(db, quiet_settings, clock, telemetry, alerter) -> Worker:
    return Worker(db, settings=quiet_settings, clock=clock, telemetry=telemetry, alerter=alerter)


@pytest.fixture
def night_sender(db, adapter, quiet_settings, clock, telemetry, alerter) -> Sender:
    return Sender(
        db,
        adapter,
        settings=quiet_settings,
        clock=clock,
        telemetry=telemetry,
        alerter=alerter,
    )


async def _ingest(ingestor, normaliser, raw):
    return await ingestor.ingest_committed(normaliser.normalise(raw), transport=Transport.POLLING)


# --------------------------------------------------------------- case 15


async def test_case15_a_message_queued_at_night_is_held_not_dropped(
    db,
    clock,
    quiet_settings,
    night_worker,
    night_sender,
    adapter,
    ingestor,
    normaliser,
    text_update,
    telemetry,
):
    """AC-16. Still queued at 07:59, delivered after the window opens."""
    clock.set(MIDDLE_OF_THE_NIGHT)
    await _ingest(ingestor, normaliser, text_update(9001, text="are you up"))
    clock.advance(seconds=quiet_settings.debounce_seconds)
    await night_worker.run_once()

    row = await db.fetchrow("select status, send_after, held_for_quiet_hours from outbox")
    assert row["status"] == "queued"
    assert row["held_for_quiet_hours"] is True
    assert row["send_after"] == WINDOW_END
    assert telemetry.count(Event.QUIET_HOURS_HELD) == 1

    # 07:59: still held, and the sender did not send.
    clock.set(WINDOW_END - timedelta(minutes=1))
    assert await night_sender.run_once() is False
    assert await db.fetchval("select status from outbox") == "queued"
    assert adapter.sent == []

    # 08:00: released.
    clock.set(WINDOW_END)
    assert await night_sender.run_once() is True
    assert await db.fetchval("select status from outbox") == "sent"
    assert len(adapter.sent) == 1


async def test_case15_five_held_messages_release_at_one_per_twenty_seconds(
    db,
    clock,
    quiet_settings,
    night_worker,
    night_sender,
    adapter,
    ingestor,
    normaliser,
    text_update,
):
    """AC-17. Five messages span about eighty seconds, not a single burst."""
    clock.set(MIDDLE_OF_THE_NIGHT)
    for update_id in range(9101, 9106):
        await _ingest(ingestor, normaliser, text_update(update_id, text=f"n{update_id}"))
    clock.advance(seconds=quiet_settings.debounce_seconds)
    await night_worker.run_once()

    scheduled = [
        row["send_after"] for row in await db.fetch("select send_after from outbox order by id")
    ]
    assert len(scheduled) == 5
    rate = quiet_settings.quiet_hours_release_rate_seconds
    assert scheduled == [WINDOW_END + timedelta(seconds=rate * i) for i in range(5)]
    assert (scheduled[-1] - scheduled[0]).total_seconds() == 80

    # Walk the clock forward and count what actually goes out.
    clock.set(WINDOW_END)
    sent_at_each_step = []
    for step in range(5):
        clock.set(WINDOW_END + timedelta(seconds=rate * step))
        await night_sender.run_once()
        sent_at_each_step.append(len(adapter.sent))
    assert sent_at_each_step == [1, 2, 3, 4, 5]


async def test_case15_no_message_is_ever_sent_inside_the_window(
    db,
    clock,
    quiet_settings,
    night_worker,
    night_sender,
    adapter,
    ingestor,
    normaliser,
    text_update,
    telemetry,
):
    """AC-15. Across a simulated night, zero sends inside the window."""
    clock.set(MIDDLE_OF_THE_NIGHT)
    for update_id in range(9201, 9204):
        await _ingest(ingestor, normaliser, text_update(update_id))
    clock.advance(seconds=quiet_settings.debounce_seconds)
    await night_worker.run_once()

    # Six hours of the sender trying every ten minutes.
    moment = MIDDLE_OF_THE_NIGHT
    while moment < WINDOW_END:
        clock.set(moment)
        await night_sender.run_once()
        assert adapter.sent == [], f"a message was sent at {moment.isoformat()}"
        moment += timedelta(minutes=10)

    assert telemetry.count(Event.QUIET_HOURS_VIOLATED) == 0

    clock.set(WINDOW_END)
    await night_sender.run_once()
    assert len(adapter.sent) == 1


async def test_case15_a_retry_landing_inside_the_window_is_deferred(
    db,
    clock,
    quiet_settings,
    night_worker,
    night_sender,
    adapter,
    ingestor,
    normaliser,
    text_update,
):
    """The second gate. A backoff computed outside the window can land inside it."""
    # 21:59, one minute before the window opens.
    before_window = datetime(2026, 11, 18, 21, 59, tzinfo=UTC)
    clock.set(before_window)
    await _ingest(ingestor, normaliser, text_update(9301))
    clock.advance(seconds=quiet_settings.debounce_seconds)
    await night_worker.run_once()

    row = await db.fetchrow("select status, send_after, held_for_quiet_hours from outbox")
    assert row["held_for_quiet_hours"] is False, "queued outside the window"

    # The send fails, and the backoff would put the retry at 22:00 plus a bit.
    adapter.fail_next = 1
    clock.set(datetime(2026, 11, 18, 21, 59, 55, tzinfo=UTC))
    await night_sender.run_once()

    retry_at = await db.fetchval("select send_after from outbox")
    assert retry_at >= datetime(2026, 11, 19, 8, 0, tzinfo=UTC)
    assert await db.fetchval("select held_for_quiet_hours from outbox") is True


async def test_case15_a_timer_fires_during_quiet_hours_but_its_reply_waits(
    db, clock, quiet_settings, night_worker, night_sender, adapter, scheduler, telemetry
):
    """Edge case: internal state must not wait for the window. Only the send does."""
    clock.set(MIDDLE_OF_THE_NIGHT)
    async with db.transaction() as conn:
        await insert_timer(
            conn,
            kind="checkin",
            due_at=clock.now() - timedelta(seconds=5),
            payload={"target": "424242"},
            now=clock.now(),
        )

    assert await scheduler.fire_due_timers(clock.now()) == 1
    assert await db.fetchval("select status from timers") == "fired"

    clock.advance(seconds=quiet_settings.debounce_seconds)
    run_id = await night_worker.run_once()
    assert run_id is not None, "the run must execute even at 02:00"
    assert await db.fetchval("select status from events") == "done"

    assert await db.fetchval("select status from outbox") == "queued"
    assert await db.fetchval("select send_after from outbox") == WINDOW_END
    await night_sender.run_once()
    assert adapter.sent == []


async def test_case15_a_message_arriving_at_night_is_still_processed(
    db, clock, quiet_settings, night_worker, ingestor, normaliser, text_update
):
    """Edge case: processed normally, only the reply is held."""
    clock.set(MIDDLE_OF_THE_NIGHT)
    await _ingest(ingestor, normaliser, text_update(9401, text="a thought at 2am"))
    clock.advance(seconds=quiet_settings.debounce_seconds)

    assert await night_worker.run_once() is not None
    assert await db.fetchval("select status from events") == "done"
    assert await db.fetchval("select count(*) from runs where status = 'completed'") == 1
