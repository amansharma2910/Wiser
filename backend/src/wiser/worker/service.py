"""The agent worker.

M8, M9, M15 and M16 all land here, and the transaction boundaries are the
whole design:

* The claim commits on its own, so a crash leaves the batch claimed with a
  lease rather than rolling the claim away. That is what makes AC-9's
  reclaim-after-expiry observable at all.
* The outbox write, the timer write, the event completion and the run record
  commit together, so a run that dies partway leaves no half-applied state.
  A retry gets a fresh run ID, fresh idempotency keys, and produces exactly
  one outbound message in total, which is AC-8.
* At most one run executes at a time, enforced by a Postgres advisory lock
  held on a dedicated connection. The lock, not the lease, is what prevents
  concurrent runs, which is why ADR 0006 can call the lease length
  non-critical.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from wiser.alerts.base import AlertType
from wiser.alerts.service import Alerter
from wiser.backoff import backoff_delay
from wiser.clock import Clock
from wiser.config import Settings
from wiser.db import Database
from wiser.debounce import ready_to_claim
from wiser.faults import FaultPoint, crash_if_armed
from wiser.ids import idempotency_key, new_run_id
from wiser.logging import get_logger, reset_correlation_id, set_correlation_id
from wiser.models import (
    EventRecord,
    EventSource,
    MessageReason,
    OutboundMessage,
    RunStatus,
)
from wiser.repository import (
    apply_domain_write,
    claim_batch,
    complete_events,
    count_reclaimable,
    dead_letter_exhausted_events,
    fail_orphaned_runs,
    finish_run,
    insert_outbox,
    insert_timer,
    newest_pending_created_at,
    next_held_slot,
    release_events,
    run_spend,
    start_run,
)
from wiser.telemetry.base import Event, Telemetry
from wiser.worker.handler import Handler

log = get_logger(__name__)


@dataclass(frozen=True)
class RunSpend:
    """What one run cost, for the ``runs`` columns and the run_completed event."""

    model: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    cost_usd: Decimal | None = None

    @property
    def telemetry(self) -> dict[str, object]:
        return {
            "model": self.model,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "cost_usd": float(self.cost_usd) if self.cost_usd is not None else None,
        }


class Worker:
    def __init__(
        self,
        db: Database,
        *,
        settings: Settings,
        clock: Clock,
        telemetry: Telemetry,
        alerter: Alerter | None = None,
        handler=None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._clock = clock
        self._telemetry = telemetry
        self._alerter = alerter
        # A handler with no planner is the Phase 1 behaviour, which is what
        # lets a worker be constructed with no vendor credential at all. The
        # composition roots inject one that has a planner.
        self._handler = handler or Handler().handle
        self._stopping = asyncio.Event()

    # ------------------------------------------------------------ the loop

    async def run_forever(self) -> None:
        log.info("worker started")
        while not self._stopping.is_set():
            try:
                await self.run_once()
            except Exception as exc:
                log.exception("worker cycle failed", extra={"error_class": type(exc).__name__})
            try:
                await asyncio.wait_for(
                    self._stopping.wait(), timeout=self._settings.worker_poll_seconds
                )
            except TimeoutError:
                pass

    def stop(self) -> None:
        self._stopping.set()

    # ------------------------------------------------------------- one run

    async def run_once(self) -> uuid.UUID | None:
        """Take the lock and run a batch, if there is one. Returns the run ID."""
        async with self._db.advisory_lock(self._settings.advisory_lock_key) as acquired:
            if not acquired:
                # AC-7. Another run holds the lock. Doing nothing is correct.
                return None
            return await self._run_locked()

    async def _run_locked(self) -> uuid.UUID | None:
        now = self._clock.now()
        await self._sweep_dead_letters(now)

        if not await self._ready_to_claim(now):
            return None

        run_id = new_run_id()
        async with self._db.transaction() as conn:
            events = await claim_batch(
                conn,
                run_id=run_id,
                now=now,
                lease_seconds=self._settings.claim_lease_seconds,
            )
            if not events:
                return None
            correlation_id = self._correlation_for(events, run_id)
            trigger = (
                "message" if any(e.source is EventSource.TELEGRAM for e in events) else "timer"
            )
            await start_run(
                conn,
                run_id=run_id,
                trigger=trigger,
                batch_size=len(events),
                correlation_id=correlation_id,
                now=now,
            )
            orphans = sorted({e.previous_run for e in events if e.previous_run} - {run_id})
            reclaimed = await fail_orphaned_runs(conn, list(orphans), now=now) if orphans else []

        token = set_correlation_id(correlation_id)
        try:
            for orphan in reclaimed:
                log.warning("reclaimed a batch from a dead run", extra={"dead_run": str(orphan)})
                self._telemetry.emit(
                    Event.RUN_FAILED,
                    {"run_id": str(orphan), "error_class": "lease_expired", "reclaimed": True},
                )

            log.info(
                "run claimed batch",
                extra={
                    "run_id": str(run_id),
                    "batch_size": len(events),
                    "event_ids": [e.id for e in events],
                    # Multi-event batches use the run ID as the correlation
                    # key, so the member IDs are logged once, here, to keep
                    # the chain followable in both directions.
                    "member_correlation_ids": [e.correlation_id for e in events],
                },
            )
            self._telemetry.emit(
                Event.RUN_STARTED,
                {"run_id": str(run_id), "batch_size": len(events), "trigger": trigger},
            )
            return await self._execute(run_id, events, correlation_id, trigger, now)
        finally:
            reset_correlation_id(token)

    async def _execute(
        self,
        run_id: uuid.UUID,
        events: list[EventRecord],
        correlation_id: str,
        trigger: str,
        started_at: datetime,
    ) -> uuid.UUID | None:
        try:
            outcome = await self._handler(
                events,
                clock=self._clock,
                run_id=run_id,
                correlation_id=correlation_id,
            )
        except Exception as exc:  # noqa: BLE001  a handler fault must not lose the batch
            await self._fail_run(run_id, events, exc, started_at)
            return None

        # Manual test 6. The claim is committed, the outcome is not, which is
        # the window the lease exists to recover.
        crash_if_armed(self._settings.fault_injection, FaultPoint.CRASH_BEFORE_COMMIT)

        try:
            queued, timers_set, pending_emits, spend = await self._commit(
                run_id, events, outcome, correlation_id, started_at
            )
        except Exception as exc:  # noqa: BLE001  commit failures are recoverable
            await self._fail_run(run_id, events, exc, started_at)
            return None

        for event, properties in pending_emits:
            self._telemetry.emit(event, properties)
        for callback in outcome.after_commit:
            try:
                callback()
            except Exception:
                log.exception("an after-commit callback failed")

        finished = self._clock.now()
        duration_ms = int((finished - started_at).total_seconds() * 1000)
        log.info(
            "run completed",
            extra={
                "run_id": str(run_id),
                "duration_ms": duration_ms,
                "events_processed": len(events),
                "messages_queued": queued,
                "timers_set": timers_set,
            },
        )
        self._telemetry.emit(
            Event.RUN_COMPLETED,
            {
                "run_id": str(run_id),
                "duration_ms": duration_ms,
                "events_processed": len(events),
                "messages_queued": queued,
                "timers_set": timers_set,
                # Null throughout Phase 1 by design, and real from Phase 2.
                # The columns and the properties existed from the first
                # migration, so this phase needed no schema change for them.
                **spend.telemetry,
            },
        )
        return run_id

    async def _commit(
        self,
        run_id: uuid.UUID,
        events: list[EventRecord],
        outcome,
        correlation_id: str,
        started_at: datetime,
    ) -> tuple[int, int, list[tuple[Event, dict]], RunSpend]:
        """M8. One transaction for everything the run produced.

        ADR 0007 decision 5 adds the third list. Domain writes land here,
        alongside the outbox write, the timer write, the event completion and
        the run record, so a planner step either commits whole or not at all.
        They are applied before the events complete, because a write that
        fails must fail the run rather than leave the batch marked done.
        """
        now = self._clock.now()
        quiet_hours = self._settings.quiet_hours
        emits: list[tuple[Event, dict]] = []
        queued = 0

        async with self._db.transaction() as conn:
            for sequence, message in enumerate(outcome.messages):
                if not self._valid_target(message):
                    continue
                key = idempotency_key(run_id, sequence, message.target, message.body)
                send_after = now
                held = False
                exempt = self._exempt(message, now)
                if exempt:
                    # ADR 0014. A reply to the learner's own message, queued
                    # inside the window, goes now and is flagged so the
                    # sender's post-send assertion can tell it from a breach.
                    emits.append(
                        (
                            Event.QUIET_HOURS_EXEMPTED,
                            {"inbound_age_s": int((now - message.in_reply_to_at).total_seconds())},
                        )
                    )
                elif quiet_hours.is_quiet(now):
                    # M12. Held, never dropped, and paced at queue time so the
                    # spacing survives a restart.
                    window_end = quiet_hours.window_end(now)
                    send_after = await next_held_slot(
                        conn,
                        window_end=window_end,
                        release_rate_seconds=self._settings.quiet_hours_release_rate_seconds,
                    )
                    held = True
                    emits.append((Event.QUIET_HOURS_HELD, {"window_end": window_end.isoformat()}))

                outbox_id = await insert_outbox(
                    conn,
                    idempotency_key=key,
                    target=message.target,
                    body=message.body,
                    reason=message.reason,
                    send_after=send_after,
                    held_for_quiet_hours=held,
                    run_id=run_id,
                    correlation_id=correlation_id,
                    now=now,
                    quiet_hours_exempt=exempt,
                )
                if outbox_id is None:
                    # The key already exists. Under the current derivation
                    # this cannot happen inside one run, so it is a defect
                    # signal rather than the ambiguous-send policy case.
                    emits.append((Event.DUPLICATE_DELIVERY_DETECTED, {"detected_by": "constraint"}))
                    continue
                queued += 1
                emits.append(
                    (
                        Event.MESSAGE_QUEUED,
                        {"reason": str(message.reason), "held_for_quiet_hours": held},
                    )
                )

            # Domain writes before the run's own timers: a run that cancels a
            # course's timers and sets a replacement (a snooze, a reschedule)
            # must not cancel the replacement it just set.
            for write in outcome.writes:
                await apply_domain_write(conn, write, now=now)
            timers_set = 0
            for timer in outcome.timers:
                await insert_timer(
                    conn,
                    kind=timer.kind,
                    due_at=timer.due_at,
                    payload=timer.payload,
                    correlation_id=correlation_id,
                    now=now,
                )
                timers_set += 1
                emits.append(
                    (
                        Event.TIMER_SCHEDULED,
                        {
                            "kind": timer.kind,
                            "lead_time_s": int((timer.due_at - now).total_seconds()),
                        },
                    )
                )

            await complete_events(conn, [e.id for e in events], now=now)
            spend = await self._run_spend(conn, run_id)
            await finish_run(
                conn,
                run_id=run_id,
                status=RunStatus.COMPLETED,
                now=now,
                duration_ms=int((now - started_at).total_seconds() * 1000),
                events_processed=len(events),
                messages_queued=queued,
                timers_set=timers_set,
                model=spend.model,
                tokens_in=spend.tokens_in,
                tokens_out=spend.tokens_out,
                cost_usd=spend.cost_usd,
            )
        return queued, timers_set, emits, spend

    async def _run_spend(self, conn, run_id: uuid.UUID) -> RunSpend:
        """What this run spent, read back from the ledger.

        The ledger commits separately, per ADR 0008's amendment, so by the
        time a run finishes its rows are already there. A run that used two
        models records 'mixed' rather than picking one, because a single
        column cannot honestly hold two answers and silently naming one of
        them would make the unit economics wrong in a way nobody would spot.
        """
        row = await run_spend(conn, run_id)
        if row is None or not row["calls"]:
            return RunSpend()
        return RunSpend(
            model=row["model"] if row["models"] == 1 else "mixed",
            tokens_in=row["tokens_in"],
            tokens_out=row["tokens_out"],
            cost_usd=row["cost_usd"],
        )

    # ------------------------------------------------------------- helpers

    async def _ready_to_claim(self, now: datetime) -> bool:
        """M5 and AC-6. Wait out the debounce window before claiming.

        Reclaimable work skips the wait: it is already old, and recovering it
        promptly is the point.
        """
        async with self._db.acquire() as conn:
            newest = await newest_pending_created_at(conn)
            reclaimable = await count_reclaimable(conn, now=now)
        return ready_to_claim(
            now=now,
            newest_pending=newest,
            reclaimable=reclaimable,
            debounce_seconds=self._settings.debounce_seconds,
        )

    def _correlation_for(self, events: list[EventRecord], run_id: uuid.UUID) -> str:
        if len(events) == 1 and events[0].correlation_id:
            return events[0].correlation_id
        return run_id.hex[:16]

    def _exempt(self, message: OutboundMessage, now: datetime) -> bool:
        """ADR 0014 and SE-AC-16. Inside quiet hours, and a reply to an
        inbound message no older than the exemption window."""
        if message.in_reply_to_at is None or not self._settings.quiet_hours.is_quiet(now):
            return False
        window = timedelta(minutes=self._settings.quiet_hours_reply_exemption_minutes)
        return now - message.in_reply_to_at <= window

    def _valid_target(self, message: OutboundMessage) -> bool:
        """Edge case: the system has exactly one legitimate recipient."""
        if message.reason is MessageReason.ALERT:
            return True
        try:
            target = int(message.target)
        except (TypeError, ValueError):
            log.error("refusing a non-numeric outbound target")
            return False
        if self._settings.telegram_allowlist and target not in self._settings.telegram_allowlist:
            log.error("refusing an outbound message to a non-allowlisted recipient")
            return False
        return True

    async def _sweep_dead_letters(self, now: datetime) -> None:
        """C1. Stop retrying an event that has failed too many times."""
        async with self._db.transaction() as conn:
            dead = await dead_letter_exhausted_events(
                conn, now=now, max_attempts=self._settings.event_max_attempts
            )
        for event in dead:
            log.error(
                "event moved to dead letter",
                extra={"event_id": event.id, "attempts": event.attempts},
            )
            self._telemetry.emit(
                Event.DEAD_LETTER_CREATED,
                {
                    "object_type": "event",
                    "attempts": event.attempts,
                    "error_class": "max_attempts_exceeded",
                },
            )
            if self._alerter is not None:
                await self._alerter.raise_alert(
                    AlertType.DEAD_LETTER,
                    "Wiser: event moved to dead letter",
                    f"Event {event.id} failed {event.attempts} times and will not be retried.",
                )

    async def _fail_run(
        self,
        run_id: uuid.UUID,
        events: list[EventRecord],
        exc: BaseException,
        started_at: datetime,
    ) -> None:
        error_class = type(exc).__name__
        log.exception("run failed", extra={"run_id": str(run_id), "error_class": error_class})
        now = self._clock.now()
        try:
            async with self._db.transaction() as conn:
                # ADR 0006 parameter 14. Phase 1 released an event with
                # nothing holding it back, so the next one second poll
                # reclaimed it and five failures consumed the attempt budget
                # in about five seconds. Harmless with a pure handler,
                # dangerous once a vendor call can sit inside one.
                attempt = max(events[0].attempts, 1) if events else 1
                delay = backoff_delay(
                    attempt,
                    self._settings.outbox_backoff_schedule,
                    jitter=self._settings.outbox_backoff_jitter,
                )
                await release_events(
                    conn,
                    [e.id for e in events],
                    available_at=now + timedelta(seconds=delay),
                )
                await finish_run(
                    conn,
                    run_id=run_id,
                    status=RunStatus.FAILED,
                    now=now,
                    duration_ms=int((now - started_at).total_seconds() * 1000),
                    events_processed=0,
                    error_class=error_class,
                )
        except Exception:
            log.exception("could not record the run failure; the lease will recover the batch")
        self._telemetry.emit(
            Event.RUN_FAILED,
            {"run_id": str(run_id), "error_class": error_class, "reclaimed": False},
        )
