"""Shared test fixtures.

Integration tests need a real Postgres, because the guarantees under test are
Postgres guarantees: SKIP LOCKED, advisory locks, partial unique indexes and
transaction boundaries. Faking the database would test the fake.

Point WISER_TEST_DSN at a throwaway database. Without it the integration
tests skip rather than silently pass, because a skipped delivery guarantee
test that reports success is worse than no test at all.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime, time
from pathlib import Path

import pytest

from wiser.alerts.base import MemoryAlertSender
from wiser.alerts.service import Alerter
from wiser.channels.fake import FakeChannelAdapter
from wiser.channels.telegram import TelegramAdapter
from wiser.clock import ManualClock
from wiser.config import Settings, TransportMode
from wiser.db import Database
from wiser.gateway.fake import FakeModelClient
from wiser.gateway.service import ModelGateway
from wiser.ingest import Ingestor
from wiser.planner.files import CourseFiles
from wiser.planner.service import Planner
from wiser.repository import ALL_TABLES
from wiser.research.fake import FakeSearchAdapter
from wiser.research.service import Researcher
from wiser.telemetry.base import MemoryTelemetry
from wiser.worker.handler import Handler

sys.path.insert(0, str(Path(__file__).parent))

from support.fake_bot_api import TOKEN, FakeBotAPI

ALLOWLISTED_USER = 424242
STRANGER_USER = 999999
# A fixed instant so every assertion about time is reproducible. Midday UTC,
# deliberately outside the default quiet window in any plausible timezone.
T0 = datetime(2026, 11, 18, 12, 0, 0, tzinfo=UTC)


# The one variable the suite reads from the ambient environment. Everything
# else named WISER_* is stripped before collection; see pytest_configure.
TEST_DSN = "WISER_TEST_DSN"


def pytest_configure(config: pytest.Config) -> None:
    """Make the suite hermetic against the developer's own shell.

    ``Settings(_env_file=None)`` disables the dotenv file and nothing else:
    pydantic-settings still reads os.environ, so any exported WISER_ variable
    silently changes what a test asserts. That is not hypothetical. Operating
    Wiser locally means exporting WISER_DATABASE_URL and
    WISER_COURSE_FILES_DIR, and the quiet hours override is exported by
    anyone testing the send path during the night window. With any of those
    set, nine tests fail for reasons that have nothing to do with the code
    under test, and the failure reads as a real defect.

    CI never hit this only because CI exports exactly one variable. A test
    suite whose result depends on which terminal it was started from is not
    telling you about the code, so the ambient values are removed here, once,
    before collection. Tests that mean to exercise environment parsing set
    their own values with monkeypatch, which applies per test and well after
    this hook.
    """
    leaked = sorted(name for name in os.environ if name.startswith("WISER_") and name != TEST_DSN)
    for name in leaked:
        del os.environ[name]
    if leaked:
        print(
            "\nignoring ambient configuration so the suite tests the code "
            "rather than your shell: " + ", ".join(leaked)
        )


def _dsn() -> str | None:
    return os.environ.get(TEST_DSN)


@pytest.fixture(scope="session")
def migrated_database() -> str:
    dsn = _dsn()
    if not dsn:
        pytest.skip("set WISER_TEST_DSN to run integration tests")
    env = dict(os.environ, WISER_DATABASE_URL=dsn)
    result = subprocess.run(
        ["alembic", "upgrade", "head"],
        env=env,
        capture_output=True,
        text=True,
        cwd=Path(__file__).resolve().parents[1],
        check=False,
    )
    if result.returncode != 0:
        pytest.fail(f"alembic upgrade failed:\n{result.stdout}\n{result.stderr}")
    return dsn


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,
        database_url=_dsn() or "postgresql://localhost/unused",
        telegram_bot_token=TOKEN,
        telegram_allowlist=[ALLOWLISTED_USER],
        transport_mode=TransportMode.POLLING,
        timezone="UTC",
        # Disabled by default. The quiet hours tests enable it explicitly, so
        # no other test has to reason about the window.
        quiet_hours_start=time(0, 0),
        quiet_hours_end=time(0, 0),
        debounce_seconds=3,
        claim_lease_seconds=300,
        ambiguous_send_recovery_seconds=60,
        outbox_max_retries=5,
        outbox_backoff_jitter=False,
        watchdog_threshold_seconds=180,
        quiet_hours_release_rate_seconds=20,
        scheduler_tick_seconds=60,
        posthog_api_key="",
        resend_api_key="",
        alert_to_email="",
        # Phase 2. No credentials, so the factories would build fakes anyway;
        # the fixtures below inject them explicitly so a test can script them.
        openrouter_api_key="",
        exa_api_key="",
        model_retry_jitter=False,
        # The schedule is asserted by MG-AC-9, but a test must not actually
        # wait 2, 8 and 20 seconds to prove it, so the waits are collapsed and
        # the schedule itself is asserted directly in the unit tests.
        model_retry_schedule=[0, 0, 0],
    )


@pytest.fixture
def quiet_settings(settings: Settings) -> Settings:
    """The documented default window, 22:00 to 08:00 local."""
    return settings.model_copy(
        update={"quiet_hours_start": time(22, 0), "quiet_hours_end": time(8, 0)}
    )


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(T0)


@pytest.fixture
def telemetry() -> MemoryTelemetry:
    return MemoryTelemetry()


@pytest.fixture
def alert_sender() -> MemoryAlertSender:
    return MemoryAlertSender()


@pytest.fixture
def adapter() -> FakeChannelAdapter:
    return FakeChannelAdapter()


@pytest.fixture
def bot_api() -> FakeBotAPI:
    return FakeBotAPI()


@pytest.fixture
async def telegram_adapter(bot_api: FakeBotAPI):
    client = bot_api.client()
    adapter = TelegramAdapter(bot_api.token, client=client)
    yield adapter
    await client.aclose()


@pytest.fixture
async def db(migrated_database: str):
    database = Database(migrated_database, min_size=2, max_size=12)
    await database.connect()
    # ADR 0007 records that nothing detects an omission here, so the list
    # lives beside the statements in wiser.repository and a static test
    # asserts it covers every table in the schema.
    await database.execute(f"truncate {', '.join(ALL_TABLES)} restart identity cascade")
    try:
        yield database
    finally:
        await database.close()


@pytest.fixture
def alerter(alert_sender, telemetry, db, clock) -> Alerter:
    return Alerter(alert_sender, telemetry=telemetry, db=db, clock=clock)


@pytest.fixture
def ingestor(db, settings, clock, telemetry) -> Ingestor:
    return Ingestor(db, settings=settings, clock=clock, telemetry=telemetry)


@pytest.fixture
def normaliser(bot_api: FakeBotAPI) -> TelegramAdapter:
    """A Telegram adapter used only for normalisation, never for network calls.

    Using the production normaliser in integration tests is deliberate: the
    fake adapter has its own, and testing against that would prove nothing
    about what the real transports store.
    """
    return TelegramAdapter(bot_api.token, client=bot_api.client())


@pytest.fixture
def text_update(bot_api: FakeBotAPI):
    def build(update_id: int, *, text: str = "hello", sender_id: int = ALLOWLISTED_USER):
        return bot_api.text_update(update_id, sender_id=sender_id, text=text)

    return build


@pytest.fixture
def voice_update(bot_api: FakeBotAPI):
    def build(update_id: int, *, sender_id: int = ALLOWLISTED_USER, file_id: str = "voice-abc"):
        return bot_api.voice_update(update_id, sender_id=sender_id, file_id=file_id)

    return build


# ------------------------------------------------------------- Phase 2


@pytest.fixture
def course_dir(tmp_path: Path) -> Path:
    """ADR 0010 requires this before any file write is tested.

    Without it a test would write into the developer's real course directory,
    or into the deployment path, which is worse.
    """
    directory = tmp_path / "courses"
    directory.mkdir()
    return directory


@pytest.fixture
def course_files(course_dir: Path) -> CourseFiles:
    files = CourseFiles(course_dir)
    files.ensure_writable()
    return files


@pytest.fixture
def model_client() -> FakeModelClient:
    return FakeModelClient()


@pytest.fixture
def search_adapter() -> FakeSearchAdapter:
    return FakeSearchAdapter()


@pytest.fixture
def gateway(model_client, db, settings, clock, telemetry, alerter) -> ModelGateway:
    return ModelGateway(
        model_client,
        db=db,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        alerter=alerter,
    )


@pytest.fixture
def researcher(search_adapter, gateway, settings, clock, telemetry) -> Researcher:
    return Researcher(
        search_adapter, gateway=gateway, settings=settings, clock=clock, telemetry=telemetry
    )


@pytest.fixture
def planner(db, gateway, researcher, course_files, settings, clock, telemetry) -> Planner:
    return Planner(
        db=db,
        gateway=gateway,
        researcher=researcher,
        files=course_files,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
    )


@pytest.fixture
def planning_handler(planner) -> Handler:
    return Handler(planner)


# ------------------------------------------------------------- Phase 3


@pytest.fixture
def calendar_adapter():
    from wiser.calendar.fake import FakeCalendarAdapter

    return FakeCalendarAdapter()


@pytest.fixture
def memory_adapter():
    from wiser.memory.fake import FakeMemoryAdapter

    return FakeMemoryAdapter()


@pytest.fixture
def slot_picker(db, settings, clock, telemetry, calendar_adapter):
    from wiser.session.slots import SlotPicker

    return SlotPicker(
        db=db, settings=settings, clock=clock, telemetry=telemetry, calendar=calendar_adapter
    )


@pytest.fixture
def learner_memory(db, settings, clock, telemetry, memory_adapter):
    from wiser.session.memory import LearnerMemory

    return LearnerMemory(
        db=db, settings=settings, clock=clock, telemetry=telemetry, adapter=memory_adapter
    )


@pytest.fixture
def sessions(
    db, gateway, course_files, settings, clock, telemetry, slot_picker, learner_memory, alerter
):
    from wiser.session.service import SessionEngine

    return SessionEngine(
        db=db,
        gateway=gateway,
        files=course_files,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        slots=slot_picker,
        memory=learner_memory,
        alerter=alerter,
    )


# ------------------------------------------------------------- Phase 4


@pytest.fixture
def nudger(db, gateway, settings, clock, telemetry, sessions, course_files):
    from wiser.nudge.service import Nudger

    return Nudger(
        db=db,
        gateway=gateway,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        slots=sessions.slots,
        files=course_files,
    )


@pytest.fixture
def replanner(db, gateway, settings, clock, telemetry, sessions, course_files):
    from wiser.replan.service import Replanner

    return Replanner(
        db=db,
        gateway=gateway,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        slots=sessions.slots,
        files=course_files,
    )


@pytest.fixture
def verifier(db, gateway, settings, clock, telemetry, researcher, search_adapter, course_files):
    from wiser.verifier.service import Verifier

    return Verifier(
        db=db,
        gateway=gateway,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        researcher=researcher,
        search=search_adapter,
        files=course_files,
    )
