"""Migration 0006: P5-AC-1.

Up and down on a database seeded the way Phase 4 left it: a calendar row
holding an encrypted token, a read list item, and the environment as the only
settings source. Up must convert the calendar row to "needs reconnecting",
backfill provenance to exa, and seed the settings row; down must restore the
Phase 4 shape.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration


def alembic(*args: str, dsn: str) -> int:
    return subprocess.run(
        ["alembic", *args],
        env=dict(os.environ, WISER_DATABASE_URL=dsn),
        capture_output=True,
        cwd=Path(__file__).resolve().parents[2],
        check=False,
    ).returncode


def environment_seed(dsn: str) -> dict[str, str]:
    """The schedule values the environment gives a fresh process, which is
    what migration 0006 seeds the settings row from (ADR 0022 decision 1)."""
    code = (
        "import json; from wiser.config import get_settings; s = get_settings(); "
        "print(json.dumps({'timezone': s.timezone, "
        "'quiet_hours_start': s.quiet_hours_start.strftime('%H:%M'), "
        "'quiet_hours_end': s.quiet_hours_end.strftime('%H:%M'), "
        "'checkin_window_start': s.checkin_window_start.strftime('%H:%M'), "
        "'checkin_window_end': s.checkin_window_end.strftime('%H:%M'), "
        "'checkin_fixed_slot': s.checkin_fixed_slot.strftime('%H:%M')}))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        env=dict(os.environ, WISER_DATABASE_URL=dsn),
        capture_output=True,
        text=True,
        cwd=Path(__file__).resolve().parents[2],
        check=True,
    )
    return json.loads(result.stdout.strip().splitlines()[-1])


async def columns(db, table: str) -> set[str]:
    rows = await db.fetch(
        "select column_name from information_schema.columns where table_name = $1", table
    )
    return {row["column_name"] for row in rows}


async def test_migration_0006_converts_backfills_and_reverses(db, migrated_database):
    assert alembic("downgrade", "0005", dsn=migrated_database) == 0
    try:
        assert "provider" not in await columns(db, "read_list_items")
        assert "token_ciphertext" in await columns(db, "calendar_connections")
        await db.execute(
            "insert into calendar_connections (id, token_ciphertext, scope, user_type, "
            "connected_at) values (1, 'ciphertext', 'calendar.freebusy', 'personal', now())"
        )
        session_id = await db.fetchval(
            "insert into planner_sessions (budget_scope, chat_id, status) "
            "values ('scope-m', 1, 'approved') returning id"
        )
        await db.execute(
            "insert into read_list_items (session_id, topic_index, url, url_canonical, domain, "
            "decision, reason, judge) values ($1, 0, 'https://a.test/x', 'a.test/x', 'a.test', "
            "'accepted', 'ok', 'score')",
            session_id,
        )
    finally:
        assert alembic("upgrade", "head", dsn=migrated_database) == 0

    row = await db.fetchrow("select * from calendar_connections")
    assert row["connected_account_id"] is None and row["reconnect_requested_at"] is None
    assert "token_ciphertext" not in await columns(db, "calendar_connections")
    assert await db.fetchval("select provider from read_list_items") == "exa"
    assert await db.fetchval("select count(*) from settings") == 1
    # P5-AC-1: seeded with the environment's values, not merely present.
    seeded = await db.fetchrow("select * from settings")
    expected = environment_seed(migrated_database)
    assert seeded["timezone"] == expected["timezone"]
    for name in expected.keys() - {"timezone"}:
        assert seeded[name].strftime("%H:%M") == expected[name], name
    # DA-AC-16 on the migrated row itself: the dashboard reads it as needing
    # reconnection. The one reconnect message for a row of this shape is
    # TestCase16MigratedConnection.
    from wiser.calendar.actions import CalendarRoutes
    from wiser.calendar.fake import FakeCalendarAdapter
    from wiser.telemetry.base import MemoryTelemetry

    routes = CalendarRoutes(
        adapter=FakeCalendarAdapter(), db=db, telemetry=MemoryTelemetry(), user_id="u"
    )
    assert (await routes.state())["state"] == "needs_reconnecting"
    assert {"transcript", "voice_duration_secs"} <= await columns(db, "events")

    assert alembic("downgrade", "0005", dsn=migrated_database) == 0
    try:
        assert await db.fetchval("select to_regclass('settings')") is None
        assert await db.fetchval("select count(*) from calendar_connections") == 0
    finally:
        assert alembic("upgrade", "head", dsn=migrated_database) == 0
