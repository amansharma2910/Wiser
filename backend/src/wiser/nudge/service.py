"""The nudge owner: fires nudges and applies the ``missed`` pause.

ADR 0018. The session engine sets nudge 1 of each stall (``schedule.arm``);
this owner handles every ``nudge`` timer after that. Three rules, each held
by a criterion:

**Fire-time guard** (decision 4, NP-AC-3, NP-AC-9, NP-AC-13). A timer exits
without effect unless the course is live and active, the session is still
open and waiting on the learner, and its stall anchor is the one the timer
was set against. A pending ``/later`` snooze re-arms the same level after the
snoozed check-in rather than sending.

**Drop, never hold** (decision 5, NP-AC-6, NP-AC-7). The outbox holds a
message until quiet hours end and never drops it, so a nudge that would land
outside its own local day or inside quiet hours is dropped here and logged.

**Degrade, never pause** (ADR 0017 decision 6, NP-AC-8). The model line is
checked against the ceiling first. A failed, slow or unaffordable line means
the template alone, and the course is never paused for spend by a nudge.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field

from wiser.clock import Clock
from wiser.config import Settings
from wiser.db import Database
from wiser.gateway.base import ModelError, SpendCeilingError
from wiser.gateway.service import ModelGateway
from wiser.logging import get_logger
from wiser.models import (
    CourseStatus,
    DomainOp,
    DomainWrite,
    EventRecord,
    LearningSession,
    LearningStep,
    MessageReason,
    PauseReason,
    TaskSlot,
    TimerRequest,
)
from wiser.nudge.policy import NudgePolicy, anchor_day, get_policy
from wiser.nudge.schedule import NUDGE_TIMER_KIND, stall_key
from wiser.owner_support import OwnerBase, OwnerContext, instant
from wiser.planner.files import CourseFiles
from wiser.repository import course_topics, pending_reminder, stall_nudges
from wiser.session import entries
from wiser.telemetry.base import Event, Telemetry

log = get_logger(__name__)

# The steps at which a session waits on the learner. While Wiser is writing a
# lesson or grading, nothing is stalled (a vendor outage is not the learner's).
_WAITING = {LearningStep.CHECKIN, LearningStep.QUESTION}
_BUSY_RETRY = timedelta(hours=1)
REPLAN_TIMER_KIND = "replan"
SESSION_TIMER_KIND = "session"

PAUSE_NOTICE = (
    "I have paused your {concept} course because three days passed without progress on "
    "session {session}. Nothing is lost. Send /resume when you are ready, and I will "
    "pick up where you left off and suggest a plan for the days that are left."
)


class NudgeLine(BaseModel):
    line: str = Field(max_length=240)


NUDGE_LINE_SYSTEM = (
    "You write one short, warm sentence that makes a learner want to return to a study "
    "session. Mention the topic concretely. No guilt, no pressure, no emoji. At most 25 words."
)


class Nudger(OwnerBase):
    def __init__(
        self,
        *,
        db: Database,
        gateway: ModelGateway,
        settings: Settings,
        clock: Clock,
        telemetry: Telemetry,
        slots: Any,
        files: CourseFiles,
    ) -> None:
        super().__init__(db=db, gateway=gateway, settings=settings)
        self._clock = clock
        self._telemetry = telemetry
        self._slots = slots
        self._files = files
        # Resolved now, so an unknown policy ID refuses startup (NP-AC-10).
        self._policy: NudgePolicy = get_policy(settings.nudge_policy_id)

    @property
    def policy(self) -> NudgePolicy:
        return self._policy

    async def handle(self, event: EventRecord, ctx: OwnerContext, *, now: datetime) -> bool:
        if event.source.value != "timer":
            log.warning("the nudge owner received a non-timer event")
            return True
        payload = event.payload.get("payload") or {}
        course = await self.load(ctx)
        if course is None or payload.get("course_id") != course.id:
            self._exited("closed", payload)
            return True
        session = await self.open_session(ctx)
        reason = await self._guard(course, session, payload)
        if reason == "snoozed":
            await self._rearm_after_snooze(ctx, payload)
            return True
        if reason == "busy":
            self._timer(ctx, now + _BUSY_RETRY, payload)
            self._exited(reason, payload)
            return True
        if reason is not None:
            self._exited(reason, payload)
            return True
        assert session is not None  # noqa: S101  the guard checked it
        if payload.get("purpose") == "pause":
            await self._pause(ctx, session, now=now)
        else:
            await self._level(ctx, session, int(payload.get("level", 1)), now=now)
        return True

    # ---------------------------------------------------------- the guard

    async def _guard(self, course, session: LearningSession | None, payload) -> str | None:
        if course.status is not CourseStatus.ACTIVE:
            return "paused"
        if session is None or session.session_index != payload.get("session_index"):
            return "closed"
        if session.anchor_at != instant(payload.get("anchor_at")):
            return "progress"
        if session.step not in _WAITING:
            return "busy"
        async with self._db.acquire() as conn:
            if await pending_reminder(conn, course.id) is not None:
                return "snoozed"
        return None

    async def _rearm_after_snooze(self, ctx: OwnerContext, payload: dict[str, Any]) -> None:
        """M9. Suppressed while a snooze is pending; the same level follows
        the snoozed check-in by the first delay. The anchor does not move."""
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        async with self._db.acquire() as conn:
            reminder = await pending_reminder(conn, course.id)
        if reminder is not None:
            delay = timedelta(hours=self._settings.nudge_first_delay_hours)
            self._timer(ctx, reminder["due_at"] + delay, payload)
        self._exited("snoozed", payload)

    # --------------------------------------------------------- a nudge

    async def _level(
        self, ctx: OwnerContext, session: LearningSession, level: int, *, now: datetime
    ) -> None:
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        anchor = session.anchor_at
        key = stall_key(anchor)
        async with self._db.acquire() as conn:
            logged = {
                row["level"]
                for row in await stall_nudges(conn, course.id, session.session_index, key)
            }
        if level not in logged:
            deliverable = self._policy.deliverable(
                level, at=now, anchor_at=anchor, tz=self.tz, quiet=self._settings.quiet_hours
            )
            if deliverable:
                await self._send(ctx, session, level, now=now)
            else:
                self._drop(ctx, session, level, now=now)
        await self._schedule_next(ctx, session, level, now=now)

    async def _send(
        self, ctx: OwnerContext, session: LearningSession, level: int, *, now: datetime
    ) -> None:
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        topic = await self._topic_title(course.id, session.topic_position)
        line, fallback = await self._model_line(ctx, topic=topic, level=level)
        body = self._policy.render(
            level, session_index=session.session_index, topic=topic, line=line
        )
        # A nudge is something Wiser starts: never exempt from quiet hours.
        self.say(ctx, body, reason=MessageReason.NUDGE)
        self._log_row(ctx, session, level, due_at=now, sent_at=now, used=line is not None)
        self._telemetry.emit(
            Event.NUDGE_SENT,
            {
                "course_id": course.id,
                "session_index": session.session_index,
                "stall_id": stall_key(session.anchor_at),
                "policy_id": self._policy.policy_id,
                "level": level,
                "anchor_kind": _anchor_kind(session),
                "model_line_used": line is not None,
                "fallback_reason": fallback,
            },
        )

    def _drop(self, ctx: OwnerContext, session: LearningSession, level: int, *, now: datetime):
        reason = "no_room_before_quiet_hours" if level == 1 else "no_slot"
        self._log_row(ctx, session, level, due_at=now, sent_at=None, used=False, dropped=reason)
        assert ctx.course is not None  # noqa: S101  loaded by the caller
        self._telemetry.emit(
            Event.NUDGE_DROPPED,
            {
                "course_id": ctx.course.id,
                "session_index": session.session_index,
                "stall_id": stall_key(session.anchor_at),
                "policy_id": self._policy.policy_id,
                "level": level,
                "reason": reason,
            },
        )

    async def _schedule_next(
        self, ctx: OwnerContext, session: LearningSession, level: int, *, now: datetime
    ) -> None:
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        anchor = session.anchor_at
        payload = {
            "course_id": course.id,
            "session_index": session.session_index,
            "anchor_at": anchor.isoformat(),
        }
        if level >= self._policy.levels:
            at = self._policy.pause_at(anchor_at=anchor, tz=self.tz)
            self._timer(ctx, max(at, now), {**payload, "purpose": "pause"})
            return
        nxt = level + 1
        due = self._policy.due(
            nxt,
            anchor_at=anchor,
            tz=self.tz,
            first_delay=timedelta(hours=self._settings.nudge_first_delay_hours),
        )
        at = due.at
        if at is None:
            pick = await self._slots.pick_on(course, due.day, purpose="nudge", not_before=now)
            at = pick.at
        self._timer(ctx, max(at, now), {**payload, "purpose": "level", "level": nxt})

    async def _model_line(
        self, ctx: OwnerContext, *, topic: str, level: int
    ) -> tuple[str | None, str | None]:
        if not await self.affordable(ctx):
            return None, "spend"
        try:
            result = await self._gateway.structured(
                TaskSlot.NUDGE_LINE,
                schema=NudgeLine,
                system=NUDGE_LINE_SYSTEM,
                prompt=f"Topic: {topic}\nReminder number {level} of 3, each a little firmer.",
                **self.budget(ctx),
            )
        except SpendCeilingError:
            return None, "spend"
        except (ModelError, TimeoutError) as exc:
            log.warning("nudge line unavailable", extra={"error_class": type(exc).__name__})
            return None, "model_error"
        return result.line, None

    # ------------------------------------------------------- the pause

    async def _pause(self, ctx: OwnerContext, session: LearningSession, *, now: datetime) -> None:
        """M4 and NP-AC-2. Queued at the cutoff, released by the outbox when
        quiet hours end. No end-date credit: ``spend_paused_seconds`` is not
        touched."""
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        self.set_course(
            ctx,
            status=CourseStatus.PAUSED.value,
            paused_at=now,
            paused_reason=PauseReason.MISSED.value,
        )
        for kind in (SESSION_TIMER_KIND, NUDGE_TIMER_KIND, REPLAN_TIMER_KIND):
            ctx.outcome.writes.append(
                DomainWrite(
                    op=DomainOp.CANCEL_TIMERS, payload={"course_id": course.id, "kind": kind}
                )
            )
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.LAPSE_REPLAN_PROPOSALS,
                payload={"course_id": course.id, "reason": "paused"},
            )
        )
        self._report(
            ctx,
            now,
            stall_key(session.anchor_at),
            "Paused automatically after three days without progress.",
        )
        self.say(
            ctx,
            PAUSE_NOTICE.format(concept=course.concept, session=session.session_index),
            reason=MessageReason.NUDGE,
        )
        async with self._db.acquire() as conn:
            rows = await stall_nudges(
                conn, course.id, session.session_index, stall_key(session.anchor_at)
            )
        sent = [row for row in rows if row["sent_at"] is not None]
        self._telemetry.emit(
            Event.COURSE_PAUSED_FOR_MISSED,
            {
                "course_id": course.id,
                "session_index": session.session_index,
                "policy_id": self._policy.policy_id,
                "nudges_sent": len(sent),
            },
        )
        self._telemetry.emit(
            Event.STALL_ENDED,
            {
                "course_id": course.id,
                "session_index": session.session_index,
                "stall_id": stall_key(session.anchor_at),
                "policy_id": self._policy.policy_id,
                "outcome": "missed_pause",
                "nudges_sent": len(sent),
                "last_level": max((row["level"] for row in sent), default=0),
                "hours_to_outcome": round((now - session.anchor_at).total_seconds() / 3600, 1),
            },
        )

    # --------------------------------------------------------- helpers

    def _timer(self, ctx: OwnerContext, at: datetime, payload: dict[str, Any]) -> None:
        ctx.outcome.timers.append(TimerRequest(kind=NUDGE_TIMER_KIND, due_at=at, payload=payload))

    def _log_row(
        self,
        ctx: OwnerContext,
        session: LearningSession,
        level: int,
        *,
        due_at: datetime,
        sent_at: datetime | None,
        used: bool,
        dropped: str | None = None,
    ) -> None:
        assert ctx.course is not None  # noqa: S101  loaded by the caller
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.SAVE_NUDGE,
                payload={
                    "course_id": ctx.course.id,
                    "session_index": session.session_index,
                    "stall_key": stall_key(session.anchor_at),
                    "policy_id": self._policy.policy_id,
                    "level": level,
                    "anchor_kind": _anchor_kind(session),
                    "anchor_day": anchor_day(session.anchor_at, self.tz).isoformat(),
                    "due_at": due_at.isoformat(),
                    "sent_at": sent_at.isoformat() if sent_at else None,
                    "dropped_reason": dropped,
                    "model_line_used": used,
                },
            )
        )

    def _exited(self, reason: str, payload: dict[str, Any]) -> None:
        self._telemetry.emit(
            Event.NUDGE_GUARD_EXITED, {"course_id": payload.get("course_id"), "reason": reason}
        )

    async def _topic_title(self, course_id: int, position: int) -> str:
        async with self._db.acquire() as conn:
            rows = await course_topics(conn, course_id)
        return next((row["title"] for row in rows if row["position"] == position), "")

    def _report(self, ctx: OwnerContext, now: datetime, key: str, text: str) -> None:
        """Memory-layer M2: a dated line in the reported log for each pause."""
        course = ctx.course
        if course is None or not course.markdown_path:
            return
        current = self._files.read_path(course.markdown_path)
        if current is None:
            raise entries.EntryError("the course file is missing")
        stamp = now.astimezone(self.tz).strftime("%Y-%m-%d %H:%M")
        updated = entries.upsert(
            current,
            kind="reported",
            # Keyed on the stall, so a retried run writes the line once.
            key="missed-" + re.sub(r"[^0-9A-Za-z_-]", "", key),
            body=f"- {stamp}: {text}",
            section=entries.REPORTED_HEADING,
        )
        if updated != current:
            self._files.write_path(course.markdown_path, updated)


def _anchor_kind(session: LearningSession) -> str:
    return "stalled" if session.started_at is not None else "unstarted"


def stall_anchor(payload: dict[str, Any]) -> datetime | None:
    return instant(payload.get("anchor_at"))
