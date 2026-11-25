"""Automated test cases 1 to 5: unit, fast, no I/O.

Numbering follows QA section 12.3 of
docs/plans/implementation_plan_event-backbone_4.md.
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from wiser.config import Settings
from wiser.debounce import ready_to_claim
from wiser.ids import idempotency_key, new_run_id
from wiser.models import OutboxStatus
from wiser.outbox_state import (
    LEGAL_TRANSITIONS,
    IllegalTransition,
    assert_transition,
    can_transition,
)
from wiser.quiet_hours import QuietHours

IST = ZoneInfo("Asia/Kolkata")


# ---------------------------------------------------------------- case 1


class TestCase1QuietHoursArithmetic:
    """Case 1: boundary arithmetic across midnight, including the date change."""

    @pytest.fixture
    def window(self) -> QuietHours:
        return QuietHours(start=time(22, 0), end=time(8, 0), timezone=IST)

    @pytest.mark.parametrize(
        ("local_hour", "local_minute", "expected"),
        [
            (21, 59, False),  # one minute before the window opens
            (22, 0, True),  # the opening boundary is inclusive
            (23, 30, True),  # before midnight
            (0, 0, True),  # the date change itself
            (3, 0, True),  # after midnight
            (7, 59, True),  # one minute before it closes
            (8, 0, False),  # the closing boundary is exclusive
            (12, 0, False),  # midday
        ],
    )
    def test_window_spanning_midnight(self, window, local_hour, local_minute, expected):
        moment = datetime(2026, 11, 18, local_hour, local_minute, tzinfo=IST)
        assert window.is_quiet(moment) is expected

    def test_window_end_crosses_the_date_change(self, window):
        """An instant before midnight ends on the following day."""
        before_midnight = datetime(2026, 11, 18, 23, 30, tzinfo=IST)
        end = window.window_end(before_midnight)
        assert end.astimezone(IST) == datetime(2026, 11, 19, 8, 0, tzinfo=IST)

    def test_window_end_after_midnight_stays_on_the_same_day(self, window):
        after_midnight = datetime(2026, 11, 19, 3, 0, tzinfo=IST)
        end = window.window_end(after_midnight)
        assert end.astimezone(IST) == datetime(2026, 11, 19, 8, 0, tzinfo=IST)

    def test_window_that_does_not_span_midnight(self):
        window = QuietHours(start=time(1, 0), end=time(6, 0), timezone=IST)
        assert window.is_quiet(datetime(2026, 11, 18, 3, 0, tzinfo=IST)) is True
        assert window.is_quiet(datetime(2026, 11, 18, 23, 0, tzinfo=IST)) is False
        end = window.window_end(datetime(2026, 11, 18, 3, 0, tzinfo=IST))
        assert end.astimezone(IST) == datetime(2026, 11, 18, 6, 0, tzinfo=IST)

    def test_zero_length_window_disables_the_feature(self):
        window = QuietHours(start=time(0, 0), end=time(0, 0), timezone=IST)
        assert window.enabled is False
        assert window.is_quiet(datetime(2026, 11, 18, 2, 0, tzinfo=IST)) is False

    def test_outside_the_window_release_time_is_now(self, window):
        moment = datetime(2026, 11, 18, 12, 0, tzinfo=IST)
        assert window.release_time(moment, 0, 20) == moment.astimezone(UTC)

    def test_release_time_paces_held_messages(self, window):
        """AC-17. The nth held message goes out n intervals after the window."""
        moment = datetime(2026, 11, 18, 23, 0, tzinfo=IST)
        window_end = window.window_end(moment)
        assert window.release_time(moment, 0, 20) == window_end
        assert window.release_time(moment, 4, 20) == window_end + timedelta(seconds=80)

    def test_window_follows_the_wall_clock_across_a_dst_change(self):
        """The DST edge case in QA section 12.4.

        London moves its clocks on 2026-10-25. The window must still open at
        22:00 local on both sides of the change rather than drifting by an
        hour, which is what evaluating in local time buys.
        """
        london = ZoneInfo("Europe/London")
        window = QuietHours(start=time(22, 0), end=time(8, 0), timezone=london)
        before = datetime(2026, 10, 24, 22, 30, tzinfo=london)
        after = datetime(2026, 10, 26, 22, 30, tzinfo=london)
        assert window.is_quiet(before) is True
        assert window.is_quiet(after) is True
        assert window.is_quiet(datetime(2026, 10, 26, 21, 30, tzinfo=london)) is False


# ---------------------------------------------------------------- case 2


class TestCase2DebounceBoundary:
    """Case 2: the debounce window with events arriving at the boundary."""

    NOW = datetime(2026, 11, 18, 12, 0, 0, tzinfo=UTC)

    def test_no_pending_events_means_nothing_to_claim(self):
        assert (
            ready_to_claim(now=self.NOW, newest_pending=None, reclaimable=0, debounce_seconds=3)
            is False
        )

    def test_inside_the_window_waits(self):
        newest = self.NOW - timedelta(seconds=2.999)
        assert (
            ready_to_claim(now=self.NOW, newest_pending=newest, reclaimable=0, debounce_seconds=3)
            is False
        )

    def test_exactly_on_the_boundary_claims(self):
        newest = self.NOW - timedelta(seconds=3)
        assert (
            ready_to_claim(now=self.NOW, newest_pending=newest, reclaimable=0, debounce_seconds=3)
            is True
        )

    def test_past_the_boundary_claims(self):
        newest = self.NOW - timedelta(seconds=3.001)
        assert (
            ready_to_claim(now=self.NOW, newest_pending=newest, reclaimable=0, debounce_seconds=3)
            is True
        )

    def test_reclaimable_work_ignores_the_window(self):
        """A crashed run's batch is recovered without waiting."""
        newest = self.NOW
        assert (
            ready_to_claim(now=self.NOW, newest_pending=newest, reclaimable=1, debounce_seconds=3)
            is True
        )


# ---------------------------------------------------------------- case 3


class TestCase3IdempotencyKeys:
    """Case 3: deterministic for the same logical message, distinct across runs."""

    def test_same_logical_message_gives_the_same_key(self):
        run_id = new_run_id()
        first = idempotency_key(run_id, 0, "424242", "hello")
        second = idempotency_key(run_id, 0, "424242", "hello")
        assert first == second

    def test_distinct_across_runs(self):
        body = "hello"
        a = idempotency_key(new_run_id(), 0, "424242", body)
        b = idempotency_key(new_run_id(), 0, "424242", body)
        assert a != b

    def test_distinct_across_sequence_target_and_body(self):
        run_id = new_run_id()
        base = idempotency_key(run_id, 0, "424242", "hello")
        assert idempotency_key(run_id, 1, "424242", "hello") != base
        assert idempotency_key(run_id, 0, "424243", "hello") != base
        assert idempotency_key(run_id, 0, "424242", "hello ") != base

    def test_separator_cannot_be_forged_by_field_content(self):
        """Two different tuples must not collide by concatenation."""
        run_id = new_run_id()
        assert idempotency_key(run_id, 0, "42", "4242") != idempotency_key(run_id, 0, "424", "242")

    def test_key_is_a_stable_hex_digest(self):
        key = idempotency_key("fixed-run", 3, "424242", "hello")
        assert len(key) == 64
        assert key == idempotency_key("fixed-run", 3, "424242", "hello")


# ---------------------------------------------------------------- case 4


class TestCase4OutboxStateMachine:
    """Case 4: every legal transition allowed, every illegal one rejected."""

    LEGAL = [
        (OutboxStatus.QUEUED, OutboxStatus.SENDING),
        (OutboxStatus.SENDING, OutboxStatus.SENT),
        (OutboxStatus.SENDING, OutboxStatus.QUEUED),
        (OutboxStatus.SENDING, OutboxStatus.DEAD),
    ]

    @pytest.mark.parametrize(("current", "target"), LEGAL)
    def test_legal_transitions_are_allowed(self, current, target):
        assert can_transition(current, target) is True
        assert_transition(current, target)

    def test_every_other_transition_is_rejected(self):
        """Exhaustive. Anything not in the legal set must raise."""
        legal = set(self.LEGAL)
        checked = 0
        for current in OutboxStatus:
            for target in OutboxStatus:
                if (current, target) in legal:
                    continue
                checked += 1
                assert can_transition(current, target) is False
                with pytest.raises(IllegalTransition):
                    assert_transition(current, target)
        # Four states, sixteen ordered pairs, four of them legal.
        assert checked == 12

    def test_terminal_states_have_no_exits(self):
        assert LEGAL_TRANSITIONS[OutboxStatus.SENT] == frozenset()
        assert LEGAL_TRANSITIONS[OutboxStatus.DEAD] == frozenset()

    def test_queued_cannot_jump_straight_to_sent(self):
        """Sending without recording the attempt is the bug this prevents."""
        with pytest.raises(IllegalTransition):
            assert_transition(OutboxStatus.QUEUED, OutboxStatus.SENT)

    def test_sent_cannot_go_back_to_sending(self):
        """That transition is what a duplicate delivery looks like."""
        with pytest.raises(IllegalTransition):
            assert_transition(OutboxStatus.SENT, OutboxStatus.SENDING)


# ---------------------------------------------------------------- case 5


class TestCase5Allowlist:
    """Case 5: allowlist matching, including configuration format variations.

    The test case text in plan v3 named phone number formats. ADR 0005
    replaced the phone number with a numeric Telegram user ID, so the
    variations that still matter are the ones a person can produce when
    typing the value into an environment file: spaces, a stray plus prefix
    left over from the phone number era, and separators.
    """

    @pytest.mark.parametrize(
        "raw",
        [
            "424242",
            " 424242 ",
            "+424242",
            "424242,",
            ",424242",
            "4 2 4 2 4 2",
        ],
    )
    def test_format_variations_parse_to_the_same_id(self, raw):
        settings = Settings(_env_file=None, telegram_allowlist=raw)
        assert settings.telegram_allowlist == [424242]
        assert settings.is_allowlisted(424242) is True

    def test_multiple_entries(self):
        settings = Settings(_env_file=None, telegram_allowlist="424242, 999999")
        assert settings.telegram_allowlist == [424242, 999999]

    def test_semicolon_separator_is_accepted(self):
        settings = Settings(_env_file=None, telegram_allowlist="424242;999999")
        assert settings.telegram_allowlist == [424242, 999999]

    def test_empty_allowlist_rejects_everyone(self):
        settings = Settings(_env_file=None, telegram_allowlist="")
        assert settings.telegram_allowlist == []
        assert settings.is_allowlisted(424242) is False

    def test_a_stranger_is_not_allowlisted(self):
        settings = Settings(_env_file=None, telegram_allowlist="424242")
        assert settings.is_allowlisted(999999) is False
        assert settings.is_allowlisted(None) is False

    def test_a_non_numeric_entry_fails_loudly(self):
        """A typo must not silently produce an empty allowlist."""
        with pytest.raises(ValueError, match="numeric Telegram user IDs"):
            Settings(_env_file=None, telegram_allowlist="@wiserbot")

    def test_a_near_miss_id_does_not_match(self):
        settings = Settings(_env_file=None, telegram_allowlist="424242")
        assert settings.is_allowlisted(4242420) is False
        assert settings.is_allowlisted(42424) is False


class TestConfigurationFromTheEnvironment:
    """Regression guard for the two list valued settings.

    pydantic-settings JSON decodes complex fields from the environment before
    any validator runs, so "10,30,90,270,300" fails unless the field opts out.
    This only shows up when the process actually boots from a real
    environment, which is why it earns a test of its own.
    """

    def test_a_comma_separated_allowlist_parses_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("WISER_TELEGRAM_ALLOWLIST", "424242, 999999")
        assert Settings(_env_file=None).telegram_allowlist == [424242, 999999]

    def test_a_comma_separated_backoff_schedule_parses_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("WISER_OUTBOX_BACKOFF_SCHEDULE", "10,30,90,270,300")
        assert Settings(_env_file=None).outbox_backoff_schedule == [10, 30, 90, 270, 300]

    def test_quiet_hours_parse_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("WISER_QUIET_HOURS_START", "22:00")
        monkeypatch.setenv("WISER_QUIET_HOURS_END", "08:00")
        settings = Settings(_env_file=None)
        assert settings.quiet_hours_start == time(22, 0)
        assert settings.quiet_hours.enabled is True

    def test_every_documented_variable_in_the_example_file_is_a_real_setting(self):
        """A template that names a setting the code ignores is a trap."""
        from pathlib import Path

        example = Path(__file__).resolve().parents[3] / ".env.example"
        known = set(Settings.model_fields)
        # These belong to Compose and Caddy rather than to the application.
        # Phase 5: the Supabase anon key is a build argument for the
        # dashboard's static export, read by Compose (ADR 0022 decision 11).
        deployment_only = {
            "WISER_DOMAIN",
            "WISER_SUPABASE_ANON_KEY",
            "POSTGRES_USER",
            "POSTGRES_PASSWORD",
            "POSTGRES_DB",
        }

        for line in example.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name = line.split("=", 1)[0]
            if name in deployment_only:
                continue
            assert name.startswith("WISER_"), name
            assert name.removeprefix("WISER_").lower() in known, f"{name} is not a setting"


class TestSecretsNeverReachTheLog:
    """AC-21 covers log output as well as tracked files.

    Redaction is a backstop, not the primary defence. The primary defence is
    that no call site logs a credential in the first place. The samples below
    are invented and assembled from fragments so this file carries no string
    that looks like a credential.
    """

    BOT_TOKEN = "8104729301" + ":" + "AAHqWvZzK3mYpLrTsXnB7dQeFgHjKlMnOpQ"  # secret-scan:allow
    RESEND_KEY = "re_" + "8fK2mNpQ_rStUvWxYz0123456789"  # secret-scan:allow
    POSTHOG_KEY = "phc_" + "abcdefghijklmnopqrstuvwxyz012345"  # secret-scan:allow

    def test_a_bot_token_inside_a_url_is_redacted(self):
        """The realistic leak: an API URL in an error message."""
        from wiser.logging import redact

        line = f"calling https://api.telegram.org/bot{self.BOT_TOKEN}/sendMessage"
        redacted = redact(line)
        assert "AAHqWvZz" not in redacted
        assert "[redacted]" in redacted
        assert "api.telegram.org" in redacted

    def test_a_resend_key_is_redacted(self):
        from wiser.logging import redact

        assert "[redacted]" in redact(f"Authorization: Bearer {self.RESEND_KEY}")

    def test_a_posthog_key_is_redacted(self):
        from wiser.logging import redact

        assert "[redacted]" in redact(f"emitting with {self.POSTHOG_KEY}")

    def test_ordinary_text_is_left_alone(self):
        from wiser.logging import redact

        line = "update ingested update_id=870123456 kind=text transport=polling"
        assert redact(line) == line

    def test_the_formatter_redacts_whole_records(self):
        import json
        import logging

        from wiser.logging import JsonFormatter

        record = logging.LogRecord(
            "wiser.test", logging.INFO, __file__, 1, "token is %s", (self.BOT_TOKEN,), None
        )
        rendered = JsonFormatter().format(record)
        assert "AAHqWvZz" not in rendered
        assert json.loads(rendered)["message"].endswith("[redacted]")

    def test_an_extra_field_carrying_a_secret_is_also_redacted(self):
        import logging

        from wiser.logging import JsonFormatter

        record = logging.LogRecord("wiser.test", logging.INFO, __file__, 1, "sending", (), None)
        record.url = f"https://api.telegram.org/bot{self.BOT_TOKEN}/sendMessage"
        rendered = JsonFormatter().format(record)
        assert "AAHqWvZz" not in rendered


class TestFaultInjection:
    """The crash points manual tests 6 and 7 need.

    A deliberate self-kill is a dangerous affordance, so the tests here are
    mostly about it being off, staying off, and being impossible to arm by
    accident.
    """

    def test_it_is_disabled_by_default(self):
        assert Settings(_env_file=None).fault_injection == ""

    def test_nothing_is_armed_when_unset(self):
        from wiser.faults import FaultPoint, armed

        for point in FaultPoint:
            assert armed("", point) is False
            assert armed("   ", point) is False

    def test_only_the_named_point_is_armed(self):
        from wiser.faults import FaultPoint, armed

        configured = FaultPoint.CRASH_AFTER_SEND.value
        assert armed(configured, FaultPoint.CRASH_AFTER_SEND) is True
        assert armed(configured, FaultPoint.CRASH_BEFORE_COMMIT) is False

    def test_an_unrecognised_value_arms_nothing(self):
        """A typo must not silently arm the wrong crash point."""
        from wiser.faults import FaultPoint, armed

        for point in FaultPoint:
            assert armed("crash_somewhere_else", point) is False

    def test_crash_if_armed_is_a_no_op_when_disarmed(self):
        from wiser.faults import FaultPoint, crash_if_armed

        # If this were armed the test process would die, which is the clearest
        # possible assertion that it is not.
        crash_if_armed("", FaultPoint.CRASH_AFTER_SEND)
        crash_if_armed("crash_before_commit", FaultPoint.CRASH_AFTER_SEND)

    def test_the_example_file_leaves_it_commented_out(self):
        from pathlib import Path

        example = Path(__file__).resolve().parents[3] / ".env.example"
        for line in example.read_text().splitlines():
            stripped = line.strip()
            if stripped.startswith("WISER_FAULT_INJECTION"):
                raise AssertionError(f"fault injection is not commented out: {line}")


class TestQuietHoursOverride:
    """The testing and debugging switch that suppresses the window.

    Same shape as TestFaultInjection above: a dangerous affordance, so the
    tests are mostly about it being on by default, staying on, and being
    visible when it is not.
    """

    def test_it_is_enabled_by_default(self):
        assert Settings(_env_file=None).quiet_hours_enabled is True

    def test_the_example_file_ships_it_enabled(self):
        from pathlib import Path

        example = Path(__file__).resolve().parents[3] / ".env.example"
        for line in example.read_text().splitlines():
            stripped = line.strip()
            if stripped.startswith("WISER_QUIET_HOURS_ENABLED"):
                assert stripped.split("=", 1)[1].strip().lower() == "true", stripped
                return
        raise AssertionError("the example file must document the override")

    def test_disabling_it_suppresses_a_configured_window(self, monkeypatch):
        monkeypatch.setenv("WISER_QUIET_HOURS_ENABLED", "false")
        settings = Settings(
            _env_file=None,
            timezone="Asia/Kolkata",
            quiet_hours_start="22:00",
            quiet_hours_end="08:00",
        )
        # 02:00 IST, squarely inside the window the operator configured.
        inside = datetime(2026, 11, 20, 2, 0, tzinfo=IST)
        assert settings.quiet_hours.enabled is False
        assert settings.quiet_hours.is_quiet(inside) is False

    def test_a_suppressed_window_sends_immediately_rather_than_holding(self, monkeypatch):
        monkeypatch.setenv("WISER_QUIET_HOURS_ENABLED", "false")
        settings = Settings(
            _env_file=None,
            timezone="Asia/Kolkata",
            quiet_hours_start="22:00",
            quiet_hours_end="08:00",
        )
        inside = datetime(2026, 11, 20, 2, 0, tzinfo=IST)
        release = settings.quiet_hours.release_time(inside, held_index=0, release_rate_seconds=20)
        assert release == inside.astimezone(UTC)

    def test_the_configured_times_survive_so_the_warning_can_name_them(self, monkeypatch):
        """Suppression must not look like an operator who never set a window."""
        monkeypatch.setenv("WISER_QUIET_HOURS_ENABLED", "false")
        settings = Settings(_env_file=None, quiet_hours_start="22:00", quiet_hours_end="08:00")
        assert settings.quiet_hours_start == time(22, 0)
        assert settings.quiet_hours_end == time(8, 0)

    def test_leaving_it_enabled_holds_as_before(self, monkeypatch):
        monkeypatch.setenv("WISER_QUIET_HOURS_ENABLED", "true")
        settings = Settings(
            _env_file=None,
            timezone="Asia/Kolkata",
            quiet_hours_start="22:00",
            quiet_hours_end="08:00",
        )
        inside = datetime(2026, 11, 20, 2, 0, tzinfo=IST)
        assert settings.quiet_hours.is_quiet(inside) is True
