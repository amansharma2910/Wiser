"""The re-plan owner: the weekly summary, proposals, approval and reminders.

ADR 0019 and weekly-replan v2. Three properties, each held by a criterion:

**Nothing unvalidated is shown** (M4, M5, WR-AC-4, WR-AC-5). A model writes
the proposal; ``rules.validate`` checks every bound in code before it reaches
the learner, and again before it is applied, because the course may have
moved on in between.

**Only a pending proposal is applied, once** (M13, WR-AC-16). The apply op
claims the proposal in SQL, so an approval racing a lapse or a replacement
applies once or not at all.

**Approval is deterministic unless gated** (M8, ADR 0017 decision 5).
``/approve`` makes no model call. A plain reply reaches the approval
classifier only through the router's gate, and anything it does not read as
approve or decline goes back to the session engine.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from wiser.clock import Clock
from wiser.config import Settings
from wiser.db import Database
from wiser.gateway.base import ModelError, SpendCeilingError
from wiser.gateway.service import ModelGateway
from wiser.logging import get_logger
from wiser.models import (
    ContinuationOwner,
    CourseRecord,
    CourseStatus,
    DomainOp,
    DomainWrite,
    EventRecord,
    LearningStatus,
    MessageReason,
    PauseReason,
    RunOutcome,
    TaskSlot,
    TimerRequest,
)
from wiser.owner_support import OwnerBase, OwnerContext, instant, verify_gate
from wiser.planner.files import CourseFiles
from wiser.replan import rules
from wiser.repository import (
    course_proposals,
    course_topics,
    graded_answers,
    learning_sessions,
    pending_proposal,
    review_states,
)
from wiser.session import entries
from wiser.session.state import TopicSpan, topic_last_session
from wiser.telemetry.base import Event, Telemetry

log = get_logger(__name__)

REPLAN_TIMER_KIND = "replan"


class TopicDay(BaseModel):
    position: int
    scheduled_day: int


class ReplanDraft(BaseModel):
    topics: list[TopicDay] = Field(default_factory=list)
    reinforce: list[int] = Field(default_factory=list)
    estimated_days: int
    explanation: str = Field(max_length=600)


class ApprovalIntent(BaseModel):
    intent: Literal["approve", "decline", "none"]


REPLAN_SYSTEM = (
    "You re-pace the rest of a short course for one learner. You may only move the "
    "remaining topics to later or earlier study days, keeping their order, name weak topics "
    "to bring back into review, and change the total number of study days within the limit "
    "given. Never add, drop or reorder topics. Explain the change in one or two plain sentences."
)
APPROVAL_SYSTEM = (
    "A learner was sent a proposed change to their study plan and replied. Classify the reply: "
    "approve if it clearly accepts the proposal, decline if it clearly rejects it, none if it "
    "is about anything else or is unclear. When in doubt, answer none."
)


class Replanner(OwnerBase):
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

    # -------------------------------------------------------- the router

    async def has_pending(self, ctx: OwnerContext) -> bool:
        course = await self.load(ctx)
        if course is None or course.status is not CourseStatus.ACTIVE:
            return False
        if "pending" not in ctx.scratch:
            async with self._db.acquire() as conn:
                ctx.scratch["pending"] = await pending_proposal(conn, course.id)
        return ctx.scratch["pending"] is not None

    async def handle(self, event: EventRecord, ctx: OwnerContext, *, now: datetime) -> bool:
        course = await self.load(ctx)
        source = event.source.value
        if course is None:
            return source != "telegram"
        if source == "internal":
            await self._continuation(ctx, event.payload, now=now)
            return True
        if source == "timer":
            payload = event.payload.get("payload") or {}
            if payload.get("course_id") != course.id:
                return True
            if payload.get("purpose") == "weekly":
                await self._weekly(ctx, payload, now=now)
            elif payload.get("purpose") == "reminder":
                await self._remind(ctx, payload, now=now)
            return True
        text = (event.text or "").strip()
        inbound_at = event.created_at or now
        if text.lower().startswith("/approve"):
            await self._approve_command(ctx, inbound_at=inbound_at, now=now)
            return True
        # A plain reply through the gate: classified in a step of its own.
        pending = ctx.scratch.get("pending")
        if pending is None:
            return False
        self.continuation(
            ctx,
            ContinuationOwner.REPLAN,
            purpose="classify",
            proposal_id=pending["id"],
            text=text[:1000],
            inbound_at=inbound_at.isoformat(),
        )
        return True

    async def _continuation(self, ctx: OwnerContext, payload: dict, *, now: datetime) -> None:
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        if payload.get("course_id") != course.id:
            return
        purpose = payload.get("purpose")
        if purpose == "started":
            await self._started(ctx, now=now)
        elif purpose == "resumed":
            await self._resumed(ctx, payload, now=now)
        elif purpose == "classify":
            await self._classify(ctx, payload, now=now)

    # ----------------------------------------------------- the weekly clock

    async def _started(self, ctx: OwnerContext, *, now: datetime) -> None:
        """M1. The first weekly message is due 7 days after approval."""
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        if course.next_weekly_at is not None:
            return
        base = course.approved_at or now
        due = base + timedelta(days=self._settings.replan_interval_days)
        self.set_course(ctx, next_weekly_at=due)
        await self._arm_weekly(ctx, due, now=now)

    async def _resumed(self, ctx: OwnerContext, payload: dict, *, now: datetime) -> None:
        """M1 and M11. A pause moves the weekly due date back by its length.
        A resume from a missed pause brings a proposal of its own."""
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        paused = timedelta(seconds=int(payload.get("paused_s") or 0))
        if course.next_weekly_at is not None:
            due = course.next_weekly_at + paused
            self.set_course(ctx, next_weekly_at=due)
            await self._arm_weekly(ctx, due, now=now)
        if payload.get("reason") == PauseReason.MISSED.value:
            state = await self._state(course, now=now)
            reason = self._no_proposal_reason(course, state, trigger="resume", now=now)
            if reason is None and await self.affordable(ctx):
                text = await self._propose(ctx, state, trigger="resume", now=now)
                if text:
                    self.say(ctx, text, reason=MessageReason.NUDGE)

    async def _arm_weekly(self, ctx: OwnerContext, due: datetime, *, now: datetime) -> None:
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.CANCEL_TIMERS,
                payload={"course_id": course.id, "kind": REPLAN_TIMER_KIND},
            )
        )
        day = due.astimezone(self.tz).date()
        pick = await self._slots.pick_on(course, day, purpose="weekly", not_before=now)
        ctx.outcome.timers.append(
            TimerRequest(
                kind=REPLAN_TIMER_KIND,
                due_at=max(pick.at, now),
                payload={"course_id": course.id, "purpose": "weekly", "due": due.isoformat()},
            )
        )

    async def _weekly(self, ctx: OwnerContext, payload: dict, *, now: datetime) -> None:
        """M1 to M3 and M6. One message: the summary, and a proposal when one
        is allowed. A stale or paused timer sends nothing."""
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        if course.status is not CourseStatus.ACTIVE or course.next_weekly_at is None:
            return
        if instant(payload.get("due")) != course.next_weekly_at:
            return
        state = await self._state(course, now=now)
        reason = self._no_proposal_reason(course, state, trigger="weekly", now=now)
        if reason is None:
            async with self._db.acquire() as conn:
                proposals = await course_proposals(conn, course.id)
            window = timedelta(days=self._settings.replan_merge_window_days)
            if any(p["trigger"] == "resume" and p["created_at"] >= now - window for p in proposals):
                reason = "merge"
        if reason is None and not await self.affordable(ctx):
            reason = "spend"
        proposal_text = None
        if reason is None:
            proposal_text = await self._propose(ctx, state, trigger="weekly", now=now, quiet=True)
            if proposal_text is None:
                reason = ctx.scratch.get("no_proposal", "validation")
        summary = state["summary"]
        self.say(
            ctx,
            _weekly_message(summary, proposal_text, reason, titles=state["titles"]),
            reason=MessageReason.NUDGE,
        )
        self._telemetry.emit(
            Event.WEEKLY_SUMMARY_SENT,
            {
                "course_id": course.id,
                "week_index": state["week_index"],
                "proposal_included": proposal_text is not None,
                "no_proposal_reason": reason,
                "weak_topic_count": len(summary.weak_topics),
                "completed_this_week": summary.completed_this_week,
                "planned_this_week": summary.planned_this_week,
            },
        )
        due = course.next_weekly_at + timedelta(days=self._settings.replan_interval_days)
        self.set_course(ctx, next_weekly_at=due)
        await self._arm_weekly(ctx, due, now=now)

    def _no_proposal_reason(
        self, course: CourseRecord, state: dict, *, trigger: str, now: datetime
    ) -> str | None:
        if course.estimated_days - state["closed"] < self._settings.replan_min_runway_days:
            return "runway"
        return None

    # ----------------------------------------------------------- proposals

    async def _propose(
        self,
        ctx: OwnerContext,
        state: dict,
        *,
        trigger: str,
        now: datetime,
        quiet: bool = False,
    ) -> str | None:
        """M5. One model call, then every bound checked in code. Returns the
        proposal's text, or None when there is nothing safe to show."""
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        summary: rules.Summary = state["summary"]
        try:
            proposal = await self._draft(ctx, course, state)
        except (ModelError, TimeoutError, SpendCeilingError) as exc:
            log.warning("re-plan generation failed", extra={"error_class": type(exc).__name__})
            ctx.scratch["no_proposal"] = (
                "spend" if isinstance(exc, SpendCeilingError) else "model_error"
            )
            return None
        errors = self._errors(course, state, proposal)
        if errors:
            self._telemetry.emit(
                Event.REPLAN_DISCARDED,
                {"course_id": course.id, "trigger": trigger, "rule": errors[0]},
            )
            ctx.scratch["no_proposal"] = "validation"
            return None
        end = rules.fitted_end(
            now.astimezone(self.tz).date(),
            proposal.estimated_days - state["closed"],
            course.active_days,
        )
        first_end = course.first_end_date or course.estimated_end_date
        async with self._db.acquire() as conn:
            proposal_id = await conn.fetchval("select nextval('replan_proposals_id_seq')")
        body = {
            "topics": [{"position": p, "scheduled_day": d} for p, d in proposal.topics],
            "reinforce": proposal.reinforce,
            "estimated_days": proposal.estimated_days,
            "estimated_end_date": end.isoformat(),
            "previous_end_date": course.estimated_end_date.isoformat(),
            "explanation": proposal.explanation,
            "taught_through": state["taught_through"],
        }
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.SAVE_REPLAN_PROPOSAL,
                payload={
                    "id": proposal_id,
                    "course_id": course.id,
                    "trigger": trigger,
                    "payload": body,
                    "created_at": now.isoformat(),
                },
            )
        )
        ctx.outcome.timers.append(
            TimerRequest(
                kind=REPLAN_TIMER_KIND,
                due_at=now + timedelta(hours=self._settings.replan_reminder_hours),
                payload={"course_id": course.id, "purpose": "reminder", "proposal_id": proposal_id},
            )
        )
        self._telemetry.emit(
            Event.REPLAN_PROPOSED,
            {
                "course_id": course.id,
                "proposal_id": proposal_id,
                "trigger": trigger,
                "weak_topic_count": len(summary.weak_topics),
                "shift_days": (end - course.estimated_end_date).days,
                "cumulative_shift_days": (end - first_end).days,
            },
        )
        text = _proposal_text(body, titles=state["titles"])
        if quiet:
            return text
        return f"Here is a suggested plan for the days you have left.\n\n{text}"

    async def _draft(self, ctx: OwnerContext, course: CourseRecord, state: dict) -> rules.Proposal:
        """The one model call (M5). Raises the gateway's errors."""
        cap_end = (course.first_end_date or course.estimated_end_date) + timedelta(
            days=self._settings.replan_max_total_shift_days
        )
        draft = await self._gateway.structured(
            TaskSlot.REPLAN,
            schema=ReplanDraft,
            system=REPLAN_SYSTEM,
            prompt=_replan_prompt(course, state, state["summary"], cap_end=cap_end),
            **self.budget(ctx),
        )
        return rules.Proposal(
            topics=[(t.position, t.scheduled_day) for t in draft.topics],
            reinforce=sorted(set(draft.reinforce)),
            estimated_days=draft.estimated_days,
            explanation=draft.explanation,
        )

    async def preview(self, *, now: datetime) -> dict[str, Any]:
        """Weekly-replan S2. The summary and a re-plan for the live course,
        generated against the real gateway and validated, with nothing stored
        or sent. For tuning the prompt (``wiser replan-preview``)."""
        ctx = self.context(RunOutcome())
        course = await self.load(ctx)
        if course is None:
            return {"error": "no live course"}
        state = await self._state(course, now=now)
        proposal = await self._draft(ctx, course, state)
        end = rules.fitted_end(
            state["today"], proposal.estimated_days - state["closed"], course.active_days
        )
        return {
            "summary": state["summary"].__dict__,
            "proposal": proposal.__dict__,
            "fitted_end_date": end.isoformat(),
            "first_end_date": (course.first_end_date or course.estimated_end_date).isoformat(),
            "errors": self._errors(course, state, proposal),
        }

    def _errors(self, course: CourseRecord, state: dict, proposal: rules.Proposal) -> list[str]:
        return rules.validate(
            proposal,
            spans=state["spans"],
            taught_through=state["taught_through"],
            weak=state["summary"].weak_topics,
            today=state["today"],
            closed=state["closed"],
            active_days=course.active_days,
            first_end=course.first_end_date or course.estimated_end_date,
            max_total_shift_days=self._settings.replan_max_total_shift_days,
        )

    # ------------------------------------------------------------ approval

    async def _approve_command(
        self, ctx: OwnerContext, *, inbound_at: datetime, now: datetime
    ) -> None:
        """M8 and WR-AC-8. Deterministic, with no model call."""
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        pending = None
        if course.status is CourseStatus.ACTIVE:
            async with self._db.acquire() as conn:
                pending = await pending_proposal(conn, course.id)
        if pending is None:
            self.say(ctx, "There is no proposed plan change to approve.", inbound_at=inbound_at)
            return
        await self._apply(ctx, pending, via="command", inbound_at=inbound_at, now=now)

    async def _classify(self, ctx: OwnerContext, payload: dict, *, now: datetime) -> None:
        """ADR 0017 decisions 4 and 5. Approve applies, decline lapses, and
        anything else goes back to the session engine once."""
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        text = str(payload.get("text") or "")
        inbound_at = instant(payload.get("inbound_at")) or now
        async with self._db.acquire() as conn:
            pending = await pending_proposal(conn, course.id)
        if (
            pending is None
            or pending["id"] != payload.get("proposal_id")
            or course.status is not CourseStatus.ACTIVE
            or not await self.affordable(ctx)
        ):
            self.hand_back(ctx, text=text, inbound_at=inbound_at)
            return
        try:
            result = await self._gateway.structured(
                TaskSlot.APPROVAL_INTENT,
                schema=ApprovalIntent,
                system=APPROVAL_SYSTEM,
                prompt=approval_prompt(text),
                **self.budget(ctx),
            )
        except (ModelError, TimeoutError, SpendCeilingError):
            self.hand_back(ctx, text=text, inbound_at=inbound_at)
            return
        if result.intent == "approve":
            await self._apply(ctx, pending, via="classifier", inbound_at=inbound_at, now=now)
        elif result.intent == "decline":
            # One pending request at a time: an answer here clears an end
            # request, so a later "yes" cannot be read against it.
            self.set_course(ctx, end_requested_at=None)
            ctx.outcome.writes.append(
                DomainWrite(
                    op=DomainOp.SET_REPLAN_STATUS,
                    payload={
                        "proposal_id": pending["id"],
                        "status": "lapsed",
                        "reason": "declined",
                    },
                )
            )
            self._telemetry.emit(
                Event.REPLAN_LAPSED,
                {"course_id": course.id, "proposal_id": pending["id"], "reason": "declined"},
            )
            self.say(ctx, "Understood. The current plan stands.", inbound_at=inbound_at)
        elif verify_gate(text):
            # Known limit closed on 2026-11-24: a message the approval gate
            # took but the classifier found nothing in still gets the verify
            # gate it would otherwise have reached. The verifier hands it on
            # to the session engine if it is not a request either.
            self.continuation(
                ctx,
                ContinuationOwner.VERIFIER,
                purpose="intent",
                text=text[:1000],
                inbound_at=inbound_at.isoformat(),
            )
        else:
            self.hand_back(ctx, text=text, inbound_at=inbound_at)

    async def _apply(
        self, ctx: OwnerContext, pending, *, via: str, inbound_at: datetime, now: datetime
    ) -> None:
        """M10. Re-validated against the course as it is now, then one op."""
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        body = pending["payload"]
        state = await self._state(course, now=now)
        proposal = rules.Proposal(
            topics=[(t["position"], t["scheduled_day"]) for t in body["topics"]],
            reinforce=list(body["reinforce"]),
            estimated_days=int(body["estimated_days"]),
            explanation=body["explanation"],
        )
        # The weak set at proposal time is what was shown, so it stands.
        state["summary"] = rules.Summary(
            **{
                **state["summary"].__dict__,
                "weak_topics": sorted(set(state["summary"].weak_topics) | set(proposal.reinforce)),
            }
        )
        errors = self._errors(course, state, proposal)
        if errors:
            ctx.outcome.writes.append(
                DomainWrite(
                    op=DomainOp.SET_REPLAN_STATUS,
                    payload={"proposal_id": pending["id"], "status": "lapsed", "reason": "stale"},
                )
            )
            self.say(
                ctx,
                "That proposal no longer fits where the course is, so nothing was changed. "
                "A fresh one will come with the next weekly summary.",
                inbound_at=inbound_at,
            )
            return
        # Re-fitted from today, as validated: approval a day later moves it.
        end = rules.fitted_end(
            state["today"], proposal.estimated_days - state["closed"], course.active_days
        )
        body = {**body, "estimated_end_date": end.isoformat()}
        self.set_course(ctx, end_requested_at=None)
        review_cap = max(
            course.review_cap or self._settings.review_cap_per_session,
            self._settings.replan_review_cap,
        )
        self._entry(ctx, pending["id"], body, titles=state["titles"], now=now)
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.APPLY_REPLAN,
                payload={
                    "proposal_id": pending["id"],
                    "via": via,
                    "course_id": course.id,
                    "session_id": course.session_id,
                    "topics": body["topics"],
                    "estimated_days": proposal.estimated_days,
                    "estimated_end_date": end.isoformat(),
                    "review_cap": review_cap,
                    "reinforce": proposal.reinforce,
                    "review_due": now.astimezone(self.tz).date().isoformat(),
                    "content": {"kind": "replan", "proposal_id": pending["id"], **body},
                },
            )
        )
        first_end = course.first_end_date or course.estimated_end_date
        self._telemetry.emit(
            Event.REPLAN_APPROVED,
            {
                "course_id": course.id,
                "proposal_id": pending["id"],
                "via": via,
                "hours_to_approval": round((now - pending["created_at"]).total_seconds() / 3600, 1),
                "cumulative_shift_days": (end - first_end).days,
                "reinforced_count": len(proposal.reinforce),
            },
        )
        box_before = {s.topic_position: s.box for s in state["reviews"]}
        for position in proposal.reinforce:
            self._telemetry.emit(
                Event.TOPIC_REINFORCED,
                {
                    "course_id": course.id,
                    "proposal_id": pending["id"],
                    "topic_position": position,
                    "box_before": box_before.get(position),
                },
            )
        self.say(
            ctx,
            "Done. Your plan is updated.\n\n" + _proposal_text(body, titles=state["titles"]),
            inbound_at=inbound_at,
        )

    async def _remind(self, ctx: OwnerContext, payload: dict, *, now: datetime) -> None:
        """M9 and WR-AC-7. One reminder, only while the proposal is pending."""
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        async with self._db.acquire() as conn:
            pending = await pending_proposal(conn, course.id)
        if (
            pending is None
            or pending["id"] != payload.get("proposal_id")
            or pending["reminded_at"] is not None
            or course.status is not CourseStatus.ACTIVE
        ):
            return
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.SET_REPLAN_STATUS,
                payload={"proposal_id": pending["id"], "reminded": True},
            )
        )
        self._telemetry.emit(
            Event.REPLAN_REMINDED, {"course_id": course.id, "proposal_id": pending["id"]}
        )
        self.say(
            ctx,
            "A reminder: your suggested plan change is still waiting. Reply /approve to apply it. "
            "Until then the current plan continues.",
            reason=MessageReason.NUDGE,
        )

    # ------------------------------------------------------------- helpers

    async def _state(self, course: CourseRecord, *, now: datetime) -> dict[str, Any]:
        """Everything the summary and validation read, in one place."""
        async with self._db.acquire() as conn:
            topics = await course_topics(conn, course.id)
            sessions = await learning_sessions(conn, course.id)
            answers = await graded_answers(conn, course.id)
            reviews = await review_states(conn, course.id)
        week = timedelta(days=self._settings.replan_interval_days)
        since = now - week
        graded = [
            rules.Answer(r["topic_position"], r["band"], Decimal(r["score"]), r["graded_at"])
            for r in answers
            if r["graded_at"] is not None
        ]
        closed = [s for s in sessions if s.status is not LearningStatus.OPEN]
        completed = [s for s in sessions if s.status is LearningStatus.COMPLETED]
        summary = rules.Summary(
            completed_this_week=sum(1 for s in completed if s.closed_at and s.closed_at >= since),
            planned_this_week=min(course.active_days, course.estimated_days),
            completed_overall=len(completed),
            planned_overall=course.estimated_days,
            average_this_week=rules.average(graded, start=since, end=now + timedelta(seconds=1)),
            average_last_week=rules.average(graded, start=since - week, end=since),
            weak_topics=rules.weak_topics(
                graded,
                {r.topic_position for r in reviews if r.box == 1 and r.due_date is not None},
                since=since,
            ),
            missed_this_week=sum(1 for s in sessions if s.missed and s.first_delivered_at >= since),
        )
        # ADR 0006 parameter 30: only a topic whose last session has closed
        # can be reinforced; one still being taught is not yet in review.
        closed_through = max(
            (s.session_index for s in sessions if s.status is not LearningStatus.OPEN), default=0
        )
        span_list = [TopicSpan(row["position"], row["scheduled_day"]) for row in topics]
        taught = {
            pos
            for pos in (row["position"] for row in topics)
            if topic_last_session(pos, span_list, course.estimated_days) <= closed_through
        }
        summary = rules.Summary(
            **{**summary.__dict__, "weak_topics": [t for t in summary.weak_topics if t in taught]}
        )
        approved = course.approved_at or now
        return {
            "summary": summary,
            "spans": {row["position"]: row["scheduled_day"] for row in topics},
            "titles": {row["position"]: row["title"] for row in topics},
            "taught_through": max((s.session_index for s in sessions), default=0),
            "closed": len(closed),
            "today": now.astimezone(self.tz).date(),
            "reviews": reviews,
            "week_index": max((now - approved).days // max(week.days, 1), 1),
        }

    def _entry(self, ctx: OwnerContext, proposal_id: int, body: dict, *, titles, now) -> None:
        """ADR 0010's order: the course file entry first, by marker."""
        course = ctx.course
        if course is None or not course.markdown_path:
            return
        current = self._files.read_path(course.markdown_path)
        if current is None:
            raise entries.EntryError("the course file is missing")
        day = now.astimezone(self.tz).date().isoformat()
        text = f"### Re-plan applied {day}\n\n" + _proposal_text(body, titles=titles)
        updated = entries.upsert(current, kind="replan", key=str(proposal_id), body=text)
        if updated != current:
            self._files.write_path(course.markdown_path, updated)


# --------------------------------------------------------------- the copy


def _pct(value: Decimal | None) -> str:
    return "no answers" if value is None else f"{value:.0%}"


def _weekly_message(
    summary: rules.Summary, proposal: str | None, reason: str | None, *, titles: dict[int, str]
) -> str:
    weak = ", ".join(titles.get(p, f"Topic {p}") for p in summary.weak_topics) or "none"
    lines = [
        "Your week in review.",
        "",
        f"Sessions completed this week: {summary.completed_this_week} of "
        f"{summary.planned_this_week}",
        f"Overall: {summary.completed_overall} of {summary.planned_overall}",
        f"Average score this week: {_pct(summary.average_this_week)} "
        f"(last week: {_pct(summary.average_last_week)})",
        f"Topics to strengthen: {weak}",
        f"Days missed: {summary.missed_this_week}",
    ]
    if proposal is not None:
        lines += ["", "Suggested plan change:", proposal]
    else:
        why = {
            "runway": "there are too few study days left to re-plan",
            "merge": "you had a re-plan a few days ago",
            "spend": "the course's running budget is used up",
            "validation": "no safe change could be found",
            "model_error": "the planner was unavailable",
        }.get(reason or "", "nothing needs changing")
        lines += ["", f"No plan change this week: {why}."]
    return "\n".join(lines)


def _proposal_text(body: dict, *, titles: dict[int, str]) -> str:
    moves = ", ".join(
        f"{titles.get(t['position'], 'Topic ' + str(t['position']))} from study day "
        f"{t['scheduled_day']}"
        for t in body["topics"]
    )
    reinforce = ", ".join(titles.get(p, f"Topic {p}") for p in body["reinforce"]) or "none"
    lines = [
        body["explanation"].strip(),
        "",
        f"Remaining topics: {moves or 'unchanged'}",
        f"Back into review: {reinforce}",
        f"End date: {body['previous_end_date']} becomes {body['estimated_end_date']}",
        "",
        "Reply /approve to apply. Until then the current plan continues.",
    ]
    return "\n".join(lines)


def approval_prompt(text: str) -> str:
    """Shared with ``wiser approval-eval``, so the gate tests the real prompt."""
    return f"The learner replied: {text}"


def _replan_prompt(course: CourseRecord, state: dict, summary: rules.Summary, *, cap_end) -> str:
    spans = state["spans"]
    remaining = rules.remaining_topics(spans, state["taught_through"])
    lines = [
        f"Course: {course.concept}. {course.active_days} study days a week.",
        f"Study days planned: {course.estimated_days}. Sessions so far: {state['taught_through']}.",
        f"The end date may not move past {cap_end.isoformat()}.",
        "Topics and their first study day:",
        *[f"- {p}. {state['titles'].get(p, '')}: day {d}" for p, d in sorted(spans.items())],
        f"Remaining topics you may move: {sorted(remaining)}",
        f"Weak topics you may reinforce: {summary.weak_topics}",
        f"Completed this week: {summary.completed_this_week} of {summary.planned_this_week}. "
        f"Missed: {summary.missed_this_week}.",
    ]
    return "\n".join(lines)
