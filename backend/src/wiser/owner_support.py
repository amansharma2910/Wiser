"""What the three Phase 4 owners share, so none of them imports another.

ADR 0017 decision 1 makes nudges, the re-plan and the verifier separate
owners on the router, and forbids any of them importing another Phase 4
package. Each still needs the same few things: the live course loaded once a
run, course columns written once at the end of it, a way to queue a message,
and the spend rule of decision 6. Those live here, in a module that belongs
to none of them.

**Spend: degrade, never pause** (ADR 0017 decision 6). ``affordable`` checks
the ceiling before a call and answers yes or no. A Phase 4 owner that hears
no takes its degraded path; it never pauses the course. Only the session
engine pauses for spend.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from wiser.config import Settings
from wiser.db import Database
from wiser.gateway.base import SpendCeilingError
from wiser.gateway.service import ModelGateway
from wiser.models import (
    ContinuationOwner,
    CourseRecord,
    CourseStatus,
    DomainOp,
    DomainWrite,
    MessageReason,
    OutboundMessage,
    RunOutcome,
)
from wiser.repository import live_course, open_learning_session
from wiser.session.state import is_question


@dataclass
class OwnerContext:
    """Per-run state for one Phase 4 owner."""

    outcome: RunOutcome
    run_id: uuid.UUID | None = None
    correlation_id: str | None = None
    deadline: float | None = None
    loaded: bool = False
    course: CourseRecord | None = None
    course_state: dict[str, Any] = field(default_factory=dict)
    scratch: dict[str, Any] = field(default_factory=dict)
    # The session engine's in-memory (course, session) for this run, set by
    # the router before each event. Read in preference to committed rows.
    view: tuple[Any, Any] | None = None


class OwnerBase:
    """The seam each Phase 4 owner shares with the router."""

    def __init__(self, *, db: Database, gateway: ModelGateway, settings: Settings) -> None:
        self._db = db
        self._gateway = gateway
        self._settings = settings

    @property
    def tz(self):
        return self._settings.tz

    def context(self, outcome: RunOutcome, **kwargs: Any) -> OwnerContext:
        budget = self._settings.planner_step_budget_seconds
        deadline = asyncio.get_running_loop().time() + budget
        return OwnerContext(outcome=outcome, deadline=deadline, **kwargs)

    async def load(self, ctx: OwnerContext) -> CourseRecord | None:
        if ctx.view is not None:
            # The run's current course, with this owner's own changes on top.
            course = ctx.view[0]
            if course is not None and ctx.course_state:
                known = {k: v for k, v in ctx.course_state.items() if hasattr(course, k)}
                if "status" in known:
                    known["status"] = CourseStatus(known["status"])
                course = replace(course, **known)
            ctx.course = course
            ctx.loaded = True
            return course
        if not ctx.loaded:
            async with self._db.acquire() as conn:
                ctx.course = await live_course(conn)
            ctx.loaded = True
        return ctx.course

    async def open_session(self, ctx: OwnerContext):
        course = await self.load(ctx)
        if course is None:
            return None
        if ctx.view is not None:
            session = ctx.view[1]
            return session if session is not None and session.status.value == "open" else None
        async with self._db.acquire() as conn:
            return await open_learning_session(conn, course.id)

    async def finish(self, ctx: OwnerContext, *, now: datetime) -> None:
        if ctx.course is not None and ctx.course_state:
            ctx.outcome.writes.append(
                DomainWrite(
                    op=DomainOp.SAVE_COURSE_STATE,
                    payload={"course_id": ctx.course.id, "state": _jsonable(ctx.course_state)},
                )
            )

    def set_course(self, ctx: OwnerContext, **changes: Any) -> None:
        ctx.course_state.update(changes)
        assert ctx.course is not None  # noqa: S101  narrowed by every caller
        known = {k: v for k, v in changes.items() if hasattr(ctx.course, k)}
        if "status" in known:
            known["status"] = CourseStatus(known["status"])
        ctx.course = replace(ctx.course, **known)

    # ------------------------------------------------------------- spend

    def budget(self, ctx: OwnerContext) -> dict[str, Any]:
        """ADR 0012 as amended: every Phase 4 call on the course's run budget."""
        course = ctx.course
        assert course is not None  # noqa: S101  narrowed by every caller
        return {
            "budget_scope": course.run_scope or f"run-course-{course.id}",
            "ceiling": course.run_ceiling_usd
            if course.run_ceiling_usd is not None
            else self._settings.course_run_ceiling_usd,
            "run_id": ctx.run_id,
            "correlation_id": ctx.correlation_id,
            "deadline": ctx.deadline,
        }

    async def affordable(self, ctx: OwnerContext) -> bool:
        """ADR 0017 decision 6. False at or over the ceiling, with no call made."""
        spend = self.budget(ctx)
        try:
            await self._gateway.check_ceiling(spend["budget_scope"], ceiling=spend["ceiling"])
        except SpendCeilingError:
            return False
        return True

    # ---------------------------------------------------------- messages

    def say(
        self,
        ctx: OwnerContext,
        body: str,
        *,
        reason: MessageReason = MessageReason.REPLY,
        inbound_at: datetime | None = None,
    ) -> None:
        """Queue a message to the course's chat. A message Wiser starts leaves
        ``inbound_at`` unset and is always held in quiet hours (ADR 0014)."""
        course = ctx.course
        if course is None or course.chat_id is None:
            return
        ctx.outcome.messages.append(
            OutboundMessage(
                target=str(course.chat_id), body=body, reason=reason, in_reply_to_at=inbound_at
            )
        )

    def continuation(self, ctx: OwnerContext, owner: ContinuationOwner, **payload: Any) -> None:
        course = ctx.course
        assert course is not None  # noqa: S101  narrowed by every caller
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.ENQUEUE_CONTINUATION,
                payload={
                    "chat_id": course.chat_id,
                    "correlation_id": ctx.correlation_id,
                    "payload": {"owner": str(owner), "course_id": course.id, **payload},
                },
            )
        )

    def hand_back(self, ctx: OwnerContext, *, text: str, inbound_at: datetime) -> None:
        """ADR 0017 decision 4. A message a classifier found nothing in goes
        to the session engine once, as if the gate had not matched."""
        self.continuation(
            ctx,
            ContinuationOwner.SESSION,
            purpose="inbound",
            text=text,
            inbound_at=inbound_at.isoformat(),
        )


def _jsonable(state: dict[str, Any]) -> dict[str, Any]:
    return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in state.items()}


def instant(value: Any) -> datetime | None:
    if not value:
        return None
    return value if isinstance(value, datetime) else datetime.fromisoformat(str(value))


# ADR 0017 decision 3, the verify intent gate's lexical prefilter: reading
# words or a list number. With ``is_question`` it keeps chatter off the model.
_VERIFY_HINT = re.compile(
    r"\b(read(ing|ings)?|link|links|source|sources|article|articles|page|"
    r"first|second|third|fourth|fifth|number \d+|item \d+|#\d+)\b",
    re.IGNORECASE,
)


def verify_gate(text: str) -> bool:
    """Whether a message may be a plain-language verify request."""
    return is_question(text) or bool(_VERIFY_HINT.search(text))
