"""Migration 0006: P5-AC-1.

Up and down on a database seeded the way Phase 4 left it: a calendar row
holding an encrypted token, a read list item, and the environment as the only
settings source. Up must convert the calendar row to "needs reconnecting",
backfill provenance to exa, and seed the settings row; down must restore the
Phase 4 shape.
"""

from __future__ import annotations

import os
import subprocess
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
    assert {"transcript", "voice_duration_secs"} <= await columns(db, "events")

    assert alembic("downgrade", "0005", dsn=migrated_database) == 0
    try:
        assert await db.fetchval("select to_regclass('settings')") is None
        assert await db.fetchval("select count(*) from calendar_connections") == 0
    finally:
        assert alembic("upgrade", "head", dsn=migrated_database) == 0
