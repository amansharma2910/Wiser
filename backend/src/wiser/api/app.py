"""The FastAPI application: the webhook receiver and the health view.

The webhook contract, from AC-3 and the failure handling table:

* Validate, deduplicate, persist, return. Nothing else happens on this path.
  Any work added here risks the acknowledgement budget and converts a
  retryable failure into a lost event.
* A persist that fails returns a non-2XX status so Telegram retries. We never
  acknowledge an update we did not store.

The health view is the operational surface named in S4 and asserted by AC-22.
It reads the database directly rather than caching, because a health endpoint
that can disagree with the database is worse than none.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, FastAPI, Header, Request, Response, status
from fastapi.responses import JSONResponse

from wiser.alerts.service import Alerter
from wiser.api.watchdog import Watchdog
from wiser.channels.base import ChannelAdapter
from wiser.clock import Clock
from wiser.config import Settings
from wiser.db import Database
from wiser.gateway.service import ModelGateway
from wiser.ingest import Ingestor
from wiser.logging import get_logger
from wiser.models import IngestOutcome, SessionStatus, Transport
from wiser.repository import (
    get_state,
    health_counts,
    last_successful_run,
    live_course,
    open_planner_session,
    scope_spend,
)
from wiser.state_keys import WEBHOOK_HEALTH

log = get_logger(__name__)


def create_app(
    *,
    db: Database,
    settings: Settings,
    clock: Clock,
    ingestor: Ingestor,
    adapter: ChannelAdapter,
    watchdog: Watchdog,
    alerter: Alerter | None = None,
    gateway: ModelGateway | None = None,
    lifespan_hook: Any = None,
    dashboard: APIRouter | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if lifespan_hook is not None:
            async with lifespan_hook(app):
                yield
        else:
            yield

    app = FastAPI(title="Wiser", version="0.1.0", lifespan=lifespan)
    router = APIRouter()

    @router.post(settings.webhook_path)
    async def receive_webhook(
        request: Request,
        response: Response,
        x_telegram_bot_api_secret_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        # Telegram sets this header when setWebhook was called with a secret.
        # It is the only authentication the webhook path has.
        if settings.webhook_secret_token and (
            x_telegram_bot_api_secret_token != settings.webhook_secret_token
        ):
            log.warning("webhook request rejected: bad secret token")
            response.status_code = status.HTTP_403_FORBIDDEN
            return {"ok": False, "reason": "forbidden"}

        try:
            raw = await request.json()
        except Exception:  # noqa: BLE001  a malformed body is not retryable
            response.status_code = status.HTTP_400_BAD_REQUEST
            return {"ok": False, "reason": "malformed"}

        update = adapter.normalise(raw)
        if update is None:
            # Not an update at all. Acknowledging stops Telegram retrying
            # something that can never succeed.
            log.warning("webhook payload was not an update")
            return {"ok": True, "outcome": "ignored"}

        try:
            result = await ingestor.ingest_committed(update, transport=Transport.WEBHOOK)
        except Exception as exc:
            log.exception("webhook persist failed", extra={"error_class": type(exc).__name__})
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return {"ok": False, "reason": "storage_unavailable"}

        if result.outcome is IngestOutcome.REJECTED:
            # Acknowledged on purpose. The sender is not allowlisted, so a
            # retry would deliver the same rejected update forever.
            return {"ok": True, "outcome": "rejected", "reason": str(result.reason)}
        return {"ok": True, "outcome": str(result.outcome)}

    @router.get("/health")
    async def health() -> JSONResponse:
        now = clock.now()
        try:
            async with db.acquire() as conn:
                counts = await health_counts(conn, now=now)
                last_run = await last_successful_run(conn)
                webhook_state = await get_state(conn, WEBHOOK_HEALTH)
                course = await live_course(conn)
                session = await open_planner_session(conn)
                course_spend = await scope_spend(conn, course.budget_scope) if course else None
        except Exception as exc:
            log.exception("health check failed", extra={"error_class": type(exc).__name__})
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "unavailable", "reason": "database_unavailable"},
            )

        scheduler = await watchdog.status(now)
        quiet_hours = settings.quiet_hours
        quiet_now = quiet_hours.is_quiet(now)

        body: dict[str, Any] = {
            "status": "ok",
            "transport": str(settings.transport_mode),
            "inbox_depth": counts["inbox_depth"],
            "outbox_depth": counts["outbox_depth"],
            "due_timers": counts["due_timers"],
            "pending_timers": counts["pending_timers"],
            "dead_events": counts["dead_events"],
            "dead_messages": counts["dead_messages"],
            "held_messages": counts["held_messages"],
            "last_run": last_run["finished_at"].isoformat() if last_run else None,
            "last_run_age_s": (
                round((now - last_run["finished_at"]).total_seconds(), 1)
                if last_run and last_run["finished_at"]
                else None
            ),
            "scheduler": {
                "last_tick": scheduler.last_tick.isoformat() if scheduler.last_tick else None,
                "age_s": round(scheduler.age_seconds, 1) if scheduler.age_seconds else None,
                "stalled": scheduler.stalled,
                "threshold_s": scheduler.threshold_seconds,
            },
            "quiet_hours": {
                "enabled": settings.quiet_hours_enabled,
                "active": quiet_now,
                "window_end": quiet_hours.window_end(now).isoformat() if quiet_now else None,
            },
            "webhook": webhook_state
            or {
                "healthy": None,
                "pending_update_count": None,
                "last_error_at": None,
                "last_error_message": None,
                "checked_at": None,
            },
            "alerting": {"last_error": alerter.last_error if alerter else None},
        }

        # S1 of the model gateway plan, and MG-AC-6 and MG-AC-12 both read
        # from here. No concept, goal or syllabus text appears: this is an
        # operational view, and PRD 7.1 applies to it as much as to the log.
        if gateway is not None:
            body["model"] = {
                "client": gateway.client_name,
                "default_model": settings.model_default,
                "overrides": sorted(settings.model_overrides),
                "spend_today_usd": float(await gateway.spend_today(now)),
                "daily_threshold_usd": float(settings.daily_spend_alert_usd),
                "course_ceiling_usd": float(settings.course_spend_ceiling_usd),
            }
        body["course"] = {
            "id": course.id if course else None,
            "status": str(course.status) if course else None,
            "spend_usd": float(course_spend) if course_spend is not None else None,
            "session_id": session.id if session else None,
            "session_status": str(session.status) if session else None,
            "planner_step": str(session.step) if session else None,
            "paused_reason": session.paused_reason if session else None,
        }

        degraded = (
            scheduler.stalled
            or counts["dead_events"] > 0
            or counts["dead_messages"] > 0
            or (webhook_state or {}).get("healthy") is False
            # A course paused on its ceiling is waiting on a person, and it
            # is invisible anywhere else an operator looks.
            or (session is not None and session.status is SessionStatus.PAUSED)
        )
        if degraded:
            body["status"] = "degraded"
        return JSONResponse(content=body)

    app.include_router(router)
    if dashboard is not None:
        # ADR 0022 decision 2. Its own prefix, never on the webhook path.
        app.include_router(dashboard)
    return app
