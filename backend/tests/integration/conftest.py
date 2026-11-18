"""Fixtures for tests that need Postgres and, in some cases, the HTTP app."""

from __future__ import annotations

import httpx
import pytest

from wiser.api.app import create_app
from wiser.api.watchdog import Watchdog
from wiser.scheduler.service import Scheduler
from wiser.sender.service import Sender
from wiser.worker.service import Worker


@pytest.fixture
def watchdog(db, settings, clock, alerter) -> Watchdog:
    return Watchdog(db, settings=settings, clock=clock, alerter=alerter)


@pytest.fixture
def app(db, settings, clock, ingestor, normaliser, watchdog, alerter):
    return create_app(
        db=db,
        settings=settings,
        clock=clock,
        ingestor=ingestor,
        adapter=normaliser,
        watchdog=watchdog,
        alerter=alerter,
    )


@pytest.fixture
async def client(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://wiser.test") as c:
        yield c


@pytest.fixture
def worker(db, settings, clock, telemetry, alerter) -> Worker:
    return Worker(db, settings=settings, clock=clock, telemetry=telemetry, alerter=alerter)


@pytest.fixture
def sender(db, adapter, settings, clock, telemetry, alerter) -> Sender:
    return Sender(db, adapter, settings=settings, clock=clock, telemetry=telemetry, alerter=alerter)


@pytest.fixture
def scheduler(db, settings, clock, telemetry, adapter, alerter) -> Scheduler:
    return Scheduler(
        db,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        adapter=adapter,
        alerter=alerter,
    )
