"""Composio calendar adapter: contract cases (ADR 0023, DA-AC-19, slot-picker
v2 S3).

Recorded responses replayed through ``httpx.MockTransport``. The free and
busy payload is the recorded shape, with ``data`` as a JSON string; a second
case serves it as an object, since Composio documents the field only as a
string. Manual test 44 step 8b replaces the fixture with a real capture.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from wiser.calendar.base import CalendarAuthError, CalendarConnection, CalendarError
from wiser.calendar.composio import FREE_BUSY_TOOL, ComposioCalendarAdapter, busy_ranges

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
CONNECTION = CalendarConnection(account_id="ca_123", user_id="wiser-learner")
START = datetime(2026, 11, 26, 18, 0, tzinfo=UTC)
END = datetime(2026, 11, 26, 21, 0, tzinfo=UTC)


def recorded() -> dict:
    return json.loads((FIXTURES / "composio_freebusy.json").read_text())


def adapter(handler) -> ComposioCalendarAdapter:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return ComposioCalendarAdapter(
        "composio-key", auth_config_id="ac_1", base_url="https://composio.test", client=client
    )


class TestFreeBusy:
    async def test_the_recorded_payload_parses_to_busy_blocks(self):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["path"] = request.url.path
            seen["key"] = request.headers.get("x-api-key")
            seen["body"] = json.loads(request.content)
            return httpx.Response(200, json=recorded())

        blocks = await adapter(handler).busy(connection=CONNECTION, start=START, end=END)
        assert seen["path"] == f"/api/v3.1/tools/execute/{FREE_BUSY_TOOL}"
        assert seen["key"] == "composio-key"
        assert seen["body"]["connected_account_id"] == "ca_123"
        assert seen["body"]["arguments"]["items"] == [{"id": "primary"}]
        assert [(b.start.hour, b.end.hour, b.end.minute) for b in blocks] == [
            (18, 19, 0),
            (20, 21, 0),
        ]

    async def test_data_as_an_object_parses_the_same(self):
        body = recorded() | {"data": json.loads(recorded()["data"])}
        blocks = await adapter(lambda r: httpx.Response(200, json=body)).busy(
            connection=CONNECTION, start=START, end=END
        )
        assert len(blocks) == 2

    def test_only_start_and_end_are_ever_read(self):
        data = {"calendars": {"primary": {"busy": [
            {"start": "2026-11-26T18:00:00Z", "end": "2026-11-26T19:00:00Z",
             "summary": "Dentist", "attendees": ["x@example.com"]},
        ]}}}  # fmt: skip
        [block] = busy_ranges(data)
        assert set(vars(block)) == {"start", "end"}

    def test_data_with_no_busy_list_is_an_error(self):
        with pytest.raises(CalendarError):
            busy_ranges({"calendars": {}})

    async def test_a_failed_tool_call_on_a_revoked_account_is_an_auth_error(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, json={"id": "ca_123", "status": "REVOKED"})
            return httpx.Response(200, json={"data": None, "error": "x", "successful": False})

        with pytest.raises(CalendarAuthError):
            await adapter(handler).busy(connection=CONNECTION, start=START, end=END)

    async def test_a_failed_tool_call_on_an_active_account_is_an_ordinary_error(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, json={"id": "ca_123", "status": "ACTIVE"})
            return httpx.Response(200, json={"data": None, "error": "x", "successful": False})

        with pytest.raises(CalendarError) as raised:
            await adapter(handler).busy(connection=CONNECTION, start=START, end=END)
        assert not isinstance(raised.value, CalendarAuthError)

    async def test_a_rejected_composio_key_is_never_a_learner_reconnect(self):
        with pytest.raises(CalendarError) as raised:
            await adapter(lambda r: httpx.Response(401)).busy(
                connection=CONNECTION, start=START, end=END
            )
        assert not isinstance(raised.value, CalendarAuthError)


class TestConnectionLifecycle:
    async def test_link_returns_the_account_and_the_url(self):
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/api/v3.1/connected_accounts/link"
            body = json.loads(request.content)
            assert body == {"auth_config_id": "ac_1", "user_id": "wiser-learner"}
            return httpx.Response(
                200,
                json={
                    "connected_account_id": "ca_9",
                    "redirect_url": "https://connect.composio.test/x",
                    "link_token": "lt",
                    "expires_at": "2026-11-26T00:00:00Z",
                },
            )

        assert await adapter(handler).link(user_id="wiser-learner") == (
            "ca_9",
            "https://connect.composio.test/x",
        )

    async def test_status_reads_only_the_status(self):
        body = {"id": "ca_9", "status": "active", "data": {"access_token": "never-read"}}
        assert await adapter(lambda r: httpx.Response(200, json=body)).status("ca_9") == "ACTIVE"

    async def test_revoke_then_delete_and_delete_runs_even_if_revoke_fails(self):
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append((request.method, request.url.path))
            if request.url.path.endswith("/revoke"):
                return httpx.Response(500)
            return httpx.Response(200, json={"success": True})

        with pytest.raises(CalendarError):
            await adapter(handler).revoke(connection=CONNECTION)
        assert calls == [
            ("POST", "/api/v3.1/connected_accounts/ca_123/revoke"),
            ("DELETE", "/api/v3.1/connected_accounts/ca_123"),
        ]

    async def test_the_fixture_recorder_redacts_identifiers(self):
        body = recorded() | {"connected_account_id": "ca_123", "log_id": "log_77"}
        raw = await adapter(lambda r: httpx.Response(200, json=body)).raw_free_busy(
            connection=CONNECTION, start=START, end=END
        )
        text = json.dumps(raw)
        assert "ca_123" not in text and "log_77" not in text


class TestExactToolsAndTimeouts:
    """SP-AC-11 against the literal slugs, not the module's own constants, so
    a renamed constant cannot hide a wrong tool; and SP-AC-4's timeout path
    through a real httpx timeout."""

    FREE_BUSY = "/api/v3.1/tools/execute/GOOGLECALENDAR_FREE_BUSY_QUERY"
    LIST = "/api/v3.1/tools/execute/GOOGLECALENDAR_LIST_CALENDARS"

    async def test_picking_executes_the_free_and_busy_tool_and_nothing_else(self):
        paths = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append((request.method, request.url.path))
            return httpx.Response(200, json=recorded())

        await adapter(handler).busy(connection=CONNECTION, start=START, end=END)
        assert paths == [("POST", self.FREE_BUSY)]
        assert all("/tools/execute/" not in p or p == self.FREE_BUSY for _, p in paths)

    async def test_listing_calendars_executes_only_the_list_tool(self):
        paths = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            return httpx.Response(
                200,
                json={"successful": True, "data": {"items": [{"id": "primary", "primary": True}]}},
            )

        await adapter(handler).calendars(connection=CONNECTION)
        assert paths == [self.LIST]

    async def test_a_slow_composio_answer_is_a_calendar_timeout(self):
        from wiser.calendar.base import CalendarTimeoutError

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("no answer inside the bound", request=request)

        with pytest.raises(CalendarTimeoutError):
            await adapter(handler).busy(connection=CONNECTION, start=START, end=END)
