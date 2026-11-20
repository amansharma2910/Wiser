"""Automated test cases 10 to 13: the single-run lock, crash recovery, leases
and the ambiguous send.

These are the delivery guarantees ADR 0001 describes as the only thing
standing between this design and a subtle concurrency bug, so they assert
counts rather than absence of errors.
"""

from __future__ import annotations

import asyncio

import pytest

from wiser.channels.fake import SimulatedProcessDeath
from wiser.models import Transport
from wiser.telemetry.base import Event
from wiser.worker.service import Worker

pytestmark = pytest.mark.integration


async def _ingest(ingestor, normaliser, raw):
    update = normaliser.normalise(raw)
    return await ingestor.ingest_committed(update, transport=Transport.POLLING)


# --------------------------------------------------------------- case 10


async def test_case10_only_one_run_holds_the_lock(db, settings):
    """AC-7, directly: a second attempt on the same key fails to acquire."""
    async with db.advisory_lock(settings.advisory_lock_key) as first:
        assert first is True
        async with db.advisory_lock(settings.advisory_lock_key) as second:
            assert second is False, "two sessions acquired the single-run lock"


async def test_case10_two_workers_produce_exactly_one_run(
    db, settings, clock, telemetry, alerter, ingestor, normaliser, text_update
):
    """AC-7. Two workers started concurrently, exactly one run row."""
    await _ingest(ingestor, normaliser, text_update(6001))
    clock.advance(seconds=settings.debounce_seconds)

    workers = [
        Worker(db, settings=settings, clock=clock, telemetry=telemetry, alerter=alerter)
        for _ in range(2)
    ]
    results = await asyncio.gather(*(w.run_once() for w in workers))

    acquired = [r for r in results if r is not None]
    assert len(acquired) == 1
    assert await db.fetchval("select count(*) from runs") == 1
    assert await db.fetchval("select count(*) from outbox") == 1


async def test_case10_a_held_lock_blocks_the_worker_entirely(
    db, settings, worker, ingestor, normaliser, text_update, clock
):
    await _ingest(ingestor, normaliser, text_update(6002))
    clock.advance(seconds=settings.debounce_seconds)

    async with db.advisory_lock(settings.advisory_lock_key) as held:
        assert held is True
        assert await worker.run_once() is None

    assert await db.fetchval("select count(*) from runs") == 0
    # The event is untouched and still claimable once the lock is free.
    assert await db.fetchval("select status from events") == "pending"


# --------------------------------------------------------------- case 11


async def test_case11_a_crash_between_claim_and_completion_completes_once(
    db, settings, worker, ingestor, normaliser, text_update, clock, monkeypatch
):
    """AC-8. Exactly one outbound message in total: not zero, not two.

    The fault is injected after the claim has committed and before the
    outcome commits, which is the window a SIGKILL would land in. A
    BaseException is used so nothing in the worker's ordinary error handling
    catches it: a crash is not an exception the application gets to handle.
    """
    await _ingest(ingestor, normaliser, text_update(6101, text="important"))
    clock.advance(seconds=settings.debounce_seconds)

    async def die(*args, **kwargs):
        raise SimulatedProcessDeath("killed inside the run")

    monkeypatch.setattr(worker, "_commit", die)
    with pytest.raises(SimulatedProcessDeath):
        await worker.run_once()

    # The claim survived the crash; the outcome did not.
    assert await db.fetchval("select status from events") == "claimed"
    assert await db.fetchval("select count(*) from outbox") == 0
    assert await db.fetchval("select status from runs") == "running"

    monkeypatch.undo()
    clock.advance(seconds=settings.claim_lease_seconds + 1)
    run_id = await worker.run_once()

    assert run_id is not None
    assert await db.fetchval("select status from events") == "done"
    assert await db.fetchval("select count(*) from outbox") == 1
    # The dead run is closed out rather than left running forever.
    statuses = await db.fetch("select status from runs order by started_at")
    assert [r["status"] for r in statuses] == ["failed", "completed"]


async def test_case11_a_handler_fault_releases_the_batch_without_duplicating(
    db, settings, clock, telemetry, alerter, ingestor, normaliser, text_update
):
    """A recoverable fault, as distinct from a crash, is retried cleanly."""
    calls = {"n": 0}

    async def flaky(events, *, clock, run_id=None, correlation_id=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient handler fault")
        from wiser.worker.handler import Handler

        return await Handler().handle(events, clock=clock)

    worker = Worker(
        db,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        alerter=alerter,
        handler=flaky,
    )
    await _ingest(ingestor, normaliser, text_update(6102))
    clock.advance(seconds=settings.debounce_seconds)

    assert await worker.run_once() is None
    assert await db.fetchval("select status from events") == "pending"
    assert telemetry.count(Event.RUN_FAILED) == 1

    # ADR 0006 parameter 14. The released event waits out its backoff before
    # the next poll can reclaim it, which is the behaviour Phase 1 lacked.
    assert await worker.run_once() is None
    clock.advance(seconds=settings.outbox_backoff_schedule[0])

    assert await worker.run_once() is not None
    assert await db.fetchval("select count(*) from outbox") == 1


async def test_case11_an_event_that_keeps_failing_becomes_a_dead_letter(
    db, settings, clock, telemetry, alert_sender, alerter, ingestor, normaliser, text_update
):
    """C1. A bounded number of attempts, then a dead state and an alert."""

    async def always_fails(events, *, clock, run_id=None, correlation_id=None):
        raise RuntimeError("permanent handler fault")

    worker = Worker(
        db,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        alerter=alerter,
        handler=always_fails,
    )
    await _ingest(ingestor, normaliser, text_update(6103))
    clock.advance(seconds=settings.debounce_seconds)

    for attempt in range(settings.event_max_attempts + 1):
        await worker.run_once()
        # Each failure pushes the event out by its backoff, so the clock has
        # to carry past it for the next attempt to be reclaimable at all.
        schedule = settings.outbox_backoff_schedule
        clock.advance(seconds=schedule[min(attempt, len(schedule) - 1)] + 1)

    assert await db.fetchval("select status from events") == "dead"
    assert telemetry.count(Event.DEAD_LETTER_CREATED) == 1
    assert alert_sender.count() == 1

    # Dead means dead: another cycle must not pick it up again.
    await worker.run_once()
    assert telemetry.count(Event.DEAD_LETTER_CREATED) == 1


# --------------------------------------------------------------- case 12


async def test_case12_the_lease_holds_until_it_expires(
    db, settings, worker, ingestor, normaliser, text_update, clock, monkeypatch
):
    """AC-9. Not claimable at 4m59s, claimable at 5m01s, against a 5m lease."""
    await _ingest(ingestor, normaliser, text_update(6201))
    clock.advance(seconds=settings.debounce_seconds)

    async def die(*args, **kwargs):
        raise SimulatedProcessDeath("killed inside the run")

    monkeypatch.setattr(worker, "_commit", die)
    with pytest.raises(SimulatedProcessDeath):
        await worker.run_once()
    monkeypatch.undo()

    assert settings.claim_lease_seconds == 300

    clock.advance(seconds=299)
    assert await worker.run_once() is None, "reclaimed one second before the lease expired"
    assert await db.fetchval("select status from events") == "claimed"

    clock.advance(seconds=2)
    assert await worker.run_once() is not None
    assert await db.fetchval("select status from events") == "done"


async def test_case12_reclaim_is_reported_as_a_failed_run(
    db, settings, worker, telemetry, ingestor, normaliser, text_update, clock, monkeypatch
):
    await _ingest(ingestor, normaliser, text_update(6202))
    clock.advance(seconds=settings.debounce_seconds)

    async def die(*args, **kwargs):
        raise SimulatedProcessDeath("killed inside the run")

    monkeypatch.setattr(worker, "_commit", die)
    with pytest.raises(SimulatedProcessDeath):
        await worker.run_once()
    monkeypatch.undo()

    clock.advance(seconds=settings.claim_lease_seconds + 1)
    await worker.run_once()

    reclaimed = [p for p in telemetry.properties_for(Event.RUN_FAILED) if p.get("reclaimed")]
    assert len(reclaimed) == 1
    assert reclaimed[0]["error_class"] == "lease_expired"


# --------------------------------------------------------------- case 13


async def test_case13_an_ambiguous_send_is_retried_and_delivered(
    db, settings, worker, sender, adapter, telemetry, ingestor, normaliser, text_update, clock
):
    """AC-10. The policy case, stated as ADR 0005 states it.

    This criterion deliberately does not assert exactly-once. The Bot API has
    no way for a bot to read back its own sent messages, so after a crash
    inside the send window the outcome is unknowable. The assertion is that
    the message is delivered, accepting a possible duplicate, because a lost
    session is escalated against the user by the nudge policy and a duplicate
    is merely annoying.
    """
    await _ingest(ingestor, normaliser, text_update(6301, text="lesson one"))
    clock.advance(seconds=settings.debounce_seconds)
    await worker.run_once()

    # The send lands, and the process dies before the result is recorded.
    adapter.ambiguous_next = 1
    with pytest.raises(SimulatedProcessDeath):
        await sender.run_once()

    assert len(adapter.sent) == 1, "the fake channel really did deliver it"
    row = await db.fetchrow("select status, sending_since, attempts from outbox")
    assert row["status"] == "sending"
    assert row["sending_since"] is not None

    # Below the recovery threshold, nothing happens. The process might still
    # be alive and mid-call.
    clock.advance(seconds=settings.ambiguous_send_recovery_seconds - 1)
    assert await sender.recover_ambiguous(clock.now()) == 0
    assert await db.fetchval("select status from outbox") == "sending"

    clock.advance(seconds=2)
    await sender.run_once()

    assert await db.fetchval("select status from outbox") == "sent"
    assert len(adapter.sent) == 2, "redelivery is the chosen trade-off, not a failure"
    assert telemetry.count(Event.AMBIGUOUS_SEND_RESENT) == 1
    seconds = telemetry.properties_for(Event.AMBIGUOUS_SEND_RESENT)[0]["seconds_in_sending"]
    assert seconds >= settings.ambiguous_send_recovery_seconds


async def test_case13_redelivery_does_not_consume_the_attempt_budget(
    db, settings, worker, sender, adapter, ingestor, normaliser, text_update, clock
):
    """An unknowable outcome is not evidence that the channel is broken."""
    await _ingest(ingestor, normaliser, text_update(6302))
    clock.advance(seconds=settings.debounce_seconds)
    await worker.run_once()

    adapter.ambiguous_next = 1
    with pytest.raises(SimulatedProcessDeath):
        await sender.run_once()
    attempts_before = await db.fetchval("select attempts from outbox")

    clock.advance(seconds=settings.ambiguous_send_recovery_seconds + 1)
    await sender.recover_ambiguous(clock.now())

    assert await db.fetchval("select attempts from outbox") == attempts_before
    assert await db.fetchval("select status from outbox") == "queued"


async def test_case13_the_send_window_is_one_round_trip(
    db, settings, worker, sender, adapter, ingestor, normaliser, text_update, clock
):
    """M11. ``sending`` is committed before the call and cleared after it."""
    await _ingest(ingestor, normaliser, text_update(6303))
    clock.advance(seconds=settings.debounce_seconds)
    await worker.run_once()

    observed: list[str] = []
    original_send = adapter.send

    async def observe(message):
        observed.append(await db.fetchval("select status from outbox"))
        return await original_send(message)

    adapter.send = observe
    await sender.run_once()

    assert observed == ["sending"], "the state must be durable before the call"
    assert await db.fetchval("select status from outbox") == "sent"
    assert await db.fetchval("select sending_since from outbox") is None
    assert await db.fetchval("select provider_message_id from outbox") is not None
