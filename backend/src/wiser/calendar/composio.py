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
    BusyBlock,
    CalendarAuthError,
    CalendarConnection,
    CalendarError,
    CalendarTimeoutError,
)

FREE_BUSY_TOOL = "GOOGLECALENDAR_FREE_BUSY_QUERY"
TERMINAL_STATUSES = frozenset({"FAILED", "EXPIRED", "INACTIVE", "REVOKED"})


def _instant(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def busy_ranges(data: Any) -> list[BusyBlock]:
    """Every ``busy`` list found in the tool's data, as busy blocks.

    The data is searched rather than addressed by path, because Composio
    documents its shape only as a string. Anything that is not a start and an
    end is ignored: no title, attendee or description is ever read.
    """
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            raise CalendarError("the free and busy data was not JSON") from None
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

    async def busy(
        self, *, connection: CalendarConnection, start: datetime, end: datetime
    ) -> list[BusyBlock]:
        body = await self._request(
            "POST",
            f"/tools/execute/{FREE_BUSY_TOOL}",
            {
                "connected_account_id": connection.account_id,
                "user_id": connection.user_id,
                "arguments": {
                    "items": [{"id": "primary"}],
                    "timeMin": start.astimezone(UTC).isoformat(),
                    "timeMax": end.astimezone(UTC).isoformat(),
                    "timeZone": "UTC",
                },
            },
        )
        if not isinstance(body, dict) or not body.get("successful", False):
            state = await self.status(connection.account_id)
            if state in TERMINAL_STATUSES:
                raise CalendarAuthError(f"the calendar connection is {state.lower()}")
            raise CalendarError("the free and busy query failed")
        return busy_ranges(body.get("data"))

    async def raw_free_busy(
        self, *, connection: CalendarConnection, start: datetime, end: datetime
    ) -> dict[str, Any]:
        """DA-AC-19's recorder. The tool's raw response with every identifier
        replaced, for a contract fixture. Never used on the picking path."""
        body = await self._request(
            "POST",
            f"/tools/execute/{FREE_BUSY_TOOL}",
            {
                "connected_account_id": connection.account_id,
                "user_id": connection.user_id,
                "arguments": {
                    "items": [{"id": "primary"}],
                    "timeMin": start.astimezone(UTC).isoformat(),
                    "timeMax": end.astimezone(UTC).isoformat(),
                    "timeZone": "UTC",
                },
            },
        )
        text = json.dumps(body)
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
