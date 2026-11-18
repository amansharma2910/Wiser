"""Postgres access.

One asyncpg pool for the whole process. Every module acquires from it, and
nothing else in the system holds state, per ADR 0001 as amended by ADR 0004.

The advisory lock helper is load bearing for M9 and M16. It takes a dedicated
pooled connection and holds it for the duration of the run, because an
advisory lock is scoped to a session: when the process dies the connection
dies and Postgres drops the lock. That is the crash semantics M16 needs and
the reason a lease table was rejected for this purpose in ADR 0001.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import asyncpg

from wiser.logging import get_logger

log = get_logger(__name__)


async def _init_connection(conn: asyncpg.Connection) -> None:
    """Return jsonb as Python objects rather than strings."""
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
    await conn.set_type_codec("json", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


class Database:
    def __init__(self, dsn: str, *, min_size: int = 2, max_size: int = 10) -> None:
        self._dsn = dsn
        self._min_size = min_size
        self._max_size = max_size
        self._pool: asyncpg.Pool | None = None

    @property
    def pool(self) -> asyncpg.Pool:
        if self._pool is None:
            raise RuntimeError("database is not connected")
        return self._pool

    @property
    def connected(self) -> bool:
        return self._pool is not None

    async def connect(self, *, retries: int = 10, delay: float = 1.0) -> None:
        last: Exception | None = None
        for attempt in range(1, retries + 1):
            try:
                self._pool = await asyncpg.create_pool(
                    self._dsn,
                    min_size=self._min_size,
                    max_size=self._max_size,
                    init=_init_connection,
                    command_timeout=30,
                )
                return
            except (OSError, asyncpg.PostgresError) as exc:  # pragma: no cover - timing
                last = exc
                log.warning(
                    "database connect failed, retrying",
                    extra={"attempt": attempt, "error_class": type(exc).__name__},
                )
                await asyncio.sleep(delay)
        raise RuntimeError(f"could not connect to Postgres after {retries} attempts") from last

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[asyncpg.Connection]:
        async with self.pool.acquire() as conn:
            yield conn

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[asyncpg.Connection]:
        async with self.pool.acquire() as conn, conn.transaction():
            yield conn

    @asynccontextmanager
    async def advisory_lock(self, key: int) -> AsyncIterator[bool]:
        """Try to take the single-run lock. Yields whether it was acquired.

        The connection is held for the whole block. Nothing else may use it,
        which is why it is acquired directly rather than passed in.
        """
        async with self.pool.acquire() as conn:
            acquired: bool = await conn.fetchval("select pg_try_advisory_lock($1)", key)
            try:
                yield bool(acquired)
            finally:
                if acquired:
                    try:
                        await conn.fetchval("select pg_advisory_unlock($1)", key)
                    except Exception:  # noqa: BLE001  pragma: no cover
                        log.warning("advisory unlock failed; connection teardown will release it")

    async def fetch(self, query: str, *args: Any) -> list[asyncpg.Record]:
        async with self.acquire() as conn:
            return await conn.fetch(query, *args)

    async def fetchval(self, query: str, *args: Any) -> Any:
        async with self.acquire() as conn:
            return await conn.fetchval(query, *args)

    async def fetchrow(self, query: str, *args: Any) -> asyncpg.Record | None:
        async with self.acquire() as conn:
            return await conn.fetchrow(query, *args)

    async def execute(self, query: str, *args: Any) -> str:
        async with self.acquire() as conn:
            return await conn.execute(query, *args)
