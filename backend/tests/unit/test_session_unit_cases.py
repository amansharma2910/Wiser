"""Phase 3 unit test cases: pure decisions, no I/O.

Numbering follows the QA sections of the session-engine v2, quiz-engine,
memory-layer and slot-picker plans. Each class names the criterion it holds.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from wiser.calendar.base import BusyBlock
from wiser.calendar.tokens import TokenCipher, TokenCipherError
from wiser.clock import ManualClock, OffsetClock
from wiser.config import Settings
from wiser.models import GradeBand, ReviewState
from wiser.session import entries
from wiser.session.slots import free_fit, next_study_day
from wiser.session.state import (
    Command,
    TopicSpan,
    due_reviews,
    grade_choice,
    is_confirmation,
    is_non_answer,
    is_preference,
    is_question,
    is_ready,
    missed,
    next_box,
    parse_command,
    projected_end,
    redact_secrets,
    review_due,
    session_topic,
    topic_last_session,
)

UTC_TZ = ZoneInfo("UTC")
LONDON = ZoneInfo("Europe/London")


# ------------------------------------------------- session-engine 1 and 2


class TestTheCommandTable:
    """SE-AC-11. Every command maps deterministically; /stop never ends."""

    @pytest.mark.parametrize(
        ("text", "command"),
        [
            ("/status", Command.STATUS),
            ("/pause", Command.PAUSE),
            ("/resume", Command.RESUME),
            ("/later", Command.LATER),
            ("/skip", Command.SKIP),
            ("/endcourse", Command.END_COURSE),
            ("/memory", Command.MEMORY),
            ("/forget 3", Command.FORGET),
            ("/dispute", Command.DISPUTE),
            ("/stop", Command.HELP),
            ("/cancel", Command.HELP),
            ("/abandon", Command.HELP),
            ("/setup Rust", Command.SETUP),
            ("/frobnicate", Command.UNKNOWN),
            ("/STATUS", Command.STATUS),
        ],
    )
    def test_commands(self, text, command):
        parsed = parse_command(text)
        assert parsed is not None and parsed[0] is command

    def test_free_text_is_not_a_command(self):
        assert parse_command("what is a lock?") is None

    def test_the_forget_argument(self):
        assert parse_command("/forget 12") == (Command.FORGET, "12")


class TestRoutingPredicates:
    @pytest.mark.parametrize("text", ["ready", "Ready!", "yes", "ok", "let's go", "y"])
    def test_ready(self, text):
        assert is_ready(text)

    @pytest.mark.parametrize("text", ["hmm", "no, actually", "maybe later", "start over please"])
    def test_not_ready(self, text):
        """SE-AC-2. Ambiguity leaves the session at its first step."""
        assert not is_ready(text)

    @pytest.mark.parametrize("text", ["yes", "Yes.", "y", "confirm"])
    def test_confirmation(self, text):
        assert is_confirmation(text)

    @pytest.mark.parametrize("text", ["yes but", "no", "yeah maybe", "ready"])
    def test_not_confirmation(self, text):
        assert not is_confirmation(text)

    @pytest.mark.parametrize("text", ["why is it so?", "What does lock mode mean", "how do I"])
    def test_questions(self, text):
        assert is_question(text)

    @pytest.mark.parametrize("text", ["please use more worked examples", "I prefer short lessons"])
    def test_preferences(self, text):
        assert is_preference(text)

    @pytest.mark.parametrize("text", ["I don't know", "idk", "", "  ", "?", "no idea."])
    def test_non_answers(self, text):
        """Quiz-engine S4."""
        assert is_non_answer(text)

    def test_a_real_answer_is_not_a_non_answer(self):
        assert not is_non_answer("It coordinates workers")


# ------------------------------------------------------- session-engine 3


class TestTopicMapping:
    """ADR 0006 parameter 27, for 3, 7 and 12 topics across 7, 14 and 21 days."""

    @pytest.mark.parametrize(("topics", "days"), [(3, 7), (7, 14), (12, 21), (3, 3)])
    def test_every_session_maps_to_a_topic_in_order(self, topics, days):
        from wiser.planner.state import schedule_days

        spans = [
            TopicSpan(position + 1, day) for position, day in enumerate(schedule_days(topics, days))
        ]
        mapped = [session_topic(index, spans) for index in range(1, days + 1)]
        assert mapped[0] == 1
        assert mapped == sorted(mapped)
        assert set(mapped) == set(range(1, topics + 1)) or topics > days

    def test_a_topics_last_session(self):
        spans = [TopicSpan(1, 1), TopicSpan(2, 3), TopicSpan(3, 6)]
        assert topic_last_session(1, spans, 7) == 2
        assert topic_last_session(2, spans, 7) == 5
        assert topic_last_session(3, spans, 7) == 7


# --------------------------------------------------- session-engine 4 and 5


class TestProjectedEnd:
    """SE-AC-6. Slips move the projection; the approved date never moves."""

    def test_never_earlier_than_approved(self):
        assert projected_end(
            approved_end=date(2026, 12, 14),
            today=date(2026, 12, 1),
            remaining_sessions=3,
            active_days=7,
        ) == date(2026, 12, 14)

    def test_a_late_course_projects_late(self):
        assert projected_end(
            approved_end=date(2026, 12, 3),
            today=date(2026, 12, 3),
            remaining_sessions=2,
            active_days=7,
        ) == date(2026, 12, 5)


class TestTheMissedRule:
    """SE-AC-27 and ADR 0006 parameter 36."""

    def test_same_local_day_is_not_missed(self):
        delivered = datetime(2026, 12, 1, 19, 0, tzinfo=UTC)
        assert not missed(delivered, delivered + timedelta(hours=4), UTC_TZ)

    def test_next_local_day_is_missed(self):
        delivered = datetime(2026, 12, 1, 19, 0, tzinfo=UTC)
        assert missed(delivered, delivered + timedelta(hours=6), UTC_TZ)

    def test_the_local_timezone_decides_not_utc(self):
        kolkata = ZoneInfo("Asia/Kolkata")
        delivered = datetime(2026, 12, 1, 13, 30, tzinfo=UTC)  # 19:00 local
        started = datetime(2026, 12, 1, 19, 0, tzinfo=UTC)  # 00:30 next local day
        assert missed(delivered, started, kolkata)
        assert not missed(delivered, started, UTC_TZ)


# ----------------------------------------------------------- quiz-engine


class TestLeitner:
    """ADR 0006 parameter 29 and QE-AC-8."""

    @pytest.mark.parametrize(
        ("box", "band", "expected"),
        [(1, GradeBand.CORRECT, 2), (3, GradeBand.WRONG, 1), (2, GradeBand.PARTIAL, 2)],
    )
    def test_box_moves(self, box, band, expected):
        assert next_box(box, band) == expected

    def test_intervals(self):
        today = date(2026, 12, 1)
        intervals = [1, 2, 4, 8]
        assert [review_due(today, box, intervals) for box in (1, 2, 3, 4)] == [
            today + timedelta(days=d) for d in intervals
        ]
        assert review_due(today, 5, intervals) is None

    def test_the_cap_carries_the_oldest_due_first(self):
        """QE-AC-9."""
        today = date(2026, 12, 10)
        states = [
            ReviewState(1, 3, 1, date(2026, 12, 9)),
            ReviewState(1, 1, 1, date(2026, 12, 7)),
            ReviewState(1, 2, 2, date(2026, 12, 8)),
            ReviewState(1, 4, 1, date(2026, 12, 11)),
        ]
        due, overflow = due_reviews(states, today, cap=2)
        assert due == [1, 2]
        assert overflow == 1


class TestMultipleChoiceByRule:
    """QE-AC-4. No model call, letters in either case or the option's text."""

    OPTIONS = ["Row lock", "Advisory lock", "Table lock"]

    @pytest.mark.parametrize("answer", ["b", "B", "b)", "(b)", "Advisory lock", "advisory lock."])
    def test_right(self, answer):
        assert grade_choice(answer, self.OPTIONS, "b") is GradeBand.CORRECT

    def test_wrong(self):
        assert grade_choice("a", self.OPTIONS, "b") is GradeBand.WRONG

    @pytest.mark.parametrize("answer", ["d", "maybe the second", "lock"])
    def test_unreadable_is_none(self, answer):
        assert grade_choice(answer, self.OPTIONS, "b") is None


# ------------------------------------------------------------ slot-picker


TZ = ZoneInfo("UTC")
DAY = date(2026, 12, 1)


def at(hour: int, minute: int = 0, day: date = DAY, tz=TZ) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=tz)


def fit(busy, minutes=30, **kwargs):
    return free_fit(
        kwargs.pop("day", DAY),
        busy,
        window_start=time(18),
        window_end=time(21),
        minutes=minutes,
        tz=kwargs.pop("tz", TZ),
        **kwargs,
    )


class TestTheSlotFunction:
    """SP-AC-1 to SP-AC-3."""

    def test_an_empty_window_gives_its_start(self):
        assert fit([]) == at(18)

    def test_the_first_gap_after_a_busy_hour(self):
        assert fit([BusyBlock(at(18), at(19))]) == at(19)

    def test_a_short_gap_is_skipped_and_an_exact_one_taken(self):
        busy = [BusyBlock(at(18, 20), at(19)), BusyBlock(at(19, 30), at(20))]
        assert fit(busy) == at(19)  # 19:00 to 19:30 is exactly 30 minutes
        assert fit([BusyBlock(at(18, 20), at(21))]) is None  # 20 minutes only

    def test_a_full_window_has_no_fit(self):
        assert fit([BusyBlock(at(17), at(22))]) is None

    def test_overlapping_and_touching_blocks(self):
        busy = [
            BusyBlock(at(18), at(19)),
            BusyBlock(at(18, 30), at(19, 30)),
            BusyBlock(at(19, 30), at(20)),
        ]
        assert fit(busy) == at(20)

    def test_minutes_beyond_the_window(self):
        assert fit([], minutes=240) is None

    def test_not_before_for_a_snooze(self):
        assert fit([], not_before=at(19, 15)) == at(19, 15)

    @pytest.mark.parametrize("day", [date(2026, 3, 29), date(2026, 10, 25)])
    def test_daylight_saving_days_stay_in_the_window(self, day):
        """SP-AC-6, in a timezone with daylight saving."""
        chosen = fit([], day=day, tz=LONDON)
        local = chosen.astimezone(LONDON)
        assert time(18) <= local.time() < time(21)


class TestTheWeeklyQuota:
    """SP-AC-7. Every trailing seven-day window holds at most the count."""

    @pytest.mark.parametrize("active", [1, 3, 5, 7])
    def test_twenty_eight_days(self, active):
        delivered: list[date] = []
        day = date(2026, 12, 1) - timedelta(days=1)
        while True:
            day = next_study_day(day, delivered, active)
            if day > date(2026, 12, 28):
                break
            delivered.append(day)
        for start in range(28 - 6):
            window_start = date(2026, 12, 1) + timedelta(days=start)
            count = sum(
                1 for d in delivered if window_start <= d < window_start + timedelta(days=7)
            )
            assert count <= active
        assert len(delivered) == 4 * active

    def test_seven_days_a_week_is_every_day(self):
        assert next_study_day(date(2026, 12, 1), [date(2026, 12, 1)], 7) == date(2026, 12, 2)


class TestConfiguration:
    """SP-AC-9 and SE-AC-22. Each refusal names the setting."""

    def base(self, **kw):
        return Settings(_env_file=None, timezone="UTC", **kw)

    def test_defaults_are_valid(self):
        settings = self.base()
        assert settings.checkin_fixed_slot == time(19)

    @pytest.mark.parametrize(
        ("overrides", "names"),
        [
            ({"checkin_fixed_slot": "23:00", "checkin_window_end": "23:30"}, "FIXED_SLOT"),
            (
                {
                    "checkin_window_start": "21:00",
                    "checkin_window_end": "23:00",
                    "checkin_fixed_slot": "21:30",
                },
                "WINDOW",
            ),
            ({"checkin_fixed_slot": "17:00"}, "FIXED_SLOT"),
        ],
    )
    def test_conflicts_refuse_startup(self, overrides, names):
        with pytest.raises(ValidationError, match=names):
            self.base(**overrides)

    def test_the_clock_offset_is_refused_in_production(self):
        with pytest.raises(ValidationError, match="CLOCK_OFFSET"):
            self.base(environment="production", clock_offset_hours=24)

    def test_the_clock_offset_shifts_time_in_development(self):
        inner = ManualClock(datetime(2026, 12, 1, 12, tzinfo=UTC))
        assert OffsetClock(inner, hours=24).now() == datetime(2026, 12, 2, 12, tzinfo=UTC)


# ----------------------------------------------------------- memory-layer


class TestCourseFileEntries:
    """ML-AC-1 and ML-AC-2."""

    BASE = "# Course\n\n## Topics\n\nSome text.\n"

    def test_append_then_replace_keeps_one_block(self):
        once = entries.upsert(self.BASE, kind="session", key="1", body="first")
        twice = entries.upsert(once, kind="session", key="1", body="second")
        assert entries.count_blocks(twice, kind="session", key="1") == 1
        assert "second" in twice and "first" not in twice
        assert twice.count(entries.SECTION_HEADING) == 1

    def test_the_same_inputs_give_the_same_bytes(self):
        assert entries.upsert(self.BASE, kind="session", key="2", body="x") == entries.upsert(
            self.BASE, kind="session", key="2", body="x"
        )

    @pytest.mark.parametrize(
        "damaged",
        [
            "<!-- wiser:session:1 -->\nno close",
            "<!-- /wiser:session:1 -->\n<!-- wiser:session:1 -->",
            "<!-- wiser:session:1 -->\n<!-- /wiser:session:1 -->\n<!-- wiser:session:1 -->"
            "\n<!-- /wiser:session:1 -->",
        ],
    )
    def test_a_damaged_marker_is_refused(self, damaged):
        with pytest.raises(entries.EntryError):
            entries.upsert(self.BASE + damaged, kind="session", key="9", body="x")


class TestTheTokenCipher:
    """SP-AC-10. Ciphertext at rest, and a rotated key reads as disconnected."""

    def test_round_trip_and_no_plaintext(self):
        cipher = TokenCipher(TokenCipher.generate_key())
        stored = cipher.encrypt("1//refresh-token-value")
        assert b"refresh-token-value" not in stored
        assert cipher.decrypt(stored) == "1//refresh-token-value"

    def test_a_different_key_does_not_decrypt(self):
        stored = TokenCipher(TokenCipher.generate_key()).encrypt("token")
        with pytest.raises(TokenCipherError):
            TokenCipher(TokenCipher.generate_key()).decrypt(stored)

    def test_no_key_is_an_error(self):
        with pytest.raises(TokenCipherError):
            TokenCipher("")


class TestFactRedaction:
    """Memory-layer M10. Key-shaped strings never reach a fact."""

    @pytest.mark.parametrize(
        "secret",
        [
            "sk-or-v1-abcdefghijklmnopqrstuvwxyz012345",  # secret-scan:allow  a fake, for the redaction test
            "GOCSPX-abcdefghijklmnopqrstu",  # secret-scan:allow  a fake, for the redaction test
            "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefgh",  # secret-scan:allow  a fake, for the redaction test
        ],
    )
    def test_secrets_are_redacted(self, secret):
        assert secret not in redact_secrets(f"my key is {secret} ok")

    def test_ordinary_text_is_kept(self):
        text = "Thinks Postgres takes advisory locks automatically."
        assert redact_secrets(text) == text


class TestReportedSection:
    """Memory-layer M2. Reported entries land in their own section."""

    def test_two_sections_stay_apart(self):
        content = entries.upsert("# C\n", kind="session", key="1", body="s1")
        content = entries.upsert(
            content, kind="reported", key="a", body="- r1", section=entries.REPORTED_HEADING
        )
        content = entries.upsert(content, kind="session", key="2", body="s2")
        content = entries.upsert(
            content, kind="reported", key="b", body="- r2", section=entries.REPORTED_HEADING
        )
        sessions, reported = content.split(entries.REPORTED_HEADING)
        assert "s1" in sessions and "s2" in sessions
        assert "r1" in reported and "r2" in reported and "s2" not in reported


class TestNextLocalDay:
    """Fix course-dates-anchored-at-planning-start."""

    def test_across_a_utc_date_boundary(self):
        from wiser.planner.state import next_local_day

        instant = datetime(2026, 11, 18, 19, 0, tzinfo=UTC)  # 00:30 IST on the 19th
        assert next_local_day(instant, ZoneInfo("Asia/Kolkata")) == date(2026, 11, 20)
        assert next_local_day(instant, UTC_TZ) == date(2026, 11, 19)
