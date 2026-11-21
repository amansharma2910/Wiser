"""The outbox sender.

M11 is the requirement that cannot be fully satisfied, and this module is
where that shows. The Bot API offers no idempotency key and no way for a bot
to read back its own sent messages, so a process death between dispatching
sendMessage and recording the returned message_id leaves an outcome that is
permanently unknowable.

ADR 0005 chose the policy: prefer redelivery over silent loss. A row left in
``sending`` past the recovery threshold is sent again. The harm is asymmetric.
A duplicated lesson is mildly annoying; a lost lesson is a missed session that
the nudge policy escalates against the user.

The window is narrowed to a single network round trip by committing
``sending`` immediately before the call and recording the result immediately
after. It is not closed, because it cannot be.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

from wiser.alerts.base import AlertType
from wiser.alerts.service import Alerter
from wiser.backoff import backoff_delay
from wiser.channels.base import ChannelAdapter, ChannelAuthError, ChannelError
from wiser.clock import Clock
from wiser.config import Settings
from wiser.db import Database
from wiser.faults import FaultPoint, crash_if_armed
from wiser.logging import get_logger, reset_correlation_id, set_correlation_id
from wiser.models import MessageReason, OutboundMessage, OutboxStatus
from wiser.outbox_state import assert_transition
from wiser.repository import (
    claim_next_outbox,
    due_queued_outbox,
    mark_outbox_dead,
    mark_outbox_retry,
    mark_outbox_sent,
    next_held_slot,
    requeue_ambiguous,
    requeue_without_consuming_attempt,
    reschedule_outbox,
    stuck_sending_rows,
)
from wiser.state_keys import CHANNEL_AUTH_FAILED_ALERTED
from wiser.telemetry.base import Event, Telemetry

log = get_logger(__name__)


class Sender:
    def __init__(
        self,
        db: Database,
        adapter: ChannelAdapter,
        *,
        settings: Settings,
        clock: Clock,
        telemetry: Telemetry,
        alerter: Alerter | None = None,
    ) -> None:
        self._db = db
        self._adapter = adapter
        self._settings = settings
        self._clock = clock
        self._telemetry = telemetry
        self._alerter = alerter
        self._stopping = asyncio.Event()

    # ------------------------------------------------------------ the loop

    async def run_forever(self) -> None:
        log.info("outbox sender started")
        while not self._stopping.is_set():
            try:
                await self.run_once()
            except Exception as exc:
                log.exception("sender cycle failed", extra={"error_class": type(exc).__name__})
            try:
                await asyncio.wait_for(
                    self._stopping.wait(), timeout=self._settings.sender_poll_seconds
                )
            except TimeoutError:
                pass

    def stop(self) -> None:
        self._stopping.set()

    async def run_once(self) -> bool:
        """Recover, gate on quiet hours, then send at most one message."""
        now = self._clock.now()
        await self.recover_ambiguous(now)

        if self._settings.quiet_hours.is_quiet(now):
            # AC-15 is absolute, so this is a second gate rather than a
            # restatement of the queue-time one. A retry backoff can land
            # inside the window even though the message was queued outside it.
            # ADR 0014 narrows it by exactly one case: a row the worker
            # flagged as a prompt reply to the learner still goes.
            await self._defer_due_messages(now)
            return await self.send_next(now, exempt_only=True)

        return await self.send_next(now)

    # ------------------------------------------------------------ recovery

    async def recover_ambiguous(self, now: datetime) -> int:
        """ADR 0005. Re-send rows whose outcome cannot be determined."""
        async with self._db.acquire() as conn:
            stuck = await stuck_sending_rows(
                conn,
                now=now,
                threshold_seconds=self._settings.ambiguous_send_recovery_seconds,
            )
        if not stuck:
            return 0

        for row in stuck:
            seconds_in_sending = int((now - row["sending_since"]).total_seconds())
            async with self._db.transaction() as conn:
                send_after, held = await self._schedule_for(conn, now)
                await requeue_ambiguous(conn, row["id"], send_after=send_after, held=held)
            log.warning(
                "re-sending a message whose outcome is unknowable",
                extra={
                    "outbox_id": row["id"],
                    "seconds_in_sending": seconds_in_sending,
                    "policy": "adr-0005-prefer-redelivery-over-silent-loss",
                },
            )
            self._telemetry.emit(
                Event.AMBIGUOUS_SEND_RESENT,
                {"outbox_id": row["id"], "seconds_in_sending": seconds_in_sending},
            )
        return len(stuck)

    async def _defer_due_messages(self, now: datetime) -> int:
        """Push anything due during quiet hours to the paced release queue."""
        quiet_hours = self._settings.quiet_hours
        window_end = quiet_hours.window_end(now)
        deferred = 0
        async with self._db.transaction() as conn:
            due = await due_queued_outbox(conn, now=now)
            for row in due:
                slot = await next_held_slot(
                    conn,
                    window_end=window_end,
                    release_rate_seconds=self._settings.quiet_hours_release_rate_seconds,
                )
                await reschedule_outbox(conn, row["id"], send_after=slot, held=True)
                deferred += 1
        if deferred:
            log.info(
                "held messages for quiet hours",
                extra={"count": deferred, "window_end": window_end.isoformat()},
            )
            self._telemetry.emit(Event.QUIET_HOURS_HELD, {"window_end": window_end.isoformat()})
        return deferred

    # ---------------------------------------------------------------- send

    async def send_next(self, now: datetime | None = None, *, exempt_only: bool = False) -> bool:
        now = now or self._clock.now()
        async with self._db.transaction() as conn:
            row = await claim_next_outbox(conn, now=now, exempt_only=exempt_only)
        if row is None:
            return False

        token = set_correlation_id(row["correlation_id"])
        try:
            return await self._dispatch(row, now)
        finally:
            reset_correlation_id(token)

    async def _dispatch(self, row, now: datetime) -> bool:
        message = OutboundMessage(
            target=row["target"],
            body=row["body"],
            reason=MessageReason(row["reason"]),
            idempotency_key=row["idempotency_key"],
        )
        if not self._valid_target(message):
            async with self._db.transaction() as conn:
                await mark_outbox_dead(
                    conn, row["id"], error="recipient is not allowlisted", now=now
                )
            self._telemetry.emit(
                Event.DEAD_LETTER_CREATED,
                {
                    "object_type": "message",
                    "attempts": row["attempts"],
                    "error_class": "recipient_not_allowlisted",
                },
            )
            return False

        try:
            result = await self._adapter.send(message)
        except ChannelAuthError as exc:
            await self._handle_auth_failure(row, exc)
            return False
        except ChannelError as exc:
            await self._handle_failure(row, exc)
            return False

        # Manual test 7. The window this opens is exactly the one ADR 0005
        # says is unknowable: the send landed, and we are about to forget it.
        crash_if_armed(self._settings.fault_injection, FaultPoint.CRASH_AFTER_SEND)

        sent_at = self._clock.now()
        assert_transition(OutboxStatus.SENDING, OutboxStatus.SENT)
        async with self._db.transaction() as conn:
            await mark_outbox_sent(
                conn, row["id"], provider_message_id=result.provider_message_id, now=sent_at
            )

        latency_ms = int((sent_at - now).total_seconds() * 1000)
        queued_duration_ms = int((sent_at - row["created_at"]).total_seconds() * 1000)
        log.info(
            "message sent",
            extra={
                "outbox_id": row["id"],
                "attempts": row["attempts"],
                "latency_ms": latency_ms,
            },
        )
        self._telemetry.emit(
            Event.MESSAGE_SENT,
            {
                "attempts": row["attempts"],
                "latency_ms": latency_ms,
                "queued_duration_ms": queued_duration_ms,
            },
        )
        self._assert_not_quiet(sent_at, exempt=bool(row.get("quiet_hours_exempt")))
        return True

    def _assert_not_quiet(self, sent_at: datetime, *, exempt: bool = False) -> None:
        """AC-15. A post-send assertion that should never fire, except for a
        row ADR 0014 exempted, which is the only send it permits inside the
        window."""
        if exempt:
            return
        if self._settings.quiet_hours.is_quiet(sent_at):
            local = self._settings.quiet_hours.to_local(sent_at)
            log.error("quiet hours violated", extra={"sent_at_local": local.isoformat()})
            self._telemetry.emit(Event.QUIET_HOURS_VIOLATED, {"sent_at_local": local.isoformat()})

    # ------------------------------------------------------------ failures

    async def _handle_failure(self, row, exc: ChannelError) -> None:
        attempts = row["attempts"]
        error_class = type(exc).__name__
        now = self._clock.now()

        if attempts > self._settings.outbox_max_retries:
            assert_transition(OutboxStatus.SENDING, OutboxStatus.DEAD)
            async with self._db.transaction() as conn:
                await mark_outbox_dead(conn, row["id"], error=str(exc), now=now)
            log.error(
                "message moved to dead letter",
                extra={"outbox_id": row["id"], "attempts": attempts},
            )
            self._telemetry.emit(
                Event.MESSAGE_FAILED,
                {"attempts": attempts, "error_class": error_class, "dead_lettered": True},
            )
            self._telemetry.emit(
                Event.DEAD_LETTER_CREATED,
                {"object_type": "message", "attempts": attempts, "error_class": error_class},
            )
            if self._alerter is not None:
                await self._alerter.raise_alert(
                    AlertType.DEAD_LETTER,
                    "Wiser: outbound message moved to dead letter",
                    (
                        f"Outbox row {row['id']} failed {attempts} times "
                        f"({error_class}) and will not be retried."
                    ),
                )
            return

        delay = backoff_delay(
            attempts,
            self._settings.outbox_backoff_schedule,
            jitter=self._settings.outbox_backoff_jitter,
        )
        assert_transition(OutboxStatus.SENDING, OutboxStatus.QUEUED)
        async with self._db.transaction() as conn:
            send_after, held = await self._schedule_for(conn, now, delay_seconds=delay)
            await mark_outbox_retry(
                conn, row["id"], send_after=send_after, error=str(exc), now=now, held=held
            )
        log.warning(
            "message send failed, retrying",
            extra={
                "outbox_id": row["id"],
                "attempts": attempts,
                "error_class": error_class,
                "retry_in_s": round(delay, 1),
            },
        )
        self._telemetry.emit(
            Event.MESSAGE_FAILED,
            {"attempts": attempts, "error_class": error_class, "dead_lettered": False},
        )

    async def _handle_auth_failure(self, row, exc: ChannelAuthError) -> None:
        """A revoked token leaves the queue intact, per the failure table."""
        now = self._clock.now()
        delay = float(self._settings.outbox_backoff_schedule[-1])
        async with self._db.transaction() as conn:
            send_after, held = await self._schedule_for(conn, now, delay_seconds=delay)
            await requeue_without_consuming_attempt(
                conn, row["id"], send_after=send_after, error=str(exc), held=held
            )
        log.error("channel rejected the credential", extra={"outbox_id": row["id"]})
        self._telemetry.emit(
            Event.MESSAGE_FAILED,
            {
                "attempts": row["attempts"],
                "error_class": "ChannelAuthError",
                "dead_lettered": False,
            },
        )
        if self._alerter is not None:
            await self._alerter.raise_on_transition(
                CHANNEL_AUTH_FAILED_ALERTED,
                unhealthy=True,
                alert_type=AlertType.CHANNEL_AUTH_FAILED,
                subject="Wiser: the bot token was rejected",
                body=(
                    "The channel returned an authentication error. Nothing can be sent "
                    "or received until a new token is issued. Queued messages are "
                    "retained and updates are held by Telegram for 24 hours."
                ),
            )

    # ------------------------------------------------------------- helpers

    async def _schedule_for(
        self, conn, now: datetime, *, delay_seconds: float = 0.0
    ) -> tuple[datetime, bool]:
        """When a message should next be attempted, respecting quiet hours."""
        target = now + timedelta(seconds=delay_seconds)
        quiet_hours = self._settings.quiet_hours
        if not quiet_hours.is_quiet(target):
            return target, False
        window_end = quiet_hours.window_end(target)
        slot = await next_held_slot(
            conn,
            window_end=window_end,
            release_rate_seconds=self._settings.quiet_hours_release_rate_seconds,
        )
        return slot, True

    def _valid_target(self, message: OutboundMessage) -> bool:
        if message.reason is MessageReason.ALERT:
            return True
        try:
            target = int(message.target)
        except (TypeError, ValueError):
            return False
        if not self._settings.telegram_allowlist:
            return True
        return target in self._settings.telegram_allowlist
