"""Configuration.

Every operational parameter fixed by ADR 0006 is read from here, never
hard-coded, because the acceptance criteria assert the configured value rather
than a literal. Secrets live in environment variables only, per the plan's
non-functional requirements.
"""

from __future__ import annotations

import functools
from datetime import time
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from pydantic import Field, PrivateAttr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from wiser.models import TaskSlot
from wiser.quiet_hours import QuietHours
from wiser.schedule_rules import SettingsInvalid, schedule_of, validate_schedule

# This is a monorepo: the backend package lives in backend/src/wiser, and the
# single .env sits at the repository root so Compose and the backend share it.
# Listing the root first and the cwd second means a local .env inside backend
# can still override for one-off work, because later entries win.
_REPO_ROOT = Path(__file__).resolve().parents[3]


class TransportMode(StrEnum):
    """M1. Two transports, one ingest path."""

    POLLING = "polling"
    WEBHOOK = "webhook"


def _parse_time(value: str | time) -> time:
    if isinstance(value, time):
        return value
    parts = value.strip().split(":")
    if len(parts) not in (2, 3):
        raise ValueError(f"expected HH:MM, got {value!r}")
    return time(*(int(p) for p in parts))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="WISER_",
        env_file=(_REPO_ROOT / ".env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ---------------------------------------------------------------- core
    database_url: str = "postgresql://wiser:wiser@127.0.0.1:5432/wiser"
    db_pool_min_size: int = 2
    db_pool_max_size: int = 10
    log_level: str = "INFO"
    environment: str = "development"

    # ------------------------------------------------------------- channel
    telegram_bot_token: str = ""
    telegram_api_base: str = "https://api.telegram.org"
    # M2. Numeric Telegram user IDs. Comma separated, tolerant of whitespace
    # and a stray plus prefix left over from the phone number era.
    # NoDecode: pydantic-settings would otherwise try to JSON decode the
    # environment value before the validator below ever sees it, and
    # "424242,999999" is not JSON.
    telegram_allowlist: Annotated[list[int], NoDecode] = Field(default_factory=list)
    transport_mode: TransportMode = TransportMode.POLLING
    webhook_url: str = ""
    webhook_secret_token: str = ""
    webhook_path: str = "/telegram/webhook"
    polling_timeout_seconds: int = 25

    # -------------------------------------------------------- quiet hours
    timezone: str = "Asia/Kolkata"
    quiet_hours_start: time = time(22, 0)
    quiet_hours_end: time = time(8, 0)
    # ADR 0006 parameter 7.
    quiet_hours_release_rate_seconds: int = 20
    # Testing and debugging override. Setting this false collapses the window
    # to zero length, which QuietHours already treats as off, so a developer
    # can exercise the send path at 02:00 without editing the window times and
    # forgetting to put them back. It must stay true in production, and the
    # process logs a CRITICAL line at startup when it is not.
    quiet_hours_enabled: bool = True

    # --------------------------------------------- ADR 0006 parameters 1-6
    debounce_seconds: int = 3
    claim_lease_seconds: int = 300
    ambiguous_send_recovery_seconds: int = 60
    # Five retries after the first attempt, so six sends at most. The backoff
    # schedule below has five entries and ADR 0006 describes it as spanning
    # roughly twelve minutes: 10 + 30 + 90 + 270 + 300 is 700 seconds, which
    # is only true if every delay is used. That arithmetic is what settles the
    # reading of "retried exactly 5 times" in AC-19.
    # C1. An event claimed this many times without completing stops being retried.
    event_max_attempts: int = 5
    outbox_max_retries: int = 5
    outbox_backoff_schedule: Annotated[list[int], NoDecode] = Field(
        default_factory=lambda: [10, 30, 90, 270, 300]
    )
    outbox_backoff_jitter: bool = True
    # Deliberately inside the 5 minute timer accuracy target, so the alert
    # precedes the breach. If that target moves, this moves with it.
    watchdog_threshold_seconds: int = 180

    # M14. Webhook health. A single transient blip is not a fault, so the
    # condition must hold for this many consecutive ticks before it alerts.
    webhook_pending_alert_threshold: int = 0
    webhook_error_recency_seconds: int = 600
    webhook_unhealthy_ticks: int = 2

    # ---------------------------------------------------------- loop rates
    scheduler_tick_seconds: int = 60
    worker_poll_seconds: float = 1.0
    sender_poll_seconds: float = 1.0
    watchdog_check_seconds: float = 30.0
    # M9. One fixed key, held on a dedicated connection for the run duration.
    advisory_lock_key: int = 0x57495345

    # Deliberate crash points for manual tests 6 and 7. Empty in normal
    # operation, and the process shouts at startup when it is not.
    # Values: crash_after_send, crash_before_commit.
    fault_injection: str = ""

    # ------------------------------------------- ADR 0006 parameters 8-13
    # The model gateway. Values are configuration because the acceptance
    # criteria assert the configured value, and because ADR 0008 forbids a
    # ceiling or a model identifier appearing as a literal.
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    # Confirmed against the live OpenRouter model list on 2026-11-20, as ADR
    # 0008 requires. The ADR names the models; these are the identifiers.
    model_default: str = "anthropic/claude-sonnet-5.5"
    # Per task overrides, "slot=model" separated by commas. The default ships
    # one real override, because a per-task override that ships unused is an
    # untested code path.
    model_overrides: Annotated[dict[str, str], NoDecode] = Field(
        default_factory=lambda: {"reply_classification": "anthropic/claude-haiku-5.5"}
    )
    # Parameter 9. Half the step budget, so a hung provider cannot consume a
    # whole step and a single retry still fits.
    model_timeout_seconds: float = 60.0
    # Parameter 10. Three attempts on transient classes only, full jitter.
    model_max_attempts: int = 3
    model_retry_schedule: Annotated[list[int], NoDecode] = Field(default_factory=lambda: [2, 8, 20])
    model_retry_jitter: bool = True
    # Parameter 11. One re-ask carrying the validation error, then the call fails.
    model_schema_reask_budget: int = 1
    model_max_output_tokens: int = 4000
    # Parameters 12 and 13. Runaway protection rather than budgeting: planning
    # one two-week course should cost well under a dollar, so a breach means
    # something is looping.
    course_spend_ceiling_usd: Decimal = Decimal("2.00")
    daily_spend_alert_usd: Decimal = Decimal("5.00")

    # ------------------------------------------ ADR 0006 parameters 18-22
    # The material researcher.
    exa_api_key: str = ""
    exa_base_url: str = "https://api.exa.ai"
    exa_timeout_seconds: float = 30.0
    search_results_per_query: int = 8
    # Parameter 18. Four caps, because they fail differently.
    research_searches_per_topic: int = 2
    research_searches_per_course: int = 20
    research_retrievals_per_course: int = 40
    # Raised from 10 to 30 on 2026-11-25 (ADR 0024 decision 6), shared by
    # both providers, so every unscored Octen hit can be judged in an outage.
    research_judgements_per_course: int = 30
    # Parameter 19. Relative to the best score in the same result set, with an
    # absolute floor underneath, because Exa's score is query dependent. These
    # four are the least measured values in the system and are calibrated
    # against the first real pass, per ADR 0009.
    relevance_accept_margin: float = 0.10
    relevance_reject_margin: float = 0.30
    relevance_floor: float = 0.30
    # Parameter 20. Slower than the model schedule: a search outage is worth
    # waiting out before presenting a thinner syllabus.
    research_retry_schedule: Annotated[list[int], NoDecode] = Field(
        default_factory=lambda: [60, 300, 900]
    )
    # Parameters 21 and 22.
    domain_cap_per_course: int = 2
    extract_max_chars: int = 20000

    # ------------------------------------------ ADR 0006 parameters 8, 15-17
    # The course planner.
    planner_step_budget_seconds: int = 120
    planner_step_max_attempts: int = 3
    syllabus_revision_cap: int = 3
    draft_expiry_hours: int = 72
    draft_reminder_hours: int = 24
    # PRD positioning: short topics, two weeks by default, warn above three.
    course_default_days: int = 14
    course_length_warning_days: int = 21
    # ADR 0010. A named Docker volume in deployment, a temporary directory in
    # tests. The process checks this is writable at startup, because a
    # misconfigured volume must be found before a user is affected.
    course_files_dir: Path = Path("/var/lib/wiser/courses")
    # S1. Telegram rejects a body over 4096 characters and the adapter
    # truncates at that length, so the planner chunks below it rather than
    # letting a syllabus lose its tail silently.
    message_chunk_chars: int = 3500

    # -------------------------------------- ADR 0006 Part 4, parameters 23-37
    # Phase 3. Every value is configuration and the acceptance criteria assert
    # the configured value, as Parts 2 and 3 established.
    course_run_ceiling_usd: Decimal = Decimal("3.00")  # 23, ADR 0012
    checkin_fixed_slot: time = time(19, 0)  # 24
    checkin_window_start: time = time(18, 0)  # 25
    checkin_window_end: time = time(21, 0)  # 25
    review_cap_per_session: int = 2  # 28
    review_intervals_days: Annotated[list[int], NoDecode] = Field(
        default_factory=lambda: [1, 2, 4, 8]
    )  # 29
    calendar_timeout_seconds: float = 5.0  # 31
    memory_recall_limit: int = 8  # 33
    memory_recall_timeout_seconds: float = 3.0  # 34
    quiet_hours_reply_exemption_minutes: int = 15  # 35, ADR 0014
    end_course_confirm_minutes: int = 10  # 37
    # Session-engine S2. A learner returning to a session open longer than
    # this gets a one-line recap before the pending step.
    session_recap_gap_hours: int = 4
    session_step_max_attempts: int = 3
    memory_sync_batch: int = 10
    memory_sync_retry_schedule: Annotated[list[int], NoDecode] = Field(
        default_factory=lambda: [30, 120, 600, 1800]
    )

    # -------------------------------------- ADR 0006 Part 5, parameters 38-48
    # Phase 4. Accepted as one set on 2026-11-24.
    nudge_first_delay_hours: float = 2.0  # 38, ADR 0018
    # 39 is a rule rather than a number: nudges 2 and 3 take a slot picker
    # slot on their day, not before the current time.
    nudge_policy_id: str = "escalating-daily-v1"  # 40, checked at startup
    replan_max_total_shift_days: int = 3  # 41, ADR 0019, total from first approval
    replan_reminder_hours: int = 24  # 42
    replan_merge_window_days: int = 2  # 43
    replan_min_runway_days: int = 3  # 44
    verifier_alternatives: int = 2  # 45, ADR 0020
    verifier_confirm_minutes: int = 10  # 46
    replan_review_cap: int = 3  # 47
    verifier_max_searches: int = 1  # 48
    # 48, amended by ADR 0024 decision 7: one more call, spendable only on
    # the fallback provider, so with no Octen key nothing changes.
    verifier_fallback_searches: int = 1  # 48
    verifier_max_fetches: int = 6  # 48
    # PRD section 5.3: the weekly re-plan. A week is 7 active days (ADR 0019).
    replan_interval_days: int = 7

    # Vendors. Hosted mem0 (ADR 0013), hand-rolled on httpx. An empty key
    # logs CRITICAL at startup and recall degrades to topic-keyed Postgres.
    # The calendar moved to Composio with ADR 0023 (Phase 5 settings below).
    mem0_api_key: str = ""
    mem0_base_url: str = "https://api.mem0.ai"

    # -------------------------------------- ADR 0006 Part 6, parameters 49-59
    # Phase 5. Parameters 49 to 51 and 53 accepted with the voice-answers
    # plan, 52 and 54 to 59 accepted as a set, all on 2026-11-25.
    voice_confidence_threshold: float = 0.5  # 49, ADR 0021 decision 3
    voice_max_duration_seconds: int = 180  # 50
    voice_echo_chars: int = 200  # 51
    elevenlabs_timeout_seconds: float = 30.0  # 52
    voice_cost_usd_per_hour: Decimal = Decimal("0.20")  # 53
    link_code_minutes: int = 10  # 54, ADR 0022 decision 8
    link_code_max_attempts: int = 5  # 55
    link_code_lockout_minutes: int = 15  # 56
    jwks_cache_seconds: int = 600  # 57
    octen_timeout_seconds: float = 15.0  # 58, ADR 0024
    voice_run_budget_seconds: float = 60.0  # 59, ADR 0021 decision 12
    voice_max_attempts: int = 2  # 59: one retry per transcription
    # Phase 5 Should and Could items, built 2026-11-25 (ADR 0006 Part 6).
    search_circuit_failures: int = 3  # 60, search-fallback C1; 0 turns it off
    search_circuit_minutes: int = 10  # 61
    # 62, slot-picker C1. Off by default (user, 2026-11-25): each move to a
    # later day costs pace, see ADR 0015's amendment.
    slot_prefer_least_busy: bool = False

    # Phase 5 vendors, every one optional at startup (P5-AC-5).
    # ElevenLabs speech to text (ADR 0021).
    elevenlabs_api_key: str = ""
    elevenlabs_base_url: str = "https://api.elevenlabs.io"
    voice_model: str = "scribe_v3"
    voice_language: str = "en"
    # Supabase Auth for the dashboard (ADR 0022 decision 7). The project URL
    # gives the JWKS address and the expected issuer; the email is the only
    # identity the API accepts.
    supabase_url: str = ""
    dashboard_email: str = ""
    # Composio for the calendar connection (ADR 0023).
    composio_api_key: str = ""
    composio_base_url: str = "https://backend.composio.dev"
    composio_auth_config_id: str = ""
    composio_user_id: str = "wiser-learner"
    # Octen as the search fallback (ADR 0024).
    octen_api_key: str = ""
    octen_base_url: str = "https://api.octen.ai"

    # Dev only. Makes the process behave as if it were this many hours later,
    # so manual testers can jump days (session-engine QA section). Refused in
    # production, like fault injection.
    clock_offset_hours: float = 0.0
    # Dev only. Dashboard M17: the API accepts a fixed development token for
    # the configured email instead of Supabase, and the calendar is the fake
    # adapter, so the dashboard runs locally with no network calls. Refused in
    # production; logs CRITICAL when set.
    dashboard_fakes: bool = False

    # ---------------------------------------------------------- telemetry
    posthog_api_key: str = ""
    posthog_host: str = "https://us.i.posthog.com"
    posthog_distinct_id: str = "wiser-backbone"

    # ------------------------------------------------------------- alerts
    resend_api_key: str = ""
    alert_from_email: str = "Wiser <onboarding@resend.dev>"
    alert_to_email: str = ""

    # --------------------------------------------------------------- http
    api_host: str = "0.0.0.0"  # noqa: S104  published only inside the Compose network
    api_port: int = 8000

    # ADR 0022 decision 2. The live settings holder, attached at startup. It
    # writes the settings record's values into this object in place and
    # answers ``tz`` while a timezone change is pending.
    _live: Any = PrivateAttr(default=None)

    def attach_live(self, live: Any) -> None:
        self._live = live

    @field_validator("telegram_allowlist", mode="before")
    @classmethod
    def _parse_allowlist(cls, value: object) -> list[int]:
        if value is None or value == "":
            return []
        if isinstance(value, list):
            raw = [str(v) for v in value]
        else:
            raw = str(value).replace(";", ",").split(",")
        ids: list[int] = []
        for item in raw:
            cleaned = item.strip().strip("+").replace(" ", "")
            if not cleaned:
                continue
            if not cleaned.isdigit():
                raise ValueError(
                    f"allowlist entries must be numeric Telegram user IDs, got {item!r}"
                )
            ids.append(int(cleaned))
        return ids

    @field_validator(
        "quiet_hours_start",
        "quiet_hours_end",
        "checkin_fixed_slot",
        "checkin_window_start",
        "checkin_window_end",
        mode="before",
    )
    @classmethod
    def _coerce_time(cls, value: object) -> time:
        if isinstance(value, str):
            return _parse_time(value)
        return value  # type: ignore[return-value]

    @field_validator(
        "outbox_backoff_schedule",
        "model_retry_schedule",
        "research_retry_schedule",
        "review_intervals_days",
        "memory_sync_retry_schedule",
        mode="before",
    )
    @classmethod
    def _parse_schedule(cls, value: object) -> list[int]:
        if isinstance(value, str):
            return [int(p.strip()) for p in value.split(",") if p.strip()]
        return value  # type: ignore[return-value]

    @field_validator("model_overrides", mode="before")
    @classmethod
    def _parse_overrides(cls, value: object) -> dict[str, str]:
        """M2. "slot=model,slot=model", tolerant of whitespace.

        An unknown slot name is rejected here rather than silently ignored,
        because a typo that falls back to the default is exactly the kind of
        misconfiguration that is invisible until the bill arrives.
        """
        if value in (None, ""):
            return {}
        if isinstance(value, dict):
            pairs = [(str(k), str(v)) for k, v in value.items()]
        else:
            pairs = []
            for item in str(value).split(","):
                if not item.strip():
                    continue
                if "=" not in item:
                    raise ValueError(f"expected slot=model, got {item!r}")
                slot, model = item.split("=", 1)
                pairs.append((slot.strip(), model.strip()))
        known = {slot.value for slot in TaskSlot}
        overrides: dict[str, str] = {}
        for slot, model in pairs:
            if slot not in known:
                raise ValueError(f"unknown task slot {slot!r}; known slots are {sorted(known)}")
            overrides[slot] = model
        return overrides

    @model_validator(mode="after")
    def _check_phase_three(self) -> Settings:
        """SP-AC-9 and SE-AC-22. The first cross-field checks in configuration
        (ADR 0015 decision 7): each refuses startup with the setting named,
        because a wrong value here would otherwise surface as a check-in sent
        at the wrong hour, or a production process living in the future."""
        if self.clock_offset_hours and self.is_production:
            raise ValueError("WISER_CLOCK_OFFSET_HOURS must not be set in production")
        if self.dashboard_fakes and self.is_production:
            raise ValueError("WISER_DASHBOARD_FAKES must not be set in production")
        # ADR 0022 decision 6: the same rule the dashboard applies. Here it
        # checks the environment, which is only the settings record's seed.
        try:
            validate_schedule(schedule_of(self), quiet_hours_enabled=self.quiet_hours_enabled)
        except SettingsInvalid as exc:
            names = {
                "timezone": "WISER_TIMEZONE",
                "window_order": (
                    "WISER_CHECKIN_WINDOW_START must be before WISER_CHECKIN_WINDOW_END"
                ),
                "slot_outside_window": (
                    "WISER_CHECKIN_FIXED_SLOT must fall inside the check-in window"
                ),
                "slot_in_quiet_hours": "WISER_CHECKIN_FIXED_SLOT falls inside quiet hours",
                "window_overlaps_quiet_hours": (
                    "WISER_CHECKIN_WINDOW_START to _END overlaps quiet hours"
                ),
            }
            raise ValueError(f"{names.get(exc.refusal, exc.refusal)}: {exc}") from None
        return self

    @property
    def tz(self) -> ZoneInfo:
        if self._live is not None:
            return self._live.tz()
        return ZoneInfo(self.timezone)

    @property
    def quiet_hours(self) -> QuietHours:
        # A zero length window is how QuietHours spells "disabled", so the
        # override needs no branch at any call site: every consumer reads this
        # property and inherits the answer.
        end = self.quiet_hours_end if self.quiet_hours_enabled else self.quiet_hours_start
        return QuietHours(
            start=self.quiet_hours_start,
            end=end,
            timezone=self.tz,
        )

    @property
    def asyncpg_dsn(self) -> str:
        """asyncpg rejects the SQLAlchemy style driver suffix."""
        return self.database_url.replace("postgresql+asyncpg://", "postgresql://")

    @property
    def alembic_dsn(self) -> str:
        if self.database_url.startswith("postgresql+asyncpg://"):
            return self.database_url
        return self.database_url.replace("postgresql://", "postgresql+asyncpg://", 1)

    @property
    def is_production(self) -> bool:
        """ADR 0008 option D keys the fail-closed branch off this.

        It is the only setting in the system that changes whether a missing
        credential is tolerated, so it is read through one property rather
        than compared as a string at each site.
        """
        return self.environment.strip().lower() in {"production", "prod"}

    def model_for(self, slot: TaskSlot | str) -> str:
        """M2. The configured model for a task slot, or the default."""
        return self.model_overrides.get(str(slot), self.model_default)

    def is_allowlisted(self, telegram_user_id: int | None) -> bool:
        return telegram_user_id is not None and telegram_user_id in self.telegram_allowlist


@functools.lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
