"""End to end behaviour: AC-1, AC-3 and AC-22.

AC-1's pass condition names the real Bot API, which is manual test 1. This is
the automated half: the full chain from an inbound update to a delivered
message, driven through the production Telegram adapter against an in-memory
Bot API, so the send path is the real one.
"""

from __future__ import annotations

import pytest

from wiser.ingest import POLLING_OFFSET_KEY
from wiser.repository import get_state, health_counts, insert_timer
from wiser.sender.service import Sender
from wiser.telemetry.base import Event
from wiser.transport.polling import PollingTransport

pytestmark = pytest.mark.integration


@pytest.fixture
def polling(telegram_adapter, db, ingestor, settings, clock) -> PollingTransport:
    return PollingTransport(
        telegram_adapter, db=db, ingestor=ingestor, settings=settings, clock=clock
    )


@pytest.fixture
def live_sender(db, telegram_adapter, settings, clock, telemetry, alerter) -> Sender:
    return Sender(
        db,
        telegram_adapter,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        alerter=alerter,
    )


# ------------------------------------------------------------------ AC-1


async def test_ac1_a_message_produces_a_reply_end_to_end(
    db, bot_api, polling, worker, live_sender, clock, settings, telemetry
):
    """One inbound event, one run logged, one outbound message delivered."""
    bot_api.queue_update(bot_api.text_update(11001, sender_id=424242, text="hello wiser"))

    assert len(await polling.poll_once(timeout=0)) == 1
    clock.advance(seconds=settings.debounce_seconds)
    run_id = await worker.run_once()
    assert run_id is not None
    assert await live_sender.run_once() is True

    assert await db.fetchval("select count(*) from events") == 1
    assert await db.fetchval("select status from events") == "done"
    assert await db.fetchval("select count(*) from runs where status = 'completed'") == 1
    assert await db.fetchval("select status from outbox") == "sent"

    assert len(bot_api.sent) == 1
    assert bot_api.sent[0]["chat_id"] == "424242"
    assert bot_api.sent[0]["text"] == "Wiser received: hello wiser"
    assert await db.fetchval("select provider_message_id from outbox") is not None

    for event in (
        Event.EVENT_RECEIVED,
        Event.RUN_STARTED,
        Event.RUN_COMPLETED,
        Event.MESSAGE_QUEUED,
        Event.MESSAGE_SENT,
    ):
        assert telemetry.count(event) == 1, f"{event} should have fired exactly once"


async def test_ac1_the_run_record_carries_the_phase_two_cost_columns(
    db, bot_api, polling, worker, clock, settings, telemetry
):
    """The tracking plan's unit economics: present from the first migration, null now."""
    bot_api.queue_update(bot_api.text_update(11002, sender_id=424242, text="hi"))
    await polling.poll_once(timeout=0)
    clock.advance(seconds=settings.debounce_seconds)
    run_id = await worker.run_once()

    row = await db.fetchrow(
        "select model, tokens_in, tokens_out, cost_usd from runs where id = $1", run_id
    )
    assert dict(row) == {
        "model": None,
        "tokens_in": None,
        "tokens_out": None,
        "cost_usd": None,
    }
    completed = telemetry.properties_for(Event.RUN_COMPLETED)[0]
    assert completed["model"] is None
    assert completed["cost_usd"] is None


async def test_ac1_a_timer_command_schedules_a_follow_up(
    db, bot_api, polling, worker, live_sender, clock, settings, telemetry, scheduler
):
    """M8's follow-up timer path, exercised by the placeholder handler."""
    bot_api.queue_update(bot_api.text_update(11003, sender_id=424242, text="/timer 120"))
    await polling.poll_once(timeout=0)
    clock.advance(seconds=settings.debounce_seconds)
    await worker.run_once()
    await live_sender.run_once()

    assert await db.fetchval("select count(*) from timers where status = 'pending'") == 1
    assert telemetry.count(Event.TIMER_SCHEDULED) == 1
    assert telemetry.properties_for(Event.TIMER_SCHEDULED)[0]["lead_time_s"] == 120
    assert "Timer set for 120 seconds" in bot_api.sent[0]["text"]

    # The timer fires, the worker runs again, and the check-in goes out.
    clock.advance(seconds=121)
    assert await scheduler.fire_due_timers(clock.now()) == 1
    clock.advance(seconds=settings.debounce_seconds)
    await worker.run_once()
    await live_sender.run_once()

    assert len(bot_api.sent) == 2
    assert bot_api.sent[1]["text"] == "Timer fired: checkin."


# ------------------------------------------------------------------ AC-3


async def test_ac3_polling_does_not_advance_the_offset_past_an_unstored_update(
    db, bot_api, polling, monkeypatch
):
    """The offset is the acknowledgement, so it cannot outrun the data.

    The insert and the offset advance share one transaction, so a failure
    anywhere in that transaction rolls both back and Telegram redelivers.
    """
    bot_api.queue_update(bot_api.text_update(11101, sender_id=424242, text="hello"))

    import wiser.transport.polling as polling_module

    async def explode(*args, **kwargs):
        raise RuntimeError("storage went away mid transaction")

    monkeypatch.setattr(polling_module, "set_state", explode)
    with pytest.raises(RuntimeError):
        await polling.poll_once(timeout=0)

    assert await db.fetchval("select count(*) from events") == 0
    async with db.acquire() as conn:
        assert await get_state(conn, POLLING_OFFSET_KEY) is None

    # Recovery: Telegram still has the update, and the next poll gets it.
    monkeypatch.undo()
    assert len(await polling.poll_once(timeout=0)) == 1
    assert await db.fetchval("select count(*) from events") == 1


async def test_ac3_the_webhook_acknowledges_only_after_the_commit(db, client, text_update):
    """A 200 means the row is durable, which is what stops Telegram retrying."""
    response = await client.post("/telegram/webhook", json=text_update(11201))

    assert response.status_code == 200
    assert response.json()["outcome"] == "accepted"
    # Read through a different pooled connection: the row is committed, not
    # merely visible inside the writing transaction.
    assert await db.fetchval("select count(*) from events where update_id = $1", 11201) == 1


async def test_ac3_a_bad_secret_token_is_rejected_before_anything_is_stored(
    db, settings, clock, telemetry, normaliser, text_update, alerter
):
    import httpx

    from wiser.api.app import create_app
    from wiser.api.watchdog import Watchdog
    from wiser.ingest import Ingestor

    guarded = settings.model_copy(update={"webhook_secret_token": "shared-secret"})
    ingestor = Ingestor(db, settings=guarded, clock=clock, telemetry=telemetry)
    app = create_app(
        db=db,
        settings=guarded,
        clock=clock,
        ingestor=ingestor,
        adapter=normaliser,
        watchdog=Watchdog(db, settings=guarded, clock=clock, alerter=alerter),
        alerter=alerter,
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://wiser.test") as c:
        bad = await c.post("/telegram/webhook", json=text_update(11301))
        good = await c.post(
            "/telegram/webhook",
            json=text_update(11302),
            headers={"X-Telegram-Bot-Api-Secret-Token": "shared-secret"},
        )

    assert bad.status_code == 403
    assert good.status_code == 200
    assert await db.fetchval("select count(*) from events") == 1


async def test_ac3_a_malformed_body_is_rejected_without_a_retry_loop(client):
    response = await client.post(
        "/telegram/webhook", content=b"not json", headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 400

    # A well formed body that is not an update is acknowledged, because
    # retrying it could never succeed.
    ignored = await client.post("/telegram/webhook", json={"hello": "world"})
    assert ignored.status_code == 200
    assert ignored.json()["outcome"] == "ignored"


# ----------------------------------------------------------------- AC-22


async def test_ac22_the_health_endpoint_matches_direct_database_queries(
    db, client, bot_api, polling, worker, clock, settings
):
    """AC-22. A health endpoint that can disagree with the database is worse than none."""
    for update_id in (11401, 11402, 11403):
        bot_api.queue_update(bot_api.text_update(update_id, sender_id=424242, text="hi"))
    await polling.poll_once(timeout=0)
    async with db.transaction() as conn:
        await insert_timer(conn, kind="checkin", due_at=clock.now(), now=clock.now())

    body = (await client.get("/health")).json()
    async with db.acquire() as conn:
        counts = await health_counts(conn, now=clock.now())

    assert body["inbox_depth"] == counts["inbox_depth"] == 3
    assert body["outbox_depth"] == counts["outbox_depth"] == 0
    assert body["due_timers"] == counts["due_timers"] == 1
    assert body["pending_timers"] == counts["pending_timers"] == 1
    assert body["last_run"] is None
    assert body["transport"] == "polling"

    clock.advance(seconds=settings.debounce_seconds)
    await worker.run_once()

    after = (await client.get("/health")).json()
    async with db.acquire() as conn:
        after_counts = await health_counts(conn, now=clock.now())
        last_run = await db.fetchval(
            "select finished_at from runs where status = 'completed' order by finished_at desc"
        )

    assert after["inbox_depth"] == after_counts["inbox_depth"] == 0
    assert after["outbox_depth"] == after_counts["outbox_depth"] == 3
    assert after["last_run"] == last_run.isoformat()


async def test_ac22_health_reports_dead_letters_and_held_messages(
    db,
    client,
    bot_api,
    polling,
    worker,
    live_sender,
    clock,
    quiet_settings,
    telemetry,
    alerter,
):
    """S4's fields exist so a degraded system is legible without psql."""
    from wiser.worker.service import Worker

    night_worker = Worker(
        db, settings=quiet_settings, clock=clock, telemetry=telemetry, alerter=alerter
    )
    from datetime import UTC, datetime

    clock.set(datetime(2026, 11, 19, 2, 0, tzinfo=UTC))
    bot_api.queue_update(bot_api.text_update(11501, sender_id=424242, text="night"))
    await polling.poll_once(timeout=0)
    clock.advance(seconds=quiet_settings.debounce_seconds)
    await night_worker.run_once()

    body = (await client.get("/health")).json()
    assert body["held_messages"] == 1
    assert body["outbox_depth"] == 1
    assert body["dead_messages"] == 0
    assert body["dead_events"] == 0


async def test_ac22_health_exposes_the_webhook_backlog(
    db, client, telegram_adapter, bot_api, settings, clock, telemetry, alerter
):
    """M14 and S4. The replacement for session health."""
    from wiser.config import TransportMode
    from wiser.scheduler.service import Scheduler

    webhook_settings = settings.model_copy(update={"transport_mode": TransportMode.WEBHOOK})
    webhook_scheduler = Scheduler(
        db,
        settings=webhook_settings,
        clock=clock,
        telemetry=telemetry,
        adapter=telegram_adapter,
        alerter=alerter,
    )

    await telegram_adapter.set_webhook("https://wiser.example/telegram/webhook")
    for update_id in range(11601, 11604):
        bot_api.queue_update(bot_api.text_update(update_id, sender_id=424242, text="held"))
    bot_api.last_error_date = int(clock.now().timestamp())
    bot_api.last_error_message = "Connection timed out"

    await webhook_scheduler.check_transport_health(clock.now())

    body = (await client.get("/health")).json()
    assert body["webhook"]["pending_update_count"] == 3
    assert body["webhook"]["last_error_message"] == "Connection timed out"


# ------------------------------------------------- the live verify harness


async def test_the_live_verifier_reports_a_healthy_chain(
    db, bot_api, telegram_adapter, polling, worker, live_sender, clock, settings
):
    """`wiser verify-live` drives the real Bot API once a token exists.

    Here it runs against the in-memory Bot API, with the human step stubbed
    by queueing the update the person would have sent. That proves the
    harness asserts the right things; it cannot prove a real round trip,
    which is the point of the human step.
    """
    from wiser.verify import LiveVerifier

    async def send_the_message(_text: str) -> None:
        bot_api.queue_update(
            bot_api.text_update(13001, sender_id=424242, text="hello from a human")
        )
        await polling.poll_once(timeout=0)
        clock.advance(seconds=settings.debounce_seconds)
        await worker.run_once()
        await live_sender.run_once()

    verifier = LiveVerifier(
        db,
        telegram_adapter,
        settings=settings,
        clock=clock,
        timeout_seconds=5,
        poll_seconds=0.05,
        # Timer accuracy is proved by automated test case 17 and by the real
        # clock soak. The live check waits on a scheduler tick that this test
        # deliberately does not start.
        check_timer=False,
    )

    captured: list[str] = []

    async def prompt(text: str) -> None:
        # Stand in for the person. The harness waits on this exact action,
        # which is the one step a bot cannot perform for itself.
        captured.append(text)
        await send_the_message(text)

    report = await verifier.run(prompt=prompt)

    names = {check.name: check for check in report.checks}
    assert names["credential"].passed
    assert names["AC-1 inbound"].passed
    assert names["AC-1 sender"].passed
    assert names["AC-1 run"].passed
    assert names["AC-1 reply"].passed
    assert names["AC-2"].passed
    assert any("second Telegram account" in note for note in report.skipped)
    assert any("public HTTPS endpoint" in note for note in report.skipped)
    assert captured, "the harness must tell the person what to do"


async def test_the_live_verifier_fails_loudly_on_a_bad_credential(db, settings, clock, bot_api):
    """A wrong token must be the first thing it reports, not a later symptom."""
    from wiser.channels.telegram import TelegramAdapter
    from wiser.verify import LiveVerifier

    bot_api.unauthorised = True
    adapter = TelegramAdapter(bot_api.token, client=bot_api.client())
    verifier = LiveVerifier(
        db, adapter, settings=settings, clock=clock, timeout_seconds=1, poll_seconds=0.05
    )

    report = await verifier.run(prompt=lambda _text: None)

    assert report.passed is False
    assert len(report.checks) == 1
    assert report.checks[0].name == "credential"


async def test_the_live_verifier_refuses_to_run_against_the_fake_adapter(
    db, settings, clock, adapter
):
    """QA 12.2. Verifying the real API against a fake proves nothing.

    Without a configured token the factory falls back to the fake adapter,
    which is right for local development and wrong here. The harness has to
    say so rather than producing a green report nobody should trust.
    """
    from wiser.verify import LiveVerifier

    verifier = LiveVerifier(
        db, adapter, settings=settings, clock=clock, timeout_seconds=1, poll_seconds=0.05
    )
    report = await verifier.run(prompt=lambda _text: None)

    assert report.passed is False
    assert len(report.checks) == 1
    assert report.checks[0].name == "channel"
    assert "WISER_TELEGRAM_BOT_TOKEN" in report.checks[0].detail
