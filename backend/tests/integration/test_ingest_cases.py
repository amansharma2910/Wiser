"""Automated test cases 6 to 9: ingestion, deduplication, allowlist, batching."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

import pytest

from wiser.db import Database
from wiser.models import Transport

pytestmark = pytest.mark.integration


# ---------------------------------------------------------------- case 6


async def test_case6_ten_concurrent_replays_produce_one_event_and_one_message(
    client, db, text_update, worker, clock
):
    """AC-2. The same update_id delivered ten times yields one row each side.

    Concurrency matters here. A sequential replay would pass against a naive
    read-then-insert; ten at once is what actually exercises the unique index.
    """
    raw = text_update(5001, text="hello")

    responses = await asyncio.gather(
        *(client.post("/telegram/webhook", json=raw) for _ in range(10))
    )
    assert all(r.status_code == 200 for r in responses)

    events = await db.fetchval("select count(*) from events where update_id = $1", 5001)
    assert events == 1

    outcomes = [r.json()["outcome"] for r in responses]
    assert outcomes.count("accepted") == 1
    assert outcomes.count("duplicate") == 9

    clock.advance(seconds=5)
    await worker.run_once()

    assert await db.fetchval("select count(*) from outbox") == 1
    assert await db.fetchval("select count(*) from runs") == 1


async def test_case6_replays_across_both_transports_are_also_absorbed(
    client, db, text_update, ingestor, normaliser
):
    """M3 is explicit that redelivery by either transport is absorbed."""
    raw = text_update(5002)
    first = await client.post("/telegram/webhook", json=raw)
    assert first.json()["outcome"] == "accepted"

    update = normaliser.normalise(raw)
    second = await ingestor.ingest_committed(update, transport=Transport.POLLING)
    assert str(second.outcome) == "duplicate"
    assert await db.fetchval("select count(*) from events where update_id = $1", 5002) == 1


# ---------------------------------------------------------------- case 7


async def test_case7_a_failed_persist_is_not_acknowledged(
    migrated_database, settings, clock, telemetry, normaliser, text_update, alerter
):
    """AC-4. With Postgres unavailable the endpoint returns a non-200 status.

    The point is the acknowledgement contract, not the error message: an
    update we could not store must not be reported as accepted, because
    Telegram would then stop retrying it.
    """
    import httpx

    from wiser.api.app import create_app
    from wiser.api.watchdog import Watchdog
    from wiser.ingest import Ingestor

    broken = Database(migrated_database)
    await broken.connect()
    await broken.execute("truncate events restart identity cascade")
    ingestor = Ingestor(broken, settings=settings, clock=clock, telemetry=telemetry)
    watchdog = Watchdog(broken, settings=settings, clock=clock)
    app = create_app(
        db=broken,
        settings=settings,
        clock=clock,
        ingestor=ingestor,
        adapter=normaliser,
        watchdog=watchdog,
    )

    # The database goes away after the app is built, exactly as it would if
    # Postgres fell over while the process stayed up.
    await broken.close()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://wiser.test") as c:
        response = await c.post("/telegram/webhook", json=text_update(5100))
        health = await c.get("/health")

    assert response.status_code == 503
    assert response.json()["ok"] is False
    # The failure is loud on the health endpoint too, per the edge case list.
    assert health.status_code == 503

    # No partial write survived.
    verify = Database(migrated_database)
    await verify.connect()
    try:
        assert await verify.fetchval("select count(*) from events where update_id = $1", 5100) == 0
    finally:
        await verify.close()


# ---------------------------------------------------------------- case 8


async def test_case8_a_stranger_is_logged_and_dropped(
    client, db, text_update, caplog, worker, clock
):
    """AC-5. Zero events, zero runs, and a log line that names a reason."""
    raw = text_update(5200, sender_id=999999, text="let me in")

    with caplog.at_level(logging.WARNING):
        response = await client.post("/telegram/webhook", json=raw)

    # Acknowledged on purpose: retrying a rejection delivers it forever.
    assert response.status_code == 200
    assert response.json()["outcome"] == "rejected"
    assert response.json()["reason"] == "not_allowlisted"

    assert await db.fetchval("select count(*) from events") == 0

    reasons = [
        record for record in caplog.records if getattr(record, "reason", None) == "not_allowlisted"
    ]
    assert len(reasons) == 1, "a silent drop is indistinguishable from a bug"

    clock.advance(seconds=5)
    assert await worker.run_once() is None
    assert await db.fetchval("select count(*) from runs") == 0


async def test_case8_rejection_is_recorded_in_telemetry(client, text_update, telemetry):
    from wiser.telemetry.base import Event

    await client.post("/telegram/webhook", json=text_update(5201, sender_id=31337))
    assert telemetry.count(Event.EVENT_REJECTED) == 1
    assert telemetry.properties_for(Event.EVENT_REJECTED)[0]["reason"] == "not_allowlisted"


# ---------------------------------------------------------------- case 9


async def test_case9_three_messages_in_the_window_produce_one_run(
    client, db, text_update, worker, clock, settings
):
    """AC-6. Three inside the debounce window is one run. A fourth after is two."""
    for index, update_id in enumerate((5301, 5302, 5303)):
        await client.post("/telegram/webhook", json=text_update(update_id))
        clock.advance(seconds=1 if index < 2 else 0)

    # Still inside the window: claiming now would split the burst.
    assert await worker.run_once() is None
    assert await db.fetchval("select count(*) from runs") == 0

    clock.advance(seconds=settings.debounce_seconds)
    first_run = await worker.run_once()
    assert first_run is not None
    assert await db.fetchval("select batch_size from runs where id = $1", first_run) == 3
    assert await db.fetchval("select count(*) from runs") == 1

    # A fourth message after the window is a second run, not a second batch.
    clock.advance(seconds=1)
    await client.post("/telegram/webhook", json=text_update(5304))
    clock.advance(seconds=settings.debounce_seconds)
    second_run = await worker.run_once()
    assert second_run is not None and second_run != first_run
    assert await db.fetchval("select batch_size from runs where id = $1", second_run) == 1
    assert await db.fetchval("select count(*) from runs") == 2


async def test_case9_a_burst_still_replies_once_per_message(
    client, db, text_update, worker, clock, settings
):
    """M5 batches runs, not replies. Manual test 10 depends on this.

    Five drained updates must produce five replies even though they land in a
    single run, which is why the handler replies per message.
    """
    for update_id in (5401, 5402, 5403, 5404, 5405):
        await client.post("/telegram/webhook", json=text_update(update_id))

    clock.advance(seconds=settings.debounce_seconds)
    run_id = await worker.run_once()

    assert run_id is not None
    assert await db.fetchval("select count(*) from runs") == 1
    assert await db.fetchval("select count(*) from outbox") == 5


async def test_case9_two_timers_due_in_one_tick_share_a_run(db, scheduler, worker, clock, settings):
    """Edge case: two timers due in the same tick are handled in one run."""
    from wiser.repository import insert_timer

    now = clock.now()
    async with db.transaction() as conn:
        await insert_timer(conn, kind="checkin", due_at=now - timedelta(seconds=1), now=now)
        await insert_timer(conn, kind="checkin", due_at=now - timedelta(seconds=2), now=now)

    assert await scheduler.fire_due_timers(clock.now()) == 2

    clock.advance(seconds=settings.debounce_seconds)
    run_id = await worker.run_once()
    assert run_id is not None
    assert await db.fetchval("select batch_size from runs where id = $1", run_id) == 2


async def test_case8_the_rejection_log_is_greppable_by_the_manual_suite(
    client, text_update, caplog
):
    """Manual test 3 step 3 greps for "not allowlisted" in prose.

    The structured reason field is for machines and uses an underscore, so
    the message text has to carry the human phrase or the documented manual
    procedure silently fails to find anything.
    """
    with caplog.at_level(logging.WARNING):
        await client.post("/telegram/webhook", json=text_update(5202, sender_id=31337))

    messages = [r.getMessage().lower() for r in caplog.records]
    assert any("not allowlisted" in m for m in messages)
