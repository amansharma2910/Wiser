"""Course planner, automated test cases 2 to 7: unit, fast, no I/O.

Numbering follows QA section 12.3 of
docs/plans/implementation_plan_course-planner_1.md. Case 1 is the
characterisation suite in tests/unit/test_handler_characterisation.py, which
pins the Phase 1 handler behaviours across the async conversion.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from wiser.config import Settings
from wiser.gateway.base import strict_schema
from wiser.models import (
    INTAKE_ORDER,
    IntakeField,
    Intent,
    OversizePath,
    PlannerStep,
    SessionStatus,
)
from wiser.planner import copy as say
from wiser.planner import prompts
from wiser.planner.markdown import course_slug, log_entry, render_course_markdown
from wiser.planner.schemas import IntakeMinutes
from wiser.planner.state import (
    CONFIDENCE_FLOOR,
    MAX_MINUTES,
    MIN_MINUTES,
    accept_minutes,
    captured_fields,
    chunk_message,
    confidence_band,
    end_date,
    intake_complete,
    intent_from_command,
    is_open,
    length_check,
    next_question,
    oversize_path_from,
    resolve_intent,
    restates_concept,
    revision_allowed,
    schedule_days,
    waits_for_user,
)

NOW = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)


# --------------------------------------------------------------- case 2


class TestCase2PlannerStateTransitions:
    """Every legal move, and every illegal one rejected."""

    def test_the_open_statuses_are_exactly_the_four_the_index_covers(self):
        """CP-AC-14 is enforced by a partial unique index over these four. If
        the code and the index ever disagree, a second course becomes
        possible, so they are asserted together."""
        open_statuses = {status for status in SessionStatus if is_open(status)}

        assert open_statuses == {
            SessionStatus.INTAKE,
            SessionStatus.PLANNING,
            SessionStatus.AWAITING_APPROVAL,
            SessionStatus.PAUSED,
        }

    def test_the_terminal_statuses_are_not_open(self):
        for status in (
            SessionStatus.APPROVED,
            SessionStatus.ABANDONED,
            SessionStatus.EXPIRED,
            SessionStatus.FAILED,
        ):
            assert not is_open(status)

    @pytest.mark.parametrize("step", [PlannerStep.AWAIT_LENGTH_CHOICE, PlannerStep.AWAIT_APPROVAL])
    def test_the_two_waiting_steps_enqueue_no_continuation(self, step):
        """ADR 0007 decision 2 chains steps by a self enqueued event. These
        two wait for a person instead, and a continuation here would spin."""
        assert waits_for_user(step)

    @pytest.mark.parametrize(
        "step",
        [
            PlannerStep.ESTIMATE,
            PlannerStep.RESEARCH,
            PlannerStep.DRAFT,
            PlannerStep.PRESENT,
            PlannerStep.COMMIT_COURSE,
        ],
    )
    def test_the_working_steps_do_enqueue_one(self, step):
        assert not waits_for_user(step)

    def test_done_is_not_a_waiting_step_either(self):
        assert not waits_for_user(PlannerStep.DONE)


# --------------------------------------------------------------- case 3


class TestCase3IntakeCompleteness:
    """M1. Which question comes next for each partial state."""

    def test_an_empty_state_asks_for_the_concept_first(self):
        assert next_question({}) is IntakeField.CONCEPT

    def test_each_field_in_order(self):
        state: dict = {}
        for field in INTAKE_ORDER:
            assert next_question(state) is field
            state[str(field)] = "something"
        assert next_question(state) is None
        assert intake_complete(state)

    def test_fields_collected_out_of_order_still_ask_for_what_is_missing(self):
        """Which happens whenever a user answers two questions in one
        message, so it is the normal case rather than an exotic one."""
        state = {"concept": "x", "goal": "y", "minutes_per_day": 20}

        assert next_question(state) is IntakeField.LEVEL

    def test_an_empty_string_counts_as_missing(self):
        assert next_question({"concept": "   "}) is IntakeField.CONCEPT

    def test_captured_fields_counts_only_what_is_present(self):
        assert captured_fields({}) == 0
        assert captured_fields({"concept": "x", "level": ""}) == 1
        assert captured_fields({str(f): "x" for f in INTAKE_ORDER}) == 4

    @pytest.mark.parametrize(
        ("minutes", "expected"),
        [(20, 20), (60, 60), (5, 5), (240, 240), (4, None), (241, None), (0, None)],
    )
    def test_the_daily_time_the_model_reads_is_bounded_here(self, minutes, expected):
        """The model turns "1 hour" into 60. Whether 60 is a sensible day is
        decided in code, so a misread never reaches a syllabus prompt."""
        assert accept_minutes(minutes) == expected

    def test_the_minutes_prompt_carries_the_conversion_and_range_rules(self):
        """A range resolves to its midpoint, chosen 2026-11-21. Stated in the
        prompt because the model is the only thing reading the wording."""
        system = prompts.INTAKE_MINUTES_SYSTEM

        assert '"1 hour" is 60' in system
        assert "midpoint" in system
        assert '"30-45 minutes" is 38' in system
        assert "weekly or monthly total" in system

    def test_asking_again_names_the_bounds_and_allows_hours(self):
        assert str(MIN_MINUTES) in say.MINUTES_UNCLEAR
        assert f"{MAX_MINUTES // 60} hours" in say.MINUTES_UNCLEAR
        assert "1 hour" in say.MINUTES_UNCLEAR
        assert "\u2014" not in say.MINUTES_UNCLEAR

    def test_the_minutes_schema_is_strict_and_unbounded(self):
        """Every property is required, and there are no bounds to violate, so
        an out of range reading is asked about again instead of reasked."""
        schema = strict_schema(IntakeMinutes)

        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == {"minutes", "understood"}
        assert "maximum" not in str(schema)
        assert schema["properties"]["minutes"]["type"] == "integer"

    @pytest.mark.parametrize(
        "reply",
        ["actually, make it Rust", "no, I meant Kafka", "scratch that, something else"],
    )
    def test_an_explicit_restatement_is_recognised(self, reply):
        """The edge case where a user changes their mind mid intake."""
        assert restates_concept(reply)

    @pytest.mark.parametrize("reply", ["beginner", "I want to ship a feature", "20 minutes"])
    def test_an_ordinary_answer_is_not_second_guessed(self, reply):
        """Treating every answer as a possible new concept would make the
        conversation impossible to finish."""
        assert not restates_concept(reply)


# --------------------------------------------------------------- case 4


class TestCase4TheWarningThreshold:
    """M5. At and either side of three weeks."""

    @pytest.fixture
    def threshold(self) -> int:
        return Settings(_env_file=None).course_length_warning_days

    def test_the_threshold_is_three_weeks(self, threshold):
        assert threshold == 21

    @pytest.mark.parametrize(
        ("days", "over"),
        [(14, False), (20, False), (21, False), (22, True), (60, True)],
    )
    def test_the_boundary(self, days, over, threshold):
        """Twenty one days is three weeks exactly and does not warn. The
        requirement is "above three weeks", not "at"."""
        assert length_check(days, threshold_days=threshold).over_threshold is over

    @pytest.mark.parametrize(
        ("days", "weeks"), [(1, 1), (7, 1), (8, 2), (14, 2), (15, 3), (21, 3), (22, 4)]
    )
    def test_weeks_round_up(self, days, weeks, threshold):
        """Four days past two weeks is three weeks of calendar to a person
        looking at it."""
        assert length_check(days, threshold_days=threshold).estimated_weeks == weeks

    @pytest.mark.parametrize(
        ("reply", "path"),
        [
            ("/narrow", OversizePath.NARROW),
            ("narrow it please", OversizePath.NARROW),
            ("/split", OversizePath.SPLIT),
            ("let's split it", OversizePath.SPLIT),
            ("/proceed", OversizePath.PROCEED),
            ("go ahead anyway", OversizePath.PROCEED),
            ("hmm", None),
        ],
    )
    def test_the_three_paths_are_recognised_by_command_or_by_word(self, reply, path):
        assert oversize_path_from(reply) is path


class TestScheduling:
    """Computed rather than asked of a model: it is arithmetic, and a wrong
    schedule is the kind of error a reader loses confidence over."""

    def test_topics_are_spread_across_the_course(self):
        assert schedule_days(4, 14) == [1, 4, 8, 11]

    def test_every_topic_starts_on_a_real_day(self):
        for count in range(1, 13):
            for days in range(1, 60):
                schedule = schedule_days(count, days)
                assert len(schedule) == count
                assert all(1 <= day <= max(days, count) for day in schedule)
                assert schedule == sorted(schedule)

    def test_more_topics_than_days_still_gives_each_one_a_day(self):
        assert schedule_days(5, 2) == [1, 2, 3, 4, 5]

    def test_no_topics_is_an_empty_schedule(self):
        assert schedule_days(0, 14) == []

    def test_the_end_date_counts_the_first_day(self):
        assert end_date(date(2026, 11, 21), 14) == date(2026, 12, 4)
        assert end_date(date(2026, 11, 21), 1) == date(2026, 11, 21)


# --------------------------------------------------------------- case 5


class TestCase5RevisionCap:
    """CP-AC-7 at the boundary. ADR 0006 parameter 16 sets the cap at three."""

    @pytest.mark.parametrize(
        ("already_made", "allowed"),
        [(0, True), (1, True), (2, True), (3, False), (4, False)],
    )
    def test_three_succeed_and_the_fourth_is_refused(self, already_made, allowed):
        assert revision_allowed(already_made, cap=3) is allowed

    def test_the_cap_is_configuration(self):
        assert Settings(_env_file=None).syllabus_revision_cap == 3
        assert revision_allowed(3, cap=5) is True


# --------------------------------------------------------------- case 6


class TestCase6ReplyClassification:
    """CP-AC-6. Clear intents act, ambiguity asks."""

    @pytest.mark.parametrize(
        ("text", "intent"),
        [
            ("/approve", Intent.APPROVE),
            ("/APPROVE", Intent.APPROVE),
            ("/revise more on locks", Intent.REVISE),
            ("/revise", Intent.REVISE),
            ("/cancel", Intent.REJECT),
            ("/stop", Intent.REJECT),
        ],
    )
    def test_a_command_is_never_classified(self, text, intent):
        """A documented command always works, whatever a model thinks of the
        wording around it."""
        resolved = intent_from_command(text)

        assert resolved is not None
        assert resolved[0] is intent

    def test_a_revise_command_carries_its_request(self):
        resolved = intent_from_command("/revise add more on advisory locks")

        assert resolved == (Intent.REVISE, "add more on advisory locks")

    @pytest.mark.parametrize("text", ["looks good", "yes but add more on X", "hmm", ""])
    def test_a_non_command_is_left_to_the_classifier(self, text):
        assert intent_from_command(text) is None

    @pytest.mark.parametrize(
        ("intent", "confidence", "expected"),
        [
            ("approve", 0.95, Intent.APPROVE),
            ("approve", 0.80, Intent.APPROVE),
            ("approve", 0.74, Intent.UNCLEAR),
            ("revise", 0.90, Intent.REVISE),
            ("revise", 0.10, Intent.UNCLEAR),
            ("reject", 0.99, Intent.REJECT),
            ("unclear", 1.0, Intent.UNCLEAR),
            ("something-else", 1.0, Intent.UNCLEAR),
        ],
    )
    def test_low_confidence_becomes_unclear_rather_than_a_guess(self, intent, confidence, expected):
        """Approval is the gate the whole phase is built around, and a
        guessed approval is the one failure that cannot be undone by
        asking."""
        assert resolve_intent(intent, confidence) is expected

    def test_the_floor_is_the_documented_one(self):
        assert CONFIDENCE_FLOOR == 0.75

    @pytest.mark.parametrize(
        ("confidence", "band"), [(0.95, "high"), (0.80, "medium"), (0.20, "low")]
    )
    def test_the_recorded_band_is_coarse(self, confidence, band):
        """The tracking plan records a band rather than a float, so the
        number cannot be averaged into something that looks like accuracy."""
        assert confidence_band(confidence) == band


# --------------------------------------------------------------- case 7


class TestCase7MarkdownIsAPureFunction:
    """CP-AC-12 rests on this. ADR 0010 writes the file before the Postgres
    commit, so a crash in between leaves a file with no row. The retry has to
    rewrite the same bytes, which is only true if rendering is pure."""

    def arguments(self, **overrides) -> dict:
        base = dict(
            concept="Postgres advisory locks",
            level="intermediate",
            goal="use them safely",
            minutes_per_day=20,
            start=date(2026, 11, 21),
            end=date(2026, 12, 4),
            estimated_days=14,
            syllabus_version=1,
            overview="What this course covers.",
            sequencing_rationale="Why it runs in this order.",
            topics=[
                {
                    "position": 1,
                    "title": "Locking basics",
                    "summary": "What a lock is.",
                    "scheduled_day": 1,
                    "subtopics": [{"position": 1, "title": "Row locks"}],
                    "rationale": "Foundations first.",
                },
                {
                    "position": 2,
                    "title": "Advisory locks",
                    "summary": "Session scoped locks.",
                    "scheduled_day": 8,
                    "subtopics": [{"position": 1, "title": "pg_try_advisory_lock"}],
                    "rationale": "Builds on the basics.",
                },
            ],
            reading={
                1: [
                    {
                        "url": "https://example.com/locks",
                        "title": "Locks explained",
                        "reason": "covers the basics directly",
                        "extract_truncated": False,
                    }
                ]
            },
            unsourced=[2],
            oversize=None,
            log=[log_entry(NOW, "Syllabus version 1 presented.")],
            closing="Ready when you are.",
            now=NOW,
        )
        base.update(overrides)
        return base

    def test_the_same_inputs_render_byte_identical_output(self):
        first = render_course_markdown(**self.arguments())
        second = render_course_markdown(**self.arguments())

        assert first == second

    def test_a_topic_with_reading_names_its_links_and_the_reason(self):
        content = render_course_markdown(**self.arguments())

        assert "[Locks explained](https://example.com/locks)" in content
        assert "Chosen because: covers the basics directly" in content

    def test_a_topic_without_reading_says_so_rather_than_being_blank(self):
        """M6 and CP-AC-4. A thin read list is never presented as a complete
        one."""
        content = render_course_markdown(**self.arguments())

        assert "none verified for this topic yet" in content
        assert "Topics with no verified reading" in content
        assert "topic 2" in content

    def test_the_update_log_is_rendered_from_state_not_appended(self):
        """An append would make this a read modify write, and a retried step
        would duplicate the line it had already written."""
        content = render_course_markdown(
            **self.arguments(
                log=[
                    log_entry(NOW, "Syllabus version 1 presented."),
                    log_entry(NOW, "Syllabus version 1 approved."),
                ]
            )
        )

        assert content.count("Syllabus version 1 presented.") == 1
        assert content.count("Syllabus version 1 approved.") == 1

    def test_the_length_conversation_is_recorded_when_there_was_one(self):
        """The store split puts this in markdown: it is narrative, and
        nothing branches on it. The acknowledgement itself is a column."""
        content = render_course_markdown(
            **self.arguments(oversize={"path": "proceed", "acknowledged": True})
        )

        assert "The length conversation" in content
        assert "chose to proceed anyway" in content

    def test_nothing_queried_appears_only_in_the_file(self):
        """A weak check of the normative split, but it catches the obvious
        mistake of rendering a status or an identifier into the prose."""
        content = render_course_markdown(**self.arguments())

        assert "session_id" not in content
        assert "budget_scope" not in content

    def test_a_truncated_extract_is_disclosed(self):
        content = render_course_markdown(
            **self.arguments(
                reading={
                    1: [
                        {
                            "url": "https://example.com/long",
                            "title": "A long page",
                            "reason": "relevant",
                            "extract_truncated": True,
                        }
                    ]
                }
            )
        )

        assert "truncated at the configured cap" in content


class TestCourseSlug:
    def test_the_slug_is_readable_and_keyed(self):
        slug = course_slug("Postgres Advisory Locks!", "setup-abc123")

        assert slug == "postgres-advisory-locks-setup-abc123"

    def test_the_slug_is_stable(self):
        assert course_slug("A B", "k") == course_slug("A B", "k")

    def test_an_unusable_concept_still_produces_a_directory_name(self):
        assert course_slug("!!!", "k") == "course-k"


class TestMessageChunking:
    """S1. The channel adapter truncates at 4096 characters, so a syllabus
    that is not chunked here loses its tail silently."""

    def test_a_short_message_is_one_chunk(self):
        assert chunk_message("hello", limit=100) == ["hello"]

    def test_an_empty_message_produces_nothing(self):
        assert chunk_message("   ", limit=100) == []

    def test_a_long_message_is_split_under_the_limit(self):
        body = "\n\n".join(f"paragraph {index} " + "x" * 200 for index in range(20))

        chunks = chunk_message(body, limit=500)

        assert len(chunks) > 1
        assert all(len(chunk) <= 500 for chunk in chunks)

    def test_splitting_prefers_a_paragraph_boundary(self):
        """A break in the latter half of the window is taken. One very early
        in it is not, because splitting there would waste most of a message
        and a syllabus would arrive in far more pieces than it needs."""
        body = "x" * 70 + "\n\n" + "y" * 200

        chunks = chunk_message(body, limit=100)

        assert chunks[0] == "x" * 70
        assert chunks[1].startswith("y")

    def test_nothing_is_lost_in_the_split(self):
        body = "\n\n".join(f"para {index}" for index in range(100))

        rejoined = " ".join(chunk_message(body, limit=120)).split()

        assert rejoined == body.split()

    def test_a_single_unbreakable_run_is_still_bounded(self):
        chunks = chunk_message("x" * 1000, limit=100)

        assert all(len(chunk) <= 100 for chunk in chunks)

    def test_the_configured_limit_is_under_the_channel_maximum(self):
        from wiser.channels.telegram import MAX_MESSAGE_LENGTH

        assert Settings(_env_file=None).message_chunk_chars < MAX_MESSAGE_LENGTH


class TestPlannerMessagesArePlainText:
    """Telegram is sent plain text, so any Markdown in a planner message
    reaches the learner as literal asterisks and dashes."""

    def syllabus(self) -> str:
        return say.syllabus(
            concept="retrieval augmented generation",
            days=10,
            minutes_per_day=30,
            overview="A short refresher.",
            topics=[
                {
                    "position": 1,
                    "title": "Why RAG exists",
                    "scheduled_day": 1,
                    "summary": "Frame the problem.",
                    "subtopics": [{"title": "Limits of parametric memory"}],
                },
                {"position": 2, "title": "The pipeline", "scheduled_day": 2},
            ],
            notes={1: "Open the talk with the problem."},
            reading={1: [{"title": "A paper", "url": "https://example.com/a"}]},
            unsourced=[2],
            closing="Good luck.",
            version=1,
        )

    def test_the_syllabus_carries_no_markdown(self):
        text = self.syllabus()

        assert "**" not in text
        assert "---" not in text.splitlines()
        assert "  - " not in text

    def test_the_syllabus_keeps_its_structure(self):
        lines = self.syllabus().splitlines()

        assert lines[0] == "retrieval augmented generation"
        assert "1. Why RAG exists (day 1)" in lines
        assert "• Limits of parametric memory" in lines

    def test_the_length_warning_carries_no_markdown(self):
        text = say.length_warning(weeks=6, narrower="a tighter course", sequence=["a", "b"])

        assert "**" not in text
        assert "narrow: do a tighter version" in text

    def test_the_draft_prompt_asks_for_plain_text(self):
        assert "plain text" in prompts.DRAFT_SYSTEM.lower()
