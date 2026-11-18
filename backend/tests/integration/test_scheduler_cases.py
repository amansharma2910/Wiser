"""Automated test cases 17 to 19: timer accuracy, catch-up after a restart,
and the stalled scheduler alert.

The clock is compressed. QA section 12.3 pairs that with a standing
production assertion (manual test 5), because a compressed clock proves the
arithmetic while the soak proves the event loop.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from wiser.alerts.base import AlertType
from wiser.api.watchdog import Watchdog
from wiser.repository import insert_timer
from wiser.scheduler.service import Scheduler
from wiser.telemetry.base import Event

pytestmark = pytest.mark.integration


# --------------------------------------------------------------- case 17


async def test_case17_fifty_timers_across_a_day_all_fire_within_five_minutes(
    db, scheduler, clock, telemetry, settings
):
    """AC-12. Maximum lateness under 300 seconds across a simulated day."""
    start = clock.now()
    count = 50
    span = timedelta(hours=24)
    due_times = [start + span * (i + 1) / count for i in range(count)]

    async with db.transaction() as conn:
        for index, due_at in enumerate(due_times):
            await insert_timer(conn, kind="soak", due_at=due_at, payload={"i": index}, now=start)

    # Tick every 60 seconds for 24 hours plus a margin.
    ticks = int(span.total_seconds() // settings.scheduler_tick_seconds) + 5
    for _ in range(ticks):
        clock.advance(seconds=settings.scheduler_tick_seconds)
        await scheduler.fire_due_timers(clock.now())

    fired = await db.fetch(
        "select due_at, fired_at from timers where status = 'fired' order by due_at"
    )
    assert len(fired) == count, "every timer must fire"
    lateness = [(row["fired_at"] - row["due_at"]).total_seconds() for row in fired]
    assert min(lateness) >= 0, "a timer must never fire early"
    assert max(lateness) < 300, f"max lateness {max(lateness)}s breaches the 5 minute target"

    # The telemetry source for the accuracy indicator agrees with the table.
    emitted = telemetry.properties_for(Event.TIMER_FIRED)
    assert len(emitted) == count
    assert max(p["lateness_s"] for p in emitted) < 300


async def test_case17_a_timer_never_fires_twice(db, scheduler, clock):
    start = clock.now()
    async with db.transaction() as conn:
        await insert_timer(conn, kind="checkin", due_at=start + timedelta(seconds=30), now=start)

    for _ in range(10):
        clock.advance(seconds=60)
        await scheduler.fire_due_timers(clock.now())

    assert await db.fetchval("select count(*) from timers where status = 'fired'") == 1
    assert await db.fetchval("select count(*) from events where source = 'timer'") == 1


# --------------------------------------------------------------- case 18


async def test_case18_overdue_timers_fire_once_each_after_a_restart(
    db, settings, clock, telemetry, adapter, alerter
):
    """AC-13. A long outage produces a catch-up burst, not lost work."""
    start = clock.now()
    async with db.transaction() as conn:
        for index in range(5):
            await insert_timer(
                conn,
                kind="checkin",
                due_at=start + timedelta(minutes=index + 1),
                payload={"i": index},
                now=start,
            )

    # The process is down for an hour. Nothing ticks.
    clock.advance(hours=1)

    # A fresh Scheduler instance stands in for the restarted process.
    restarted = Scheduler(
        db,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        adapter=adapter,
        alerter=alerter,
    )
    fired = await restarted.fire_due_timers(clock.now())
    assert fired == 5

    # A second tick finds nothing. Each timer fired exactly once.
    assert await restarted.fire_due_timers(clock.now()) == 0
    assert await db.fetchval("select count(*) from timers where status = 'pending'") == 0
    assert await db.fetchval("select count(*) from events where source = 'timer'") == 5

    catch_up = [p["catch_up"] for p in telemetry.properties_for(Event.TIMER_FIRED)]
    assert all(catch_up), "a catch-up burst must be visible as such"


async def test_case18_a_catch_up_burst_becomes_one_run(db, settings, clock, worker, scheduler):
    """Two or more timers due in the same tick are handled in one run."""
    start = clock.now()
    async with db.transaction() as conn:
        for index in range(4):
            await insert_timer(
                conn,
                kind="soak",
                due_at=start - timedelta(minutes=index + 1),
                now=start,
            )

    await scheduler.fire_due_timers(clock.now())
    clock.advance(seconds=settings.debounce_seconds)
    run_id = await worker.run_once()

    assert run_id is not None
    assert await db.fetchval("select batch_size from runs where id = $1", run_id) == 4
    assert await db.fetchval("select trigger from runs where id = $1", run_id) == "timer"


# --------------------------------------------------------------- case 19


async def test_case19_a_stalled_tick_is_reported_and_alerted_once(
    db, settings, clock, alerter, alert_sender, scheduler
):
    """AC-14. Reported on the health endpoint, and one email, not one per check."""
    watchdog = Watchdog(db, settings=settings, clock=clock, alerter=alerter)

    await scheduler.heartbeat(clock.now())
    status = await watchdog.check()
    assert status.stalled is False
    assert alert_sender.count() == 0

    # The tick stops. Three minutes pass, which is the configured threshold.
    clock.advance(seconds=settings.watchdog_threshold_seconds + 1)
    status = await watchdog.check()
    assert status.stalled is True
    assert status.threshold_seconds == 180
    assert alert_sender.count(AlertType.SCHEDULER_STALLED) == 1

    # Still stalled a minute later. The condition has not changed, so neither
    # has the alert count.
    clock.advance(seconds=60)
    await watchdog.check()
    assert alert_sender.count(AlertType.SCHEDULER_STALLED) == 1


async def test_case19_the_threshold_sits_inside_the_accuracy_target(settings):
    """ADR 0006 parameter 6. The alert must precede the breach, not follow it."""
    assert settings.watchdog_threshold_seconds < 300
    assert settings.watchdog_threshold_seconds > settings.scheduler_tick_seconds * 2


async def test_case19_recovery_re_arms_the_alert(
    db, settings, clock, alerter, alert_sender, scheduler
):
    watchdog = Watchdog(db, settings=settings, clock=clock, alerter=alerter)
    await scheduler.heartbeat(clock.now())

    clock.advance(seconds=settings.watchdog_threshold_seconds + 1)
    await watchdog.check()
    assert alert_sender.count(AlertType.SCHEDULER_STALLED) == 1

    # The scheduler comes back.
    await scheduler.heartbeat(clock.now())
    status = await watchdog.check()
    assert status.stalled is False

    # And stalls again. That is a new condition and deserves a new alert.
    clock.advance(seconds=settings.watchdog_threshold_seconds + 1)
    await watchdog.check()
    assert alert_sender.count(AlertType.SCHEDULER_STALLED) == 2


async def test_case19_health_reports_the_stall(db, client, clock, settings, scheduler):
    await scheduler.heartbeat(clock.now())
    healthy = (await client.get("/health")).json()
    assert healthy["scheduler"]["stalled"] is False
    assert healthy["status"] == "ok"

    clock.advance(seconds=settings.watchdog_threshold_seconds + 1)
    degraded = (await client.get("/health")).json()
    assert degraded["scheduler"]["stalled"] is True
    assert degraded["scheduler"]["threshold_s"] == 180
    assert degraded["status"] == "degraded"


async def test_case19_a_cold_start_does_not_alert_immediately(
    db, settings, clock, alerter, alert_sender
):
    """Nothing has ticked yet, so the watchdog measures from process start."""
    watchdog = Watchdog(db, settings=settings, clock=clock, alerter=alerter)
    status = await watchdog.check()
    assert status.stalled is False
    assert status.last_tick is None
    assert alert_sender.count() == 0


async def test_case19_an_alert_failure_is_surfaced_not_swallowed(
    db, settings, clock, telemetry, scheduler
):
    """QA 12.4: failing to alert is logged and surfaced, never silent."""
    from wiser.alerts.base import MemoryAlertSender
    from wiser.alerts.service import Alerter

    broken = MemoryAlertSender(fail=True)
    alerter = Alerter(broken, telemetry=telemetry, db=db, clock=clock)
    watchdog = Watchdog(db, settings=settings, clock=clock, alerter=alerter)

    await scheduler.heartbeat(clock.now())
    clock.advance(seconds=settings.watchdog_threshold_seconds + 1)
    await watchdog.check()

    assert alerter.last_error == "simulated alert failure"
    assert telemetry.count(Event.ALERT_RAISED) == 1
    assert telemetry.properties_for(Event.ALERT_RAISED)[0]["delivered"] is False


async def test_ac18_a_failing_webhook_alerts_and_leaves_the_queue_intact(
    db,
    settings,
    clock,
    telemetry,
    alerter,
    alert_sender,
    telegram_adapter,
    bot_api,
    worker,
    ingestor,
    normaliser,
    text_update,
):
    """AC-18. One email, and not a single outbound message marked failed."""
    from wiser.config import TransportMode
    from wiser.models import Transport

    webhook_settings = settings.model_copy(update={"transport_mode": TransportMode.WEBHOOK})
    scheduler = Scheduler(
        db,
        settings=webhook_settings,
        clock=clock,
        telemetry=telemetry,
        adapter=telegram_adapter,
        alerter=alerter,
    )

    # A reply is sitting in the outbox when the webhook starts failing.
    await ingestor.ingest_committed(
        normaliser.normalise(text_update(12001)), transport=Transport.WEBHOOK
    )
    clock.advance(seconds=settings.debounce_seconds)
    await worker.run_once()
    assert await db.fetchval("select status from outbox") == "queued"

    await telegram_adapter.set_webhook("https://wiser.example/telegram/webhook")
    for update_id in range(12101, 12106):
        bot_api.queue_update(bot_api.text_update(update_id, sender_id=424242, text="held"))
    bot_api.last_error_date = int(clock.now().timestamp())
    bot_api.last_error_message = "Connection timed out"

    # One unhealthy observation is noise. The configured streak is what turns
    # it into a fault, so the first tick must stay quiet.
    await scheduler.check_transport_health(clock.now())
    assert alert_sender.count(AlertType.WEBHOOK_UNHEALTHY) == 0

    clock.advance(seconds=settings.scheduler_tick_seconds)
    await scheduler.check_transport_health(clock.now())
    assert alert_sender.count(AlertType.WEBHOOK_UNHEALTHY) == 1
    assert telemetry.count(Event.WEBHOOK_HEALTH_CHANGED) == 1

    # Still failing a tick later. One condition, one alert.
    clock.advance(seconds=settings.scheduler_tick_seconds)
    await scheduler.check_transport_health(clock.now())
    assert alert_sender.count(AlertType.WEBHOOK_UNHEALTHY) == 1

    # The queue is untouched. Nothing failed, nothing died.
    row = await db.fetchrow("select status, attempts from outbox")
    assert row["status"] == "queued"
    assert row["attempts"] == 0
    assert await db.fetchval("select count(*) from outbox where status = 'dead'") == 0

    # The alert names the 24 hour deadline, because that is the actionable part.
    body = alert_sender.alerts[0].body
    assert "24 hours" in body
    assert "drain" in body.lower()


async def test_ac18_polling_mode_does_not_poll_webhook_health(
    db, settings, clock, telemetry, alerter, alert_sender, telegram_adapter
):
    """No webhook is registered in polling mode, so asking would alert falsely."""
    scheduler = Scheduler(
        db,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        adapter=telegram_adapter,
        alerter=alerter,
    )
    assert settings.transport_mode == "polling"

    for _ in range(5):
        assert await scheduler.check_transport_health(clock.now()) is None
        clock.advance(seconds=settings.scheduler_tick_seconds)

    assert alert_sender.count() == 0
