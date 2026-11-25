"""The calendar connection's two halves (ADR 0023 decisions 3 and 4).

``CalendarActions`` runs in the worker, as part of the settings owner: it
writes the connection row under the run lock and revokes at Composio on a
disconnect. ``CalendarRoutes`` runs in the API: it starts a connection, polls
its status, and asks for a disconnect, each by an internal event, so no
course-affecting write happens on the request path.

A change of connection re-picks the next check-in. The re-pick is its own
follow-up event, because the slot picker reads the connection row and the
row is only committed when this run commits.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from wiser.alerts.base import AlertType
from wiser.calendar.base import PRIMARY, CalendarConnection, CalendarError
from wiser.db import Database
from wiser.logging import get_logger
from wiser.models import DomainOp, DomainWrite, EventKind, EventRecord, RunOutcome
from wiser.repository import calendar_connection, insert_internal_event
from wiser.schedule_names import SETTINGS_OWNER
from wiser.telemetry.base import Event, Telemetry

log = get_logger(__name__)

TERMINAL = frozenset({"FAILED", "EXPIRED", "INACTIVE", "REVOKED"})


def _repick(outcome: RunOutcome) -> None:
    outcome.writes.append(
        DomainWrite(
            op=DomainOp.ENQUEUE_CONTINUATION,
            payload={"payload": {"owner": SETTINGS_OWNER, "action": "calendar_repick"}},
        )
    )


class CalendarActions:
    actions = frozenset(
        {
            "calendar_pending",
            "calendar_connected",
            "calendar_failed",
            "calendar_disconnect",
            "calendar_repick",
            "calendar_busy_set",
        }
    )

    def __init__(
        self,
        *,
        adapter: Any | None,
        db: Database,
        telemetry: Telemetry,
        alerter: Any | None,
        user_id: str,
    ) -> None:
        self._adapter = adapter
        self._db = db
        self._telemetry = telemetry
        self._alerter = alerter
        self._user_id = user_id

    async def handle(
        self, event: EventRecord, *, outcome: RunOutcome, sessions, sctx, now: datetime
    ) -> None:
        action = event.payload.get("action")
        account_id = event.payload.get("account_id")
        if action == "calendar_pending":
            outcome.writes.append(
                DomainWrite(
                    op=DomainOp.CALENDAR_PENDING,
                    payload={"account_id": account_id, "user_id": self._user_id},
                )
            )
        elif action == "calendar_connected":
            async with self._db.acquire() as conn:
                row = await calendar_connection(conn)
            if row is not None and row["connected_account_id"] == account_id:
                return
            queued = any(
                w.op is DomainOp.CALENDAR_CONNECTED and w.payload.get("account_id") == account_id
                for w in outcome.writes
            )
            if queued:
                # Two polls in one batch: the first is not committed yet.
                return
            outcome.writes.append(
                DomainWrite(
                    op=DomainOp.CALENDAR_CONNECTED,
                    payload={"account_id": account_id, "user_id": self._user_id},
                )
            )
            self._telemetry.emit(Event.CALENDAR_CONNECTED, {"provider": "composio"})
            _repick(outcome)
        elif action == "calendar_failed":
            outcome.writes.append(
                DomainWrite(
                    op=DomainOp.CALENDAR_PENDING_CLEARED, payload={"account_id": account_id}
                )
            )
            self._telemetry.emit(
                Event.CALENDAR_CONNECT_FAILED, {"status": str(event.payload.get("status")).lower()}
            )
        elif action == "calendar_busy_set":
            # Slot-picker C2. Applied only to the account connected now; a
            # choice that raced a reconnect is dropped by the write itself.
            ids = [str(i) for i in event.payload.get("calendar_ids") or []]
            outcome.writes.append(
                DomainWrite(
                    op=DomainOp.CALENDAR_BUSY_SET,
                    payload={"account_id": account_id, "calendar_ids": ids},
                )
            )
            self._telemetry.emit(
                Event.CALENDARS_CHOSEN,
                {"count": len(ids), "primary_included": PRIMARY in ids},
            )
            _repick(outcome)
        elif action == "calendar_disconnect":
            await self._disconnect(outcome)
        elif action == "calendar_repick" and sessions is not None and sctx is not None:
            await sessions.repick_checkin(sctx, now=now)

    async def _disconnect(self, outcome: RunOutcome) -> None:
        async with self._db.acquire() as conn:
            row = await calendar_connection(conn)
        outcome.writes.append(DomainWrite(op=DomainOp.CALENDAR_REMOVED, payload={}))
        self._telemetry.emit(Event.CALENDAR_DISCONNECTED, {"reason": "dashboard"})
        _repick(outcome)
        if row is None or not row["connected_account_id"] or self._adapter is None:
            return
        connection = CalendarConnection(
            account_id=row["connected_account_id"],
            user_id=row["composio_user_id"] or self._user_id,
        )
        try:
            await self._adapter.revoke(connection=connection)
        except CalendarError as exc:
            # Decision 4: the local row is cleared regardless, so Wiser stops
            # using it; the remote failure is an operator's job.
            log.warning("could not revoke the calendar at Composio", extra={"error": str(exc)})
            if self._alerter is not None:
                try:
                    await self._alerter.raise_alert(
                        AlertType.CALENDAR_REVOKE_FAILED,
                        "Wiser: the calendar could not be revoked at Composio",
                        "Wiser no longer uses the calendar. Remove the connection in Composio "
                        "and check Google's third-party access page.",
                    )
                except Exception:
                    log.exception("could not raise the calendar revoke alert")


class CalendarChoice(BaseModel):
    calendar_ids: list[str]


class CalendarRoutes:
    """The dashboard's calendar routes (ADR 0023 decision 3)."""

    def __init__(self, *, adapter: Any | None, db: Database, telemetry: Telemetry, user_id: str):
        self._adapter = adapter
        self._db = db
        self._telemetry = telemetry
        self._user_id = user_id

    async def _event(self, now: datetime, **payload: Any) -> None:
        async with self._db.transaction() as conn:
            await insert_internal_event(
                conn,
                kind=EventKind.SETTINGS,
                payload={"owner": SETTINGS_OWNER, **payload},
                chat_id=None,
                correlation_id="dashboard-calendar",
                now=now,
            )

    async def state(self) -> dict[str, Any]:
        async with self._db.acquire() as conn:
            row = await calendar_connection(conn)
        if self._adapter is None:
            state = "unavailable"
        elif row is None:
            state = "not_connected"
        elif row["connected_account_id"]:
            state = "connected"
        elif row["pending_account_id"]:
            state = "pending"
        else:
            state = "needs_reconnecting"
        return {
            "state": state,
            "pending": bool(row and row["pending_account_id"]),
            # Slot-picker C2: how many calendars count as busy, 1 by default.
            "busy_calendars": len(row["busy_calendars"] or [PRIMARY])
            if row is not None and row["connected_account_id"]
            else None,
            "connected_at": row["connected_at"].isoformat()
            if row is not None and row["connected_at"] and row["connected_account_id"]
            else None,
        }

    def register(self, router: APIRouter, *, linked, clock) -> None:
        @router.post("/calendar/connect")
        async def connect(who=Depends(linked)) -> dict[str, Any]:
            if self._adapter is None:
                raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "calendar_not_configured")
            try:
                account_id, url = await self._adapter.link(user_id=self._user_id)
            except CalendarError:
                raise HTTPException(status.HTTP_502_BAD_GATEWAY, "composio_unavailable") from None
            await self._event(clock.now(), action="calendar_pending", account_id=account_id)
            self._telemetry.emit(Event.CALENDAR_CONNECT_STARTED, {})
            return {"redirect_url": url}

        @router.get("/calendar/status")
        async def calendar_status(who=Depends(linked)) -> dict[str, Any]:
            async with self._db.acquire() as conn:
                row = await calendar_connection(conn)
            pending = row["pending_account_id"] if row is not None else None
            if pending and self._adapter is not None:
                try:
                    state = await self._adapter.status(pending)
                except CalendarError:
                    state = "UNKNOWN"
                if state == "ACTIVE":
                    await self._event(clock.now(), action="calendar_connected", account_id=pending)
                elif state in TERMINAL:
                    await self._event(
                        clock.now(), action="calendar_failed", account_id=pending, status=state
                    )
            return await self.state()

        async def connected() -> tuple[CalendarConnection, list[str] | None]:
            if self._adapter is None:
                raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "calendar_not_configured")
            async with self._db.acquire() as conn:
                row = await calendar_connection(conn)
            if row is None or not row["connected_account_id"]:
                raise HTTPException(status.HTTP_409_CONFLICT, "calendar_not_connected")
            connection = CalendarConnection(
                account_id=row["connected_account_id"],
                user_id=row["composio_user_id"] or self._user_id,
            )
            return connection, row["busy_calendars"]

        async def listed(connection: CalendarConnection):
            try:
                return await self._adapter.calendars(connection=connection)
            except CalendarError:
                raise HTTPException(status.HTTP_502_BAD_GATEWAY, "composio_unavailable") from None

        @router.get("/calendar/calendars")
        async def calendars(who=Depends(linked)) -> dict[str, Any]:
            """Slot-picker C2. The calendars to choose from, read live from
            Composio; names are shown here and stored nowhere."""
            connection, chosen = await connected()
            selected = set(chosen or [PRIMARY])
            infos = await listed(connection)
            return {
                "calendars": [
                    {
                        "id": info.id,
                        "name": info.name,
                        "primary": info.primary,
                        "selected": info.id in selected or (info.primary and PRIMARY in selected),
                    }
                    for info in infos
                ]
            }

        @router.post("/calendar/calendars", status_code=status.HTTP_202_ACCEPTED)
        async def choose(body: CalendarChoice, who=Depends(linked)) -> dict[str, Any]:
            """Slot-picker C2. Only calendars the connection lists now may be
            chosen, at least one; the primary calendar is stored by its alias.
            Applied by the worker, which then re-picks the next check-in."""
            connection, _ = await connected()
            infos = await listed(connection)
            known = {info.id: info for info in infos}
            wanted = list(dict.fromkeys(body.calendar_ids))
            if not wanted:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "choose_one")
            ids: list[str] = []
            for calendar_id in wanted:
                if calendar_id == PRIMARY:
                    ids.append(PRIMARY)
                elif calendar_id in known:
                    ids.append(PRIMARY if known[calendar_id].primary else calendar_id)
                else:
                    raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "unknown_calendar")
            await self._event(
                clock.now(),
                action="calendar_busy_set",
                account_id=connection.account_id,
                calendar_ids=list(dict.fromkeys(ids)),
            )
            return {"pending": True}

        @router.post("/calendar/disconnect", status_code=status.HTTP_202_ACCEPTED)
        async def disconnect(who=Depends(linked)) -> dict[str, Any]:
            await self._event(clock.now(), action="calendar_disconnect")
            return {"pending": True}
