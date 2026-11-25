"""The calendar through Composio, hand-rolled on httpx (ADR 0023).

Composio holds the Google Calendar grant on its managed app; Wiser holds a
connected account id and the Composio user id, and nothing else.

* ``link``: ``POST /api/v3.1/connected_accounts/link`` with the auth config and
  user id. Returns the account id at once and the URL to send the learner to.
* ``status``: ``GET /api/v3.1/connected_accounts/{id}``, read for ``status``
  only. The body can carry token fields, so it is never logged, stored or
  passed on (decision 2).
* ``busy``: ``POST /api/v3.1/tools/execute/GOOGLECALENDAR_FREE_BUSY_QUERY``.
  Composio documents ``data`` only as a string, so it is parsed whether it
  arrives as JSON text or an object, and only the ``start`` and ``end`` of
  busy ranges are read (decision 1).
* ``calendars``: ``GOOGLECALENDAR_LIST_CALENDARS``, for the learner's choice
  of calendars counted as busy (slot-picker C2). Ids, names and the primary
  flag are read; nothing else.
* ``revoke``: revoke, then delete (decision 4). Delete runs even when revoke
  fails, and the first failure is raised afterwards for the one alert.

A tool call that fails is checked against the account's status: a terminal
status is an auth failure, so the learner is asked once to reconnect; any
other failure is an ordinary calendar error and the fixed slot is used.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import httpx

from wiser.calendar.base import (
    PRIMARY,
    BusyBlock,
    CalendarAuthError,
    CalendarConnection,
    CalendarError,
    CalendarInfo,
    CalendarTimeoutError,
)
from wiser.logging import get_logger

log = get_logger(__name__)

FREE_BUSY_TOOL = "GOOGLECALENDAR_FREE_BUSY_QUERY"
LIST_CALENDARS_TOOL = "GOOGLECALENDAR_LIST_CALENDARS"
# A learner with more calendars than this many pages is not a case Wiser has.
MAX_CALENDAR_PAGES = 5
TERMINAL_STATUSES = frozenset({"FAILED", "EXPIRED", "INACTIVE", "REVOKED"})


def _instant(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _parsed(data: Any) -> Any:
    if isinstance(data, str):
        try:
            return json.loads(data)
        except ValueError:
            raise CalendarError("the calendar data was not JSON") from None
    return data


def calendar_errors(data: Any) -> tuple[int, int]:
    """(calendars answered, calendars that reported errors) in a free and
    busy response, read from Google's ``calendars`` object keyed by id. A
    calendar Google could not read is otherwise silently free."""
    data = _parsed(data)
    answered = failed = 0

    def walk(node: Any) -> None:
        nonlocal answered, failed
        if isinstance(node, dict):
            calendars = node.get("calendars")
            if isinstance(calendars, dict):
                for entry in calendars.values():
                    if isinstance(entry, dict):
                        answered += 1
                        if entry.get("errors"):
                            failed += 1
                return
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data)
    return answered, failed


def calendar_list(data: Any) -> tuple[list[CalendarInfo], str | None]:
    """The calendars in one page of a list response, and the next page's
    token. Searched rather than addressed, like the busy ranges."""
    data = _parsed(data)
    found: list[CalendarInfo] = []
    token: str | None = None

    def walk(node: Any) -> None:
        nonlocal token
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("nextPageToken", "next_page_token") and isinstance(value, str):
                    token = value or None
                elif key in ("items", "calendars") and isinstance(value, list):
                    for item in value:
                        if isinstance(item, dict) and isinstance(item.get("id"), str):
                            name = item.get("summaryOverride") or item.get("summary")
                            found.append(
                                CalendarInfo(
                                    id=item["id"],
                                    name=str(name) if name else "Untitled calendar",
                                    primary=bool(item.get("primary")),
                                )
                            )
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data)
    return found, token


def busy_ranges(data: Any) -> list[BusyBlock]:
    """Every ``busy`` list found in the tool's data, as busy blocks.

    The data is searched rather than addressed by path, because Composio
    documents its shape only as a string. Anything that is not a start and an
    end is ignored: no title, attendee or description is ever read.
    """
    data = _parsed(data)
    blocks: list[BusyBlock] = []
    found = False

    def walk(node: Any) -> None:
        nonlocal found
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "busy" and isinstance(value, list):
                    found = True
                    for item in value:
                        if isinstance(item, dict):
                            start, end = _instant(item.get("start")), _instant(item.get("end"))
                            if start is not None and end is not None and end > start:
                                blocks.append(BusyBlock(start=start, end=end))
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data)
    if not found:
        raise CalendarError("the free and busy data held no busy list")
    return sorted(blocks, key=lambda b: b.start)


class ComposioCalendarAdapter:
    name = "composio"

    def __init__(
        self,
        api_key: str,
        *,
        auth_config_id: str,
        base_url: str = "https://backend.composio.dev",
        timeout: float = 5.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("a Composio API key is required")
        self._key = api_key
        self._auth_config_id = auth_config_id
        self._base = f"{base_url.rstrip('/')}/api/v3.1"
        self._timeout = timeout
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def _request(self, method: str, path: str, body: dict | None = None) -> Any:
        try:
            response = await self._client.request(
                method,
                f"{self._base}{path}",
                headers={"x-api-key": self._key},
                json=body,
                timeout=self._timeout,
            )
        except httpx.TimeoutException:
            raise CalendarTimeoutError(f"Composio {path.split('/')[1]} timed out") from None
        except httpx.HTTPError as exc:
            raise CalendarError(f"Composio request failed: {type(exc).__name__}") from None
        if response.status_code >= 400:
            # A rejected Composio key is the operator's problem, not a broken
            # learner connection, so it is an ordinary error, never auth.
            raise CalendarError(f"Composio returned {response.status_code}")
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError:
            raise CalendarError("Composio returned a non-JSON body") from None

    async def link(self, *, user_id: str) -> tuple[str, str]:
        body = await self._request(
            "POST",
            "/connected_accounts/link",
            {"auth_config_id": self._auth_config_id, "user_id": user_id},
        )
        account_id, url = body.get("connected_account_id"), body.get("redirect_url")
        if not isinstance(account_id, str) or not isinstance(url, str):
            raise CalendarError("Composio's link response had no account or URL")
        return account_id, url

    async def status(self, account_id: str) -> str:
        body = await self._request("GET", f"/connected_accounts/{account_id}")
        value = body.get("status") if isinstance(body, dict) else None
        return str(value).upper() if value else "UNKNOWN"

    def _free_busy_body(
        self,
        connection: CalendarConnection,
        start: datetime,
        end: datetime,
        calendars: tuple[str, ...],
    ) -> dict[str, Any]:
        return {
            "connected_account_id": connection.account_id,
            "user_id": connection.user_id,
            "arguments": {
                "items": [{"id": calendar_id} for calendar_id in calendars],
                "timeMin": start.astimezone(UTC).isoformat(),
                "timeMax": end.astimezone(UTC).isoformat(),
                "timeZone": "UTC",
            },
        }

    async def _tool(self, tool: str, connection: CalendarConnection, body: dict) -> Any:
        """Execute one tool; a failed call on an account in a terminal status
        is an auth failure, anything else an ordinary error."""
        result = await self._request("POST", f"/tools/execute/{tool}", body)
        if not isinstance(result, dict) or not result.get("successful", False):
            state = await self.status(connection.account_id)
            if state in TERMINAL_STATUSES:
                raise CalendarAuthError(f"the calendar connection is {state.lower()}")
            raise CalendarError("the calendar tool call failed")
        return result.get("data")

    async def busy(
        self,
        *,
        connection: CalendarConnection,
        start: datetime,
        end: datetime,
        calendars: tuple[str, ...] = (PRIMARY,),
    ) -> list[BusyBlock]:
        data = await self._tool(
            FREE_BUSY_TOOL, connection, self._free_busy_body(connection, start, end, calendars)
        )
        answered, failed = calendar_errors(data)
        if failed and failed >= answered:
            raise CalendarError("no chosen calendar could be read")
        if failed:
            # Counts only: a calendar id can be an email address.
            log.warning(
                "some chosen calendars could not be read",
                extra={"failed": failed, "answered": answered},
            )
        return busy_ranges(data)

    async def calendars(self, *, connection: CalendarConnection) -> list[CalendarInfo]:
        """Slot-picker C2. Every calendar the connection can read free and
        busy time from, primary first."""
        found: list[CalendarInfo] = []
        token: str | None = None
        for _ in range(MAX_CALENDAR_PAGES):
            arguments: dict[str, Any] = {"min_access_role": "freeBusyReader", "max_results": 250}
            if token:
                arguments["page_token"] = token
            data = await self._tool(
                LIST_CALENDARS_TOOL,
                connection,
                {
                    "connected_account_id": connection.account_id,
                    "user_id": connection.user_id,
                    "arguments": arguments,
                },
            )
            page, token = calendar_list(data)
            found += page
            if not token:
                break
        unique = {info.id: info for info in found}
        return sorted(unique.values(), key=lambda info: (not info.primary, info.name.lower()))

    async def raw_free_busy(
        self,
        *,
        connection: CalendarConnection,
        start: datetime,
        end: datetime,
        calendars: tuple[str, ...] = (PRIMARY,),
    ) -> dict[str, Any]:
        """DA-AC-19's recorder. The tool's raw response with every identifier
        replaced, for a contract fixture. Never used on the picking path.
        Calendar ids are replaced too, because Google keys the response by
        them and an id can be an email address."""
        body = await self._request(
            "POST",
            f"/tools/execute/{FREE_BUSY_TOOL}",
            self._free_busy_body(connection, start, end, calendars),
        )
        text = json.dumps(body)
        named = [c for c in calendars if c != PRIMARY]
        for index, calendar_id in enumerate(named, start=1):
            text = text.replace(calendar_id, f"calendar-{index}")
        for secret in (connection.account_id, connection.user_id):
            if secret:
                text = text.replace(secret, "redacted")
        redacted = json.loads(text)
        if isinstance(redacted, dict) and "log_id" in redacted:
            redacted["log_id"] = "redacted"
        return redacted

    async def revoke(self, *, connection: CalendarConnection) -> None:
        first: CalendarError | None = None
        try:
            await self._request("POST", f"/connected_accounts/{connection.account_id}/revoke", {})
        except CalendarError as exc:
            first = exc
        try:
            await self._request("DELETE", f"/connected_accounts/{connection.account_id}")
        except CalendarError as exc:
            first = first or exc
        if first is not None:
            raise first

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
