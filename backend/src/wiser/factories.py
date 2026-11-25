"""Construction of the concrete adapters.

This is the only place that decides which implementation of each port is in
play. Keeping it separate from the four modules is what lets the M13 contract
in pyproject.toml forbid the processing core from importing the vendor at all:
a module entrypoint calls in here, gets a port back, and injects it.

Every Phase 1 adapter degrades to a safe no-op when its credential is absent,
so the system runs end to end on a laptop with nothing but a bot token.

**The two Phase 2 vendors do not follow that rule, and ADR 0008 chose the
difference deliberately.** A missing model or search credential fails closed
in production and falls back to a fake in development, keyed off the existing
``environment`` setting. The others degrade to something honest: a fake
channel sends nothing and a null telemetry sink records nothing. A fake model
produces plausible content that a user would act on, and a fake search
produces links that do not exist, which is a different category of wrong.

Exa has no ADR of its own on this point. It is given the same treatment as the
model gateway for the same reason, and that reading is recorded here rather
than left to be inferred.
"""

from __future__ import annotations

from wiser.alerts.base import AlertSender, NullAlertSender
from wiser.alerts.resend import ResendAlertSender
from wiser.alerts.service import Alerter
from wiser.calendar.base import CalendarAdapter
from wiser.calendar.composio import ComposioCalendarAdapter
from wiser.channels.base import ChannelAdapter
from wiser.channels.fake import FakeChannelAdapter
from wiser.channels.telegram import TelegramAdapter
from wiser.clock import Clock, OffsetClock, SystemClock
from wiser.config import Settings
from wiser.db import Database
from wiser.gateway.base import ModelClient
from wiser.gateway.fake import FakeModelClient
from wiser.gateway.openrouter import OpenRouterClient
from wiser.gateway.service import ModelGateway
from wiser.logging import get_logger
from wiser.memory.base import MemoryAdapter
from wiser.memory.mem0 import Mem0Adapter
from wiser.nudge.service import Nudger
from wiser.planner.files import CourseFiles
from wiser.planner.service import Planner
from wiser.replan.service import Replanner
from wiser.research.base import SearchAdapter
from wiser.research.exa import ExaAdapter
from wiser.research.fake import FakeSearchAdapter
from wiser.research.ledger import SearchLedger
from wiser.research.octen import OctenAdapter
from wiser.research.service import Researcher
from wiser.session.memory import LearnerMemory
from wiser.session.service import SessionEngine
from wiser.session.slots import SlotPicker
from wiser.speech.base import SpeechToText
from wiser.speech.elevenlabs import ElevenLabsSpeechToText
from wiser.telemetry.base import NullTelemetry, Telemetry
from wiser.telemetry.posthog import PostHogTelemetry
from wiser.verifier.service import Verifier

log = get_logger(__name__)


def build_clock(settings: Settings | None = None) -> Clock:
    if settings is not None and settings.clock_offset_hours:
        log.critical(
            "THE CLOCK IS OFFSET. The process behaves as if it were later than it is. "
            "This is a manual testing aid and must never be set in production.",
            extra={"clock_offset_hours": settings.clock_offset_hours},
        )
        return OffsetClock(SystemClock(), hours=settings.clock_offset_hours)
    return SystemClock()


def build_database(settings: Settings) -> Database:
    return Database(
        settings.asyncpg_dsn,
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
    )


def build_telemetry(settings: Settings) -> Telemetry:
    if not settings.posthog_api_key:
        log.info("no PostHog key configured; telemetry emission is disabled")
        return NullTelemetry()
    return PostHogTelemetry(
        settings.posthog_api_key,
        host=settings.posthog_host,
        distinct_id=settings.posthog_distinct_id,
    )


def build_alert_sender(settings: Settings) -> AlertSender:
    if not (settings.resend_api_key and settings.alert_to_email):
        log.warning("no email alert channel configured; alerts will only be logged")
        return NullAlertSender()
    return ResendAlertSender(
        settings.resend_api_key,
        from_email=settings.alert_from_email,
        to_email=settings.alert_to_email,
    )


def build_channel(settings: Settings) -> ChannelAdapter:
    if not settings.telegram_bot_token:
        # Running without a token is useful for local schema work and for the
        # manual drill in docs/user_testing_documentation.md that does not
        # involve Telegram at all. It must never happen in production.
        log.warning("no bot token configured; using the fake channel adapter")
        return FakeChannelAdapter()
    return TelegramAdapter(settings.telegram_bot_token, api_base=settings.telegram_api_base)


# --------------------------------------------------------------- Phase 2


def build_model_client(settings: Settings) -> ModelClient:
    """ADR 0008 option D. Fail closed in production, fake in development."""
    if settings.openrouter_api_key:
        return OpenRouterClient(
            settings.openrouter_api_key,
            base_url=settings.openrouter_base_url,
            timeout=settings.model_timeout_seconds,
        )
    if settings.is_production:
        raise RuntimeError(
            "WISER_OPENROUTER_API_KEY is not set and the environment is production. "
            "Refusing to start: a fake model would produce a plausible syllabus that "
            "a user would act on."
        )
    log.critical(
        "NO OPENROUTER KEY CONFIGURED. Model calls use the fake client and return "
        "synthesised content. This must never happen in production.",
    )
    return FakeModelClient()


def build_search_adapter(settings: Settings) -> SearchAdapter:
    """Same treatment as the gateway, for the same reason: a fabricated link
    is content a user would act on."""
    if settings.exa_api_key:
        return ExaAdapter(
            settings.exa_api_key,
            base_url=settings.exa_base_url,
            timeout=settings.exa_timeout_seconds,
        )
    if settings.is_production:
        raise RuntimeError(
            "WISER_EXA_API_KEY is not set and the environment is production. "
            "Refusing to start: a fake search would put links in a read list that "
            "were never retrieved or checked."
        )
    log.critical(
        "NO EXA KEY CONFIGURED. Research uses the fake adapter and returns "
        "synthesised results. This must never happen in production.",
    )
    return FakeSearchAdapter()


def build_fallback_search(settings: Settings) -> SearchAdapter | None:
    """ADR 0024 decision 10 and P5-AC-5. No Octen key, no fallback: research
    behaves as before. One warning at startup."""
    if settings.octen_api_key:
        return OctenAdapter(
            settings.octen_api_key,
            base_url=settings.octen_base_url,
            timeout=settings.octen_timeout_seconds,
        )
    log.warning("no Octen key configured; search has no fallback provider")
    return None


def build_course_files(settings: Settings) -> CourseFiles:
    """ADR 0010. Checked at startup, not at the first course."""
    files = CourseFiles(settings.course_files_dir)
    files.ensure_writable()
    return files


def build_planner(
    settings: Settings,
    *,
    db: Database,
    clock: Clock,
    telemetry: Telemetry,
    alerter: Alerter | None = None,
    model_client: ModelClient | None = None,
    search_adapter: SearchAdapter | None = None,
    files: CourseFiles | None = None,
    fallback_search: SearchAdapter | None = None,
) -> tuple[Planner, ModelGateway, SearchAdapter]:
    """Assemble the planner and hand back what has to be closed.

    The gateway and the search adapter are returned alongside it because they
    own HTTP clients, and the composition root is the only thing with a
    lifetime long enough to close them.
    """
    client = model_client or build_model_client(settings)
    adapter = search_adapter or build_search_adapter(settings)
    gateway = ModelGateway(
        client, db=db, settings=settings, clock=clock, telemetry=telemetry, alerter=alerter
    )
    researcher = Researcher(
        adapter,
        gateway=gateway,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        fallback=fallback_search,
        alerter=alerter,
        ledger=SearchLedger(db),
    )
    planner = Planner(
        db=db,
        gateway=gateway,
        researcher=researcher,
        files=files or build_course_files(settings),
        settings=settings,
        clock=clock,
        telemetry=telemetry,
    )
    return planner, gateway, adapter


# --------------------------------------------------------------- Phase 3


def build_calendar_adapter(settings: Settings) -> CalendarAdapter | None:
    """ADR 0023 and P5-AC-5. No Composio key means no calendar, and every
    check-in uses the fixed slot (PRD decision 4). That is a supported mode,
    not a fault, so it is logged at info rather than CRITICAL."""
    if settings.composio_api_key:
        return ComposioCalendarAdapter(
            settings.composio_api_key,
            auth_config_id=settings.composio_auth_config_id,
            base_url=settings.composio_base_url,
            timeout=settings.calendar_timeout_seconds,
        )
    if settings.dashboard_fakes:
        # Dashboard M17. A connection made from the dashboard completes at
        # once, and the calendar is always free. Refused in production.
        from wiser.calendar.fake import FakeCalendarAdapter

        log.critical("THE CALENDAR IS FAKE. A local development aid only.")
        return FakeCalendarAdapter(auto_active=True)
    log.info("no Composio key configured; check-ins use the fixed slot")
    return None


# --------------------------------------------------------------- Phase 5


def build_speech(settings: Settings) -> SpeechToText | None:
    """ADR 0021 decision 10 and P5-AC-5. Voice is optional: with no key the
    process starts, logs one warning, and voice messages get a reply asking
    the learner to type. Never a reason to refuse startup."""
    if settings.elevenlabs_api_key:
        return ElevenLabsSpeechToText(
            settings.elevenlabs_api_key,
            base_url=settings.elevenlabs_base_url,
            model=settings.voice_model,
            language=settings.voice_language,
            timeout=settings.elevenlabs_timeout_seconds,
        )
    log.warning("no ElevenLabs key configured; voice answers are off")
    return None


def build_memory_adapter(settings: Settings) -> MemoryAdapter | None:
    """ADR 0013. Without a key, recall is topic-keyed from Postgres, which is
    the designed degradation, but it is logged CRITICAL (ML-AC-9) because a
    deployment without mem0 should be deliberate."""
    if settings.mem0_api_key:
        return Mem0Adapter(settings)
    log.critical(
        "NO MEM0 KEY CONFIGURED. Learner memory falls back to topic-keyed recall from "
        "Postgres. Set WISER_MEM0_API_KEY for semantic recall."
    )
    return None


def build_session_engine(
    settings: Settings,
    *,
    db: Database,
    clock: Clock,
    telemetry: Telemetry,
    gateway: ModelGateway,
    files: CourseFiles,
    alerter: Alerter | None = None,
    calendar: CalendarAdapter | None = None,
    memory: MemoryAdapter | None = None,
) -> SessionEngine:
    """ADR 0011. The session engine shares the planner's gateway and course
    files, and is handed its calendar and memory ports here, the only place
    that names their vendors."""
    slots = SlotPicker(
        db=db, settings=settings, clock=clock, telemetry=telemetry, calendar=calendar
    )
    learner_memory = LearnerMemory(
        db=db, settings=settings, clock=clock, telemetry=telemetry, adapter=memory
    )
    return SessionEngine(
        db=db,
        gateway=gateway,
        files=files,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        slots=slots,
        memory=learner_memory,
        alerter=alerter,
    )


# --------------------------------------------------------------- Phase 4


def build_phase_four(
    settings: Settings,
    *,
    db: Database,
    clock: Clock,
    telemetry: Telemetry,
    planner: Planner,
    sessions: SessionEngine,
    search: SearchAdapter,
) -> tuple[Nudger, Replanner, Verifier]:
    """ADR 0017. The three Phase 4 owners, sharing the planner's gateway,
    researcher and course files and the session engine's slot picker. Building
    the nudge owner resolves the configured policy, so an unknown policy ID
    refuses startup here (NP-AC-10)."""
    shared = {
        "db": db,
        "gateway": planner.gateway,
        "settings": settings,
        "clock": clock,
        "telemetry": telemetry,
    }
    nudger = Nudger(**shared, slots=sessions.slots, files=planner.files)
    replanner = Replanner(**shared, slots=sessions.slots, files=planner.files)
    verifier = Verifier(**shared, researcher=planner.researcher, search=search, files=planner.files)
    return nudger, replanner, verifier
