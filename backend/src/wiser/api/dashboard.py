"""The dashboard API (ADR 0022 decisions 4, 7 to 10).

Routes live in the same FastAPI app as the webhook, under ``/api/dashboard``,
and never sit on the webhook path. Every route needs a verified Supabase
token for the configured email (decision 7), and every course, settings and
calendar route also needs the one-time Telegram link (decision 9).

Reads go straight to Postgres through repository readers and never take the
worker's run lock (DA-AC-17). Writes are narrow on purpose: a settings change,
a link-code request and a calendar change are internal events in the inbox,
applied by the worker under its lock (decision 4). The only table this module
writes directly is ``telegram_link``, for the attempt counter and lockout of
a code being checked, which must count at once (decision 8).

With Supabase unconfigured every route answers 503 and the agent is
unaffected (P5-AC-5).
"""

from __future__ import annotations

import asyncio
import time
from collections import Counter, defaultdict
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from pydantic import BaseModel

from wiser.api.auth import (
    AuthError,
    DevTokenVerifier,
    Identity,
    SupabaseVerifier,
    TokenVerifier,
)
from wiser.api.health import read_health, strip
from wiser.clock import Clock
from wiser.config import Settings
from wiser.db import Database
from wiser.logging import get_logger
from wiser.models import CourseStatus, EventKind, LearningStatus
from wiser.replan.rules import current_weak_topics
from wiser.repository import (
    course_by_id,
    course_read_list,
    course_topics,
    graded_answers,
    insert_internal_event,
    learning_sessions,
    live_course,
    load_settings_row,
    next_session_timer,
    review_states,
    telegram_link,
)
from wiser.schedule_names import SETTINGS_OWNER
from wiser.schedule_rules import (
    SettingsInvalid,
    merged,
    next_local_date,
    schedule_of,
    validate_schedule,
)
from wiser.session.entries import log_entries
from wiser.session.state import TopicSpan, session_topic, topic_last_session
from wiser.settings_record import code_matches
from wiser.telemetry.base import Event, Telemetry

log = get_logger(__name__)

PREFIX = "/api/dashboard"
VIEW_TELEMETRY_SECONDS = 3600


class SettingsChange(BaseModel):
    values: dict[str, str]


class LinkCode(BaseModel):
    code: str


def _time(value: Any) -> str | None:
    return value.strftime("%H:%M") if value is not None else None


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def dashboard_router(
    *,
    db: Database,
    settings: Settings,
    clock: Clock,
    telemetry: Telemetry,
    verifier: TokenVerifier | None,
    calendar: Any | None = None,
    watchdog: Any | None = None,
    files: Any | None = None,
    slots: Any | None = None,
) -> APIRouter:
    router = APIRouter(prefix=PREFIX)
    seen_subjects: set[str] = set()
    view_emitted: dict[str, float] = {}

    # ------------------------------------------------------------ gates

    async def identity(authorization: str | None = Header(default=None)) -> Identity:
        if verifier is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "dashboard_not_configured")
        if not authorization or not authorization.lower().startswith("bearer "):
            telemetry.emit(Event.DASHBOARD_SIGNIN_CHECKED, {"outcome": "invalid_token"})
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "sign_in_required")
        try:
            who = await verifier.verify(authorization.split(" ", 1)[1].strip())
        except AuthError as exc:
            outcome = {401: "expired" if exc.reason == "expired" else "invalid_token"}.get(
                exc.status, "refused"
            )
            telemetry.emit(Event.DASHBOARD_SIGNIN_CHECKED, {"outcome": outcome})
            raise HTTPException(exc.status, exc.reason) from None
        if who.sub not in seen_subjects:
            seen_subjects.add(who.sub)
            telemetry.emit(Event.DASHBOARD_SIGNIN_CHECKED, {"outcome": "ok"})
        return who

    async def linked(who: Identity = Depends(identity)) -> Identity:
        async with db.acquire() as conn:
            link = await telegram_link(conn)
        if link is None or link["linked_at"] is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "link_telegram_first")
        return who

    def opened(view: str) -> None:
        last = view_emitted.get(view, 0.0)
        if time.monotonic() - last >= VIEW_TELEMETRY_SECONDS:
            view_emitted[view] = time.monotonic()
            telemetry.emit(Event.DASHBOARD_VIEW_OPENED, {"view": view})

    async def course_for(course_id: int | None):
        async with db.acquire() as conn:
            course = await (course_by_id(conn, course_id) if course_id else live_course(conn))
        if course is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no_course")
        return course

    # ------------------------------------------------------------- link

    @router.get("/me")
    async def me(who: Identity = Depends(identity)) -> dict[str, Any]:
        async with db.acquire() as conn:
            link = await telegram_link(conn)
        return {"email": who.email, "linked": bool(link and link["linked_at"])}

    @router.post("/link/request", status_code=status.HTTP_202_ACCEPTED)
    async def link_request(who: Identity = Depends(identity)) -> dict[str, Any]:
        now = clock.now()
        async with db.transaction() as conn:
            link = await telegram_link(conn)
            if link is not None and link["linked_at"] is not None:
                return {"linked": True}
            if link is not None and link["locked_until"] and link["locked_until"] > now:
                raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "locked")
            await insert_internal_event(
                conn,
                kind=EventKind.SETTINGS,
                payload={"owner": SETTINGS_OWNER, "action": "link_request"},
                chat_id=None,
                correlation_id="dashboard-link",
                now=now,
            )
        return {"requested": True}

    @router.post("/link/verify")
    async def link_verify(body: LinkCode, who: Identity = Depends(identity)) -> dict[str, Any]:
        """Decision 8: single use, expiring, and locked after too many tries.

        A refusal is decided inside the transaction but raised after it
        commits, so a wrong attempt is counted even though the request fails.
        """
        now = clock.now()
        refusal: tuple[int, str] | None = None
        async with db.transaction() as conn:
            link = await conn.fetchrow("select * from telegram_link where id = 1 for update")
            if link is not None and link["linked_at"] is not None:
                return {"linked": True}
            if link is None or link["code_hash"] is None:
                refusal = (status.HTTP_400_BAD_REQUEST, "no_code")
            elif link["locked_until"] and link["locked_until"] > now:
                refusal = (status.HTTP_423_LOCKED, "locked")
            elif link["code_expires_at"] is None or link["code_expires_at"] <= now:
                await conn.execute("update telegram_link set code_hash = null where id = 1")
                telemetry.emit(Event.TELEGRAM_LINK_FAILED, {"reason": "expired"})
                refusal = (status.HTTP_410_GONE, "expired")
            elif not code_matches(body.code, link["code_hash"]):
                attempts = link["attempts"] + 1
                locked = attempts >= settings.link_code_max_attempts
                await conn.execute(
                    """
                    update telegram_link set attempts = $1, locked_until = $2,
                        code_hash = case when $3 then null else code_hash end
                    where id = 1
                    """,
                    attempts,
                    now + timedelta(minutes=settings.link_code_lockout_minutes) if locked else None,
                    locked,
                )
                telemetry.emit(
                    Event.TELEGRAM_LINK_FAILED, {"reason": "locked" if locked else "wrong"}
                )
                refusal = (
                    (status.HTTP_423_LOCKED, "locked")
                    if locked
                    else (status.HTTP_400_BAD_REQUEST, "wrong_code")
                )
            else:
                await conn.execute(
                    """
                    update telegram_link set code_hash = null, code_expires_at = null,
                        attempts = 0, locked_until = null, supabase_sub = $1, linked_at = $2
                    where id = 1
                    """,
                    who.sub,
                    now,
                )
                telemetry.emit(Event.TELEGRAM_LINK_COMPLETED, {"attempts": link["attempts"] + 1})
        if refusal is not None:
            raise HTTPException(*refusal)
        return {"linked": True}

    # --------------------------------------------------------- settings

    @router.get("/settings")
    async def get_settings(who: Identity = Depends(linked)) -> dict[str, Any]:
        opened("settings")
        async with db.acquire() as conn:
            row = await load_settings_row(conn)
        current = schedule_of(settings).as_json()
        body: dict[str, Any] = {
            "values": current,
            "version": row["version"] if row else None,
            "pending_timezone": row["pending_timezone"] if row else None,
            "pending_timezone_from": _iso(row["pending_timezone_from"]) if row else None,
        }
        if calendar is not None:
            body["calendar"] = await calendar.state()
        return body

    @router.post("/settings", status_code=status.HTTP_202_ACCEPTED)
    async def post_settings(
        body: SettingsChange, who: Identity = Depends(linked)
    ) -> dict[str, Any]:
        """Decision 4: validated here with the shared rule, applied by the
        worker. The response is 202; the dashboard shows the change as
        pending until the row's version moves."""
        now = clock.now()
        fields = sorted(body.values)
        try:
            proposed = merged(schedule_of(settings), body.values)
            validate_schedule(proposed, quiet_hours_enabled=settings.quiet_hours_enabled)
        except SettingsInvalid as exc:
            telemetry.emit(
                Event.SETTINGS_CHANGE_SUBMITTED,
                {"fields": fields, "outcome": "refused", "refusal": exc.refusal},
            )
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                {"refusal": exc.refusal, "message": str(exc)},
            ) from None
        async with db.transaction() as conn:
            row = await load_settings_row(conn)
            await insert_internal_event(
                conn,
                kind=EventKind.SETTINGS,
                payload={
                    "owner": SETTINGS_OWNER,
                    "action": "change",
                    "values": body.values,
                    "submitted_at": now.isoformat(),
                },
                chat_id=None,
                correlation_id="dashboard-settings",
                now=now,
            )
        telemetry.emit(
            Event.SETTINGS_CHANGE_SUBMITTED,
            {"fields": fields, "outcome": "accepted", "refusal": None},
        )
        return {"pending": True, "version": row["version"] if row else None}

    @router.post("/settings/preview")
    async def preview_settings(
        body: SettingsChange, who: Identity = Depends(linked)
    ) -> dict[str, Any]:
        """Dashboard S3. The next check-in the proposed values would give,
        before saving. The same re-pick the worker runs on a change, over a
        read-only overlay of the values, so nothing is written and the
        worker's settings are never touched. A timezone change follows ADR
        0022 decision 3: a check-in still due today keeps its time."""
        current = schedule_of(settings)
        try:
            proposed = merged(current, body.values)
            validate_schedule(proposed, quiet_hours_enabled=settings.quiet_hours_enabled)
        except SettingsInvalid as exc:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                {"refusal": exc.refusal, "message": str(exc)},
            ) from None
        async with db.acquire() as conn:
            course = await live_course(conn)
            pending = (
                await next_session_timer(conn, course.id)
                if course is not None and course.status is CourseStatus.ACTIVE
                else None
            )
        if slots is None or pending is None:
            return {"next_checkin": None, "current": None, "changed": False}
        now = clock.now()
        due = pending["due_at"]
        slot_fields = ("checkin_window_start", "checkin_window_end", "checkin_fixed_slot")
        values = {
            name: getattr(proposed, name)
            for name in slot_fields
            if getattr(proposed, name) != getattr(current, name)
        }
        timezone_from = None
        if proposed.timezone != current.timezone:
            boundary = next_local_date(now, settings.tz)
            timezone_from = boundary.isoformat()
            if due.astimezone(settings.tz).date() >= boundary:
                values["timezone"] = proposed.timezone
        unchanged = {
            "next_checkin": _iso(due),
            "current": _iso(due),
            "changed": False,
            "timezone_from": timezone_from,
        }
        if not values:
            return unchanged
        overlay = {name: getattr(proposed, name) for name in slot_fields} | values
        pick = await slots.with_values(overlay).repick(course, due_at=due, now=now)
        return {
            "next_checkin": _iso(pick.at),
            "current": _iso(due),
            "source": pick.source,
            "changed": pick.at != due,
            "timezone_from": timezone_from,
        }

    # ------------------------------------------------------------ views

    @router.get("/courses")
    async def courses(who: Identity = Depends(linked)) -> dict[str, Any]:
        opened("past_courses")
        rows = await db.fetch(
            "select id, concept, status, start_date, estimated_end_date, ended_at "
            "from courses order by id desc"
        )
        return {
            "courses": [
                {
                    "id": r["id"],
                    "concept": r["concept"],
                    "status": r["status"],
                    "start_date": _iso(r["start_date"]),
                    "end_date": _iso(r["estimated_end_date"]),
                    "ended_at": _iso(r["ended_at"]),
                }
                for r in rows
            ]
        }

    @router.get("/course")
    async def overview(
        course_id: int | None = Query(default=None), who: Identity = Depends(linked)
    ) -> dict[str, Any]:
        opened("overview")
        course = await course_for(course_id)
        async with db.acquire() as conn:
            topics = await course_topics(conn, course.id)
            sessions = await learning_sessions(conn, course.id)
            next_checkin = await conn.fetchval(
                """
                select min(due_at) from timers
                where status = 'pending' and kind = 'session'
                  and (payload ->> 'course_id')::bigint = $1
                  and payload ->> 'purpose' in ('checkin', 'reminder')
                """,
                course.id,
            )
        spans = [TopicSpan(t["position"], t["scheduled_day"]) for t in topics]
        closed_through = max(
            (s.session_index for s in sessions if s.status is not LearningStatus.OPEN), default=0
        )
        started = {session_topic(s.session_index, spans) for s in sessions}
        return {
            "course": {
                "id": course.id,
                "concept": course.concept,
                "status": str(course.status),
                "paused_reason": course.paused_reason,
                "start_date": _iso(course.start_date),
                "end_date": _iso(course.estimated_end_date),
                "minutes_per_day": course.minutes_per_day,
                "active_days": course.active_days,
                "next_checkin": _iso(next_checkin),
                # PRD section 4: completion shown on the dashboard, on the
                # weekly summary's basis so the two always agree.
                "sessions_completed": sum(
                    1 for s in sessions if s.status is LearningStatus.COMPLETED
                ),
                "sessions_planned": course.estimated_days,
            },
            "topics": [
                {
                    "position": t["position"],
                    "title": t["title"],
                    "scheduled_day": t["scheduled_day"],
                    # Decision 10: derived from sessions, because the stored
                    # status is never updated after planning.
                    "status": "done"
                    if topic_last_session(t["position"], spans, course.estimated_days)
                    <= closed_through
                    and closed_through > 0
                    else ("in_progress" if t["position"] in started else "not_started"),
                }
                for t in topics
            ],
        }

    @router.get("/mastery")
    async def mastery(
        course_id: int | None = Query(default=None), who: Identity = Depends(linked)
    ) -> dict[str, Any]:
        opened("mastery")
        course = await course_for(course_id)
        async with db.acquire() as conn:
            topics = await course_topics(conn, course.id)
            sessions = await learning_sessions(conn, course.id)
            answers = await graded_answers(conn, course.id)
            reviews = await review_states(conn, course.id)
        weak = set(
            current_weak_topics(
                answer_rows=answers,
                review_rows=reviews,
                topic_rows=topics,
                sessions=sessions,
                estimated_days=course.estimated_days,
                now=clock.now(),
                interval_days=settings.replan_interval_days,
            )
        )
        bands: dict[int, Counter] = defaultdict(Counter)
        for a in answers:
            bands[a["topic_position"]][a["band"]] += 1
        boxes = {r.topic_position: r.box for r in reviews}
        return {
            "topics": [
                {
                    "position": t["position"],
                    "title": t["title"],
                    "box": boxes.get(t["position"]),
                    "bands": dict(bands.get(t["position"], {})),
                    "weak": t["position"] in weak,
                }
                for t in topics
            ]
        }

    @router.get("/trend")
    async def trend(
        course_id: int | None = Query(default=None), who: Identity = Depends(linked)
    ) -> dict[str, Any]:
        opened("trend")
        course = await course_for(course_id)
        rows = await db.fetch(
            """
            select a.study_week, avg(a.score) as average, count(*) as answers
            from quiz_answers a
            join quiz_questions q on q.id = a.question_id
            join learning_sessions s on s.id = q.session_id
            where s.course_id = $1 and a.band is not null and a.study_week is not null
            group by a.study_week order by a.study_week
            """,
            course.id,
        )
        return {
            "weeks": [
                {
                    "study_week": r["study_week"],
                    "average": round(float(r["average"]), 3),
                    "answers": r["answers"],
                }
                for r in rows
            ]
        }

    @router.get("/history")
    async def history(
        course_id: int | None = Query(default=None), who: Identity = Depends(linked)
    ) -> dict[str, Any]:
        opened("history")
        course = await course_for(course_id)
        async with db.acquire() as conn:
            sessions = await learning_sessions(conn, course.id)
        return {
            "sessions": [
                {
                    "session_index": s.session_index,
                    "topic_position": s.topic_position,
                    "status": str(s.status),
                    "planned_date": _iso(s.planned_date),
                    "started_at": _iso(s.started_at),
                    "closed_at": _iso(s.closed_at),
                    "missed": s.missed,
                    "slot_source": s.slot_source,
                }
                for s in sessions
            ]
        }

    @router.get("/read-list")
    async def read_list(
        course_id: int | None = Query(default=None), who: Identity = Depends(linked)
    ) -> dict[str, Any]:
        opened("read_list")
        course = await course_for(course_id)
        async with db.acquire() as conn:
            items = await course_read_list(conn, course.id)
        return {
            "items": [
                {
                    "topic_position": r["topic_position"],
                    "title": r["title"],
                    "url": r["url"],
                    "domain": r["domain"],
                    "verdict": r["verdict"],
                    "verdict_justification": r["verdict_justification"],
                    "not_recommended": r["not_recommended"],
                    "provider": r["provider"] if "provider" in r.keys() else "exa",
                }
                for r in items
            ]
        }

    @router.get("/timers")
    async def timers(
        course_id: int | None = Query(default=None), who: Identity = Depends(linked)
    ) -> dict[str, Any]:
        opened("timers")
        course = await course_for(course_id)
        rows = await db.fetch(
            """
            select kind, due_at, payload ->> 'purpose' as purpose from timers
            where status = 'pending'
              and ((payload ->> 'course_id')::bigint = $1 or kind = 'settings')
            order by due_at
            """,
            course.id,
        )
        return {
            "timers": [
                {"kind": r["kind"], "purpose": r["purpose"], "due_at": _iso(r["due_at"])}
                for r in rows
            ]
        }

    @router.get("/nudges")
    async def nudges(
        course_id: int | None = Query(default=None), who: Identity = Depends(linked)
    ) -> dict[str, Any]:
        opened("nudges")
        course = await course_for(course_id)
        rows = await db.fetch(
            """
            select session_index, level, policy_id, due_at, sent_at, dropped_reason
            from nudges where course_id = $1 order by id
            """,
            course.id,
        )
        return {
            "nudges": [
                {
                    "session_index": r["session_index"],
                    "level": r["level"],
                    "policy_id": r["policy_id"],
                    "due_at": _iso(r["due_at"]),
                    "sent_at": _iso(r["sent_at"]),
                    "dropped_reason": r["dropped_reason"],
                }
                for r in rows
            ]
        }

    @router.get("/health")
    async def health_strip(who: Identity = Depends(linked)) -> dict[str, Any]:
        """Dashboard S1. The overview's strip, from the reader /health uses."""
        now = clock.now()
        reading = await read_health(db, now=now)
        scheduler = await watchdog.status(now) if watchdog is not None else None
        return strip(reading, scheduler=scheduler, transport=str(settings.transport_mode), now=now)

    @router.get("/course-log")
    async def course_log(
        course_id: int | None = Query(default=None), who: Identity = Depends(linked)
    ) -> dict[str, Any]:
        """Dashboard C1. The course file's append-only part, read-only. The
        file is read off the event loop and only from inside the course files
        directory."""
        opened("course_log")
        course = await course_for(course_id)
        if files is None or not course.markdown_path:
            return {"available": False, "entries": []}
        content = await asyncio.to_thread(files.read_contained, course.markdown_path)
        if content is None:
            return {"available": False, "entries": []}
        return {"available": True, "entries": log_entries(content)}

    if calendar is not None:
        calendar.register(router, linked=linked, clock=clock)

    return router


def build_dashboard_router(
    settings: Settings, *, db: Database, clock: Clock, telemetry, watchdog: Any | None = None
):
    """ADR 0022 and P5-AC-5. Without Supabase settings the routes exist but
    answer 503, so a deployment without a dashboard stays a working agent.
    Without a Composio key the calendar reads as unavailable (ADR 0023)."""
    from wiser.calendar.actions import CalendarRoutes
    from wiser.factories import build_calendar_adapter
    from wiser.planner.files import CourseFiles
    from wiser.session.slots import SlotPicker
    from wiser.telemetry.base import NullTelemetry

    verifier: TokenVerifier | None = None
    if settings.dashboard_fakes:
        # Dashboard M17. Configuration refuses this in production.
        log.critical(
            "THE DASHBOARD USES FAKES. The API accepts a fixed development token "
            "instead of Supabase. This is a local development aid only."
        )
        verifier = DevTokenVerifier(email=settings.dashboard_email or "dev@localhost")
    elif settings.supabase_url and settings.dashboard_email:
        verifier = SupabaseVerifier(
            supabase_url=settings.supabase_url,
            allowed_email=settings.dashboard_email,
            cache_seconds=settings.jwks_cache_seconds,
        )
    else:
        log.warning("no Supabase settings configured; the dashboard API answers 503")
    adapter = build_calendar_adapter(settings)
    calendar = CalendarRoutes(
        adapter=adapter, db=db, telemetry=telemetry, user_id=settings.composio_user_id
    )
    # Dashboard S3's previews pick with the real calendar and emit nothing.
    slots = SlotPicker(
        db=db, settings=settings, clock=clock, telemetry=NullTelemetry(), calendar=adapter
    )
    return dashboard_router(
        db=db,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        verifier=verifier,
        calendar=calendar,
        watchdog=watchdog,
        files=CourseFiles(settings.course_files_dir),
        slots=slots,
    )
