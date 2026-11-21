"""Course planner, automated test cases 8 to 21.

Fakes for the channel, the gateway and search, a real Postgres, and a
temporary course directory. Numbering follows QA section 12.3 of
docs/plans/implementation_plan_course-planner_1.md.

These run the real worker rather than calling planner steps directly. The
claims under test are claims about the step machine: that a run is bounded,
that the agent stays responsive while it plans, and that a crash anywhere in
the sequence resumes exactly once. None of those are observable from a step
called in isolation.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from wiser.channels.fake import SimulatedProcessDeath
from wiser.gateway.base import ModelAuthError
from wiser.models import SessionStatus, TaskSlot
from wiser.planner.files import CourseFileError
from wiser.planner.service import PLANNER_TIMER_KIND
from wiser.repository import claim_due_timers
from wiser.telemetry.base import Event
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.planning import (
    classification_payload,
    draft_payload,
    drive,
    estimate_payload,
    handoff_gaps,
    inject,
    last_outbox_id,
    outbox_bodies,
    run_durations,
    said,
    script_a_plan,
    script_minutes,
    session_of,
)

pytestmark = pytest.mark.integration

ANSWERS = ("beginner", "ship a feature at work", "20")


@pytest.fixture
def worker(db, settings, clock, telemetry, alerter, planner) -> Worker:
    return Worker(
        db,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        alerter=alerter,
        handler=Handler(planner).handle,
    )


async def complete_intake(
    worker,
    db,
    clock,
    settings,
    model_client,
    *,
    concept="Postgres advisory locks",
    after_intake=None,
):
    """Walk the four intake questions and stop once planning has begun.

    after_intake runs once the minutes answer has been read and before the
    first planning step, so a fault armed there lands on planning and not on
    the intake call that reads the minutes.
    """
    script_minutes(model_client)
    await inject(db, clock, f"/setup {concept}")
    for answer in ANSWERS:
        await drive(worker, db, clock, settings=settings, limit=4)
        await inject(db, clock, answer)
    clock.advance(seconds=settings.debounce_seconds + 1)
    await worker.run_once()
    if after_intake is not None:
        after_intake()
    await drive(worker, db, clock, settings=settings, limit=3)


async def plan_to_approval(worker, db, clock, settings, model_client, search_adapter, **kwargs):
    """Everything up to the syllabus being presented."""
    script_a_plan(model_client, **kwargs)
    search_adapter.set_default_results(
        [
            _hit("https://a.example.com/one", 0.95),
            _hit("https://b.example.com/two", 0.93),
        ]
    )
    await complete_intake(worker, db, clock, settings, model_client)
    await drive(worker, db, clock, settings=settings)


def read_file(path) -> str:
    """Reading a file inside an async test is a blocking call the linter
    objects to, and hiding it behind a helper keeps the objection where it
    belongs: these files are kilobytes, read once, in a test."""
    return Path(path).read_text()


def _hit(url: str, score: float):
    from wiser.models import SearchHit

    return SearchHit(url=url, title=f"Page at {url}", score=score, text="useful page text " * 30)


# --------------------------------------------------------------- case 8


class TestCase8IntakeSurvivesARestart:
    """CP-AC-1. Partial state is persisted between runs, not held in memory."""

    async def test_the_conversation_resumes_at_the_third_question(
        self, db, settings, clock, telemetry, alerter, planner, worker
    ):
        await inject(db, clock, "/setup Postgres advisory locks")
        await drive(worker, db, clock, settings=settings, limit=4)
        await inject(db, clock, "beginner")
        await drive(worker, db, clock, settings=settings, limit=4)

        session = await session_of(db)
        assert session is not None
        assert session.intake["concept"] == "Postgres advisory locks"
        assert session.intake["level"] == "beginner"

        # A new worker with a new handler, which is what a restart is from
        # the planner's point of view: nothing in memory survives it.
        restarted = Worker(
            db,
            settings=settings,
            clock=clock,
            telemetry=telemetry,
            alerter=alerter,
            handler=Handler(planner).handle,
        )
        mark = await last_outbox_id(db)
        await inject(db, clock, "ship a feature at work")
        await drive(restarted, db, clock, settings=settings, limit=4)

        session = await session_of(db)
        assert session is not None
        assert session.intake["goal"] == "ship a feature at work"
        # The fourth question, not the first.
        assert await said(db, "minutes a day", after=mark)
        assert not await said(db, "What do you want to learn", after=mark)

    async def test_a_replayed_setup_command_re_seeds_rather_than_being_captured(
        self, db, settings, clock, worker, monkeypatch
    ):
        """M11, in the window the session row's own transaction creates.

        The session has to commit outside the run, because the partial unique
        index can only enforce one open conversation against a committed row.
        That leaves a window where the session exists and the run's outcome
        does not, so the /setup message is claimable again. If the replay were
        captured as an intake answer, the concept would become the literal
        string "/setup Postgres advisory locks" and the retry would have
        produced a different result from the first attempt.
        """
        await inject(db, clock, "/setup Postgres advisory locks")
        clock.advance(seconds=settings.debounce_seconds + 1)

        async def die(*args, **kwargs):
            raise SimulatedProcessDeath("killed after the session row committed")

        monkeypatch.setattr(worker, "_commit", die)
        with pytest.raises(SimulatedProcessDeath):
            await worker.run_once()

        # The session survived the crash; nothing it was going to write did.
        assert await db.fetchval("select count(*) from planner_sessions") == 1
        assert await db.fetchval("select intake from planner_sessions") == {}
        assert await db.fetchval("select count(*) from outbox") == 0

        monkeypatch.undo()
        clock.advance(seconds=settings.claim_lease_seconds + 1)
        await drive(worker, db, clock, settings=settings, limit=4)

        session = await session_of(db)
        assert session is not None
        assert session.intake["concept"] == "Postgres advisory locks"
        assert await said(db, "Where are you starting from")

    async def test_a_setup_command_repeated_during_intake_is_not_an_answer(
        self, db, settings, clock, worker
    ):
        """The same path a live user walks into by sending /setup twice."""
        await inject(db, clock, "/setup Postgres advisory locks")
        await drive(worker, db, clock, settings=settings, limit=4)
        await inject(db, clock, "/setup Kafka consumer groups")
        await drive(worker, db, clock, settings=settings, limit=4)

        session = await session_of(db)
        assert session is not None
        assert session.intake["concept"] == "Kafka consumer groups"
        assert "level" not in session.intake

    async def test_a_changed_concept_clears_the_answers_given_for_the_old_one(
        self, db, settings, clock, worker
    ):
        """Fix restates-concept-wipes-intake. /setup is the way to change mind."""
        await inject(db, clock, "/setup Postgres advisory locks")
        for answer in ANSWERS[:2]:
            await drive(worker, db, clock, settings=settings, limit=4)
            await inject(db, clock, answer)
        await drive(worker, db, clock, settings=settings, limit=4)
        await inject(db, clock, "/setup Kafka consumer groups")
        await drive(worker, db, clock, settings=settings, limit=4)

        session = await session_of(db)
        assert session is not None
        assert session.intake == {"concept": "Kafka consumer groups"}
        assert await said(db, "Where are you starting from")

    async def test_the_same_concept_re_sent_keeps_the_answers(self, db, settings, clock, worker):
        """A replayed /setup must read identically to one that was not replayed."""
        await inject(db, clock, "/setup Postgres advisory locks")
        await drive(worker, db, clock, settings=settings, limit=4)
        await inject(db, clock, ANSWERS[0])
        await drive(worker, db, clock, settings=settings, limit=4)
        await inject(db, clock, "/setup Postgres advisory locks")
        await drive(worker, db, clock, settings=settings, limit=4)

        session = await session_of(db)
        assert session is not None
        assert session.intake["level"] == ANSWERS[0]

    async def test_an_unrecognised_command_is_not_stored_as_an_answer(
        self, db, settings, clock, worker
    ):
        """A typo that becomes somebody's stated goal is a bad kind of bug."""
        await inject(db, clock, "/setup Postgres advisory locks")
        await drive(worker, db, clock, settings=settings, limit=4)
        mark = await last_outbox_id(db)
        await inject(db, clock, "/halp")
        await drive(worker, db, clock, settings=settings, limit=4)

        session = await session_of(db)
        assert session is not None
        assert "level" not in session.intake
        assert await said(db, "did not quite follow", after=mark)

    async def test_the_first_question_is_skipped_when_setup_named_the_concept(
        self, db, settings, clock, worker
    ):
        await inject(db, clock, "/setup Postgres advisory locks")
        await drive(worker, db, clock, settings=settings, limit=4)

        bodies = await outbox_bodies(db)
        assert any("Where are you starting from" in body for body in bodies)
        assert not any("Name the concept" in body for body in bodies)

    async def test_telemetry_records_fields_by_name_and_never_by_value(
        self, db, settings, clock, telemetry, worker, model_client
    ):
        await complete_intake(worker, db, clock, settings, model_client)

        captured = telemetry.properties_for(Event.INTAKE_FIELD_CAPTURED)
        assert {properties["field"] for properties in captured} == {
            "concept",
            "level",
            "goal",
            "minutes_per_day",
            "active_days",
        }
        # CP-AC-28. Nobody mentioned days, so active days is recorded as
        # defaulted rather than captured.
        days = [p for p in captured if p["field"] == "active_days"]
        assert [p["stated"] for p in days] == [False]
        for properties in captured:
            assert "Postgres" not in str(properties)


class TestMinutesInTheLearnersOwnWords:
    """fix_plan_minutes-natural-language. The daily time is read by the model
    from whatever the learner wrote, and bounded in code."""

    async def _reach_the_minutes_question(self, worker, db, clock, settings) -> int:
        await inject(db, clock, "/setup Postgres advisory locks")
        for answer in ANSWERS[:2]:
            await drive(worker, db, clock, settings=settings, limit=4)
            await inject(db, clock, answer)
        await drive(worker, db, clock, settings=settings, limit=4)
        return await last_outbox_id(db)

    async def _answer(self, worker, db, clock, settings, reply: str) -> None:
        await inject(db, clock, reply)
        await drive(worker, db, clock, settings=settings, limit=4)

    async def test_an_answer_in_hours_is_stored_as_minutes(
        self, db, settings, clock, worker, model_client
    ):
        """The reported case: "1 hour a day. No days off" was refused."""
        await self._reach_the_minutes_question(worker, db, clock, settings)
        script_minutes(model_client, 60)
        await self._answer(worker, db, clock, settings, "1 hour a day. No days off")

        session = await session_of(db)
        assert session is not None
        assert session.intake["minutes_per_day"] == 60
        assert session.status is SessionStatus.PLANNING
        prompt = model_client.calls_for(str(TaskSlot.INTAKE_MINUTES))[-1]["messages"]
        assert "1 hour a day. No days off" in str(prompt)

    async def test_a_reply_starting_no_is_an_answer_not_a_restart(
        self, db, settings, clock, worker, model_client
    ):
        """Fix restates-concept-wipes-intake: the reported reply."""
        await self._reach_the_minutes_question(worker, db, clock, settings)
        script_minutes(model_client, 60)
        await self._answer(worker, db, clock, settings, "No, about an hour")

        session = await session_of(db)
        assert session is not None
        assert session.intake["concept"] == "Postgres advisory locks"
        assert session.intake["level"] == ANSWERS[0]
        assert session.intake["goal"] == ANSWERS[1]
        assert session.intake["minutes_per_day"] == 60
        assert session.status is SessionStatus.PLANNING

    async def test_actually_at_the_level_question_is_the_level(self, db, settings, clock, worker):
        """No prefix second-guesses an answer, at any question."""
        await inject(db, clock, "/setup Postgres advisory locks")
        await drive(worker, db, clock, settings=settings, limit=4)
        await self._answer(worker, db, clock, settings, "Actually I'm a beginner")

        session = await session_of(db)
        assert session is not None
        assert session.intake["concept"] == "Postgres advisory locks"
        assert session.intake["level"] == "Actually I'm a beginner"

    async def test_a_short_answer_still_goes_to_the_model(
        self, db, settings, clock, worker, model_client
    ):
        """No short-reply shortcut: "1 hour" is as short as "20"."""
        await self._reach_the_minutes_question(worker, db, clock, settings)
        script_minutes(model_client, 20)
        await self._answer(worker, db, clock, settings, "20")

        assert len(model_client.calls_for(str(TaskSlot.INTAKE_MINUTES))) == 1
        session = await session_of(db)
        assert session is not None
        assert session.intake["minutes_per_day"] == 20

    @pytest.mark.parametrize(
        ("minutes", "understood"),
        [(0, False), (300, True), (3, True), (0, True)],
    )
    async def test_an_unclear_or_out_of_range_reading_asks_again(
        self, db, settings, clock, worker, model_client, minutes, understood
    ):
        """The bounds hold even when the model reads a number it should not."""
        mark = await self._reach_the_minutes_question(worker, db, clock, settings)
        script_minutes(model_client, minutes, understood=understood)
        await self._answer(worker, db, clock, settings, "about five hours a week")

        session = await session_of(db)
        assert session is not None
        assert "minutes_per_day" not in session.intake
        assert session.status is SessionStatus.INTAKE
        assert await said(db, "minutes or hours", after=mark)

    async def test_a_model_failure_asks_again_and_stores_nothing(
        self, db, settings, clock, worker, model_client
    ):
        """Never raw text into a field five call sites read with int()."""
        mark = await self._reach_the_minutes_question(worker, db, clock, settings)
        model_client.fail_with = ModelAuthError
        model_client.fail_forever = True
        await self._answer(worker, db, clock, settings, "an hour")
        model_client.fail_forever = False

        session = await session_of(db)
        assert session is not None
        assert "minutes_per_day" not in session.intake
        assert await said(db, "minutes or hours", after=mark)


# --------------------------------------------------------------- case 9


class TestCase9TheThreeWeekWarning:
    """CP-AC-2 and CP-AC-3. All three paths do something real."""

    async def test_an_oversized_concept_warns_with_three_concrete_options(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        model_client.script(
            str(TaskSlot.COURSE_ESTIMATE),
            estimate_payload(days=40, narrower="just the locking primitives"),
        )
        await complete_intake(worker, db, clock, settings, model_client)
        await drive(worker, db, clock, settings=settings, limit=4)

        bodies = await outbox_bodies(db)
        warning = " ".join(bodies)
        assert "about 6 weeks" in warning
        assert "just the locking primitives" in warning
        assert "narrow" in warning and "split" in warning and "proceed" in warning
        estimate = telemetry.properties_for(Event.LENGTH_ESTIMATE_PRODUCED)[0]
        assert estimate["over_threshold"] is True
        assert estimate["estimated_weeks"] == 6

    async def test_narrowing_re_estimates_the_narrower_concept(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        model_client.script(
            str(TaskSlot.COURSE_ESTIMATE),
            estimate_payload(days=40, narrower="just the locking primitives"),
        )
        model_client.script(str(TaskSlot.COURSE_ESTIMATE), estimate_payload(days=12))
        model_client.script(str(TaskSlot.SYLLABUS_DRAFT), draft_payload())
        search_adapter.set_default_results([_hit("https://a.example.com/a", 0.95)])
        await complete_intake(worker, db, clock, settings, model_client)
        await drive(worker, db, clock, settings=settings, limit=4)
        await inject(db, clock, "narrow")
        await drive(worker, db, clock, settings=settings)

        session = await session_of(db)
        assert session is not None
        assert session.intake["concept"] == "just the locking primitives"
        assert session.data["oversize"]["path"] == "narrow"
        assert telemetry.properties_for(Event.LENGTH_WARNING_PATH_TAKEN)[0]["path"] == "narrow"
        assert len(model_client.calls_for(str(TaskSlot.COURSE_ESTIMATE))) == 2

    async def test_splitting_plans_only_the_first_course(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        sequence = ["Locking fundamentals", "Advisory locks in anger", "Lock contention"]
        model_client.script(
            str(TaskSlot.COURSE_ESTIMATE), estimate_payload(days=40, sequence=sequence)
        )
        model_client.script(str(TaskSlot.COURSE_ESTIMATE), estimate_payload(days=12))
        model_client.script(str(TaskSlot.SYLLABUS_DRAFT), draft_payload())
        search_adapter.set_default_results([_hit("https://a.example.com/a", 0.95)])
        await complete_intake(worker, db, clock, settings, model_client)
        await drive(worker, db, clock, settings=settings, limit=4)
        mark = await last_outbox_id(db)
        await inject(db, clock, "split")
        await drive(worker, db, clock, settings=settings)

        session = await session_of(db)
        assert session is not None
        assert session.intake["concept"] == "Locking fundamentals"
        assert session.data["oversize"]["split_sequence"] == sequence
        # The rest are recorded as suggestions, not scheduled.
        assert await said(db, "Advisory locks in anger", after=mark)
        assert await db.fetchval("select count(*) from courses") == 0

    async def test_proceeding_records_the_acknowledgement_on_the_course(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        """CP-AC-3. A later review has to be able to tell a deliberate
        override from an estimate that was never made."""
        model_client.script(str(TaskSlot.COURSE_ESTIMATE), estimate_payload(days=40))
        model_client.script(str(TaskSlot.SYLLABUS_DRAFT), draft_payload())
        search_adapter.set_default_results([_hit("https://a.example.com/a", 0.95)])
        await complete_intake(worker, db, clock, settings, model_client)
        await drive(worker, db, clock, settings=settings, limit=4)
        await inject(db, clock, "proceed")
        await drive(worker, db, clock, settings=settings)
        await inject(db, clock, "/approve")
        await drive(worker, db, clock, settings=settings)

        course = await db.fetchrow("select * from courses")
        assert course is not None
        assert course["over_three_weeks_ack"] is True
        assert course["oversize_path"] == "proceed"
        assert telemetry.properties_for(Event.COURSE_CREATED)[0]["over_three_weeks_ack"] is True

    async def test_an_unreadable_choice_asks_again_rather_than_guessing(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        model_client.script(str(TaskSlot.COURSE_ESTIMATE), estimate_payload(days=40))
        await complete_intake(worker, db, clock, settings, model_client)
        await drive(worker, db, clock, settings=settings, limit=4)
        mark = await last_outbox_id(db)
        await inject(db, clock, "hmm not sure")
        await drive(worker, db, clock, settings=settings, limit=4)

        assert await said(db, "narrow, split or proceed", after=mark)
        session = await session_of(db)
        assert session is not None
        assert session.step.value == "await_length_choice"

    async def test_a_course_at_exactly_three_weeks_does_not_warn(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        model_client.script(str(TaskSlot.COURSE_ESTIMATE), estimate_payload(days=21))
        model_client.script(str(TaskSlot.SYLLABUS_DRAFT), draft_payload())
        search_adapter.set_default_results([_hit("https://a.example.com/a", 0.95)])
        await complete_intake(worker, db, clock, settings, model_client)
        await drive(worker, db, clock, settings=settings)

        assert (
            telemetry.properties_for(Event.LENGTH_ESTIMATE_PRODUCED)[0]["over_threshold"] is False
        )
        assert not await said(db, "narrow, split or proceed")


# -------------------------------------------------------------- case 10


class TestCase10TheReadListIsOnlyVerifiedMaterial:
    """CP-AC-4 and M6."""

    async def test_every_link_traces_to_an_accepted_row(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)

        bodies = " ".join(await outbox_bodies(db))
        accepted = {
            row["url"]
            for row in await db.fetch("select url from read_list_items where decision = 'accepted'")
        }
        linked = {part for part in bodies.split() if part.startswith("https://")}
        assert linked
        assert linked <= accepted

    async def test_a_topic_with_no_material_is_named_in_the_message(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """A thin read list is never presented as a complete one."""
        script_a_plan(model_client, topics=3)
        # The first topic finds nothing, twice, so its single reformulation
        # is spent. The other two find distinct pages: reusing one page would
        # have the second topic deduplicate it away and leave two topics
        # empty, which would pass this assertion for the wrong reason.
        search_adapter.script_results([])
        search_adapter.script_results([])
        search_adapter.script_results([_hit("https://two.example.com/a", 0.95)])
        search_adapter.script_results([_hit("https://three.example.com/a", 0.95)])
        model_client.script(str(TaskSlot.QUERY_REFORMULATION), {"query": "try again"})
        await complete_intake(worker, db, clock, settings, model_client)
        await drive(worker, db, clock, settings=settings)

        assert await said(db, "No verified reading yet")
        session = await session_of(db)
        assert session is not None
        assert session.data["unsourced"] == [1]
        assert (
            await db.fetchval("select count(*) from read_list_items where decision = 'accepted'")
            == 2
        )

    async def test_a_rejected_candidate_never_appears_in_the_syllabus(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        script_a_plan(model_client, topics=3)
        search_adapter.set_default_results(
            [_hit("https://good.example.com/a", 0.95), _hit("https://bad.example.com/b", 0.20)]
        )
        await complete_intake(worker, db, clock, settings, model_client)
        await drive(worker, db, clock, settings=settings)

        bodies = " ".join(await outbox_bodies(db))
        assert "https://bad.example.com/b" not in bodies
        assert "https://good.example.com/a" in bodies


# -------------------------------------------------------------- case 11


class TestCase11ApprovalPersistsBothStores:
    """CP-AC-5. Derived from one step result, so disagreement is impossible
    by construction rather than by comparison."""

    async def test_the_spine_and_the_file_agree_on_every_shared_fact(
        self, db, settings, clock, worker, model_client, search_adapter, course_files
    ):
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)
        await inject(db, clock, "/approve")
        await drive(worker, db, clock, settings=settings)

        course = await db.fetchrow("select * from courses")
        assert course is not None
        topics = await db.fetch("select * from topics order by position")
        subtopics = await db.fetch(
            "select s.* from subtopics s join topics t on t.id = s.topic_id "
            "where t.course_id = $1 order by t.position, s.position",
            course["id"],
        )
        assert len(topics) == 3
        assert len(subtopics) == 6

        content = read_file(course["markdown_path"])
        assert course["concept"] in content
        assert course["level"] in content
        assert course["goal"] in content
        assert str(course["minutes_per_day"]) in content
        assert course["start_date"].isoformat() in content
        assert course["estimated_end_date"].isoformat() in content
        for topic in topics:
            assert topic["title"] in content
            assert f"day {topic['scheduled_day']}" in content
        for subtopic in subtopics:
            assert subtopic["title"] in content

    async def test_the_read_list_is_attached_to_its_topic(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)
        await inject(db, clock, "/approve")
        await drive(worker, db, clock, settings=settings)

        rows = await db.fetch(
            "select r.topic_index, t.position from read_list_items r "
            "join topics t on t.id = r.topic_id where r.decision = 'accepted'"
        )
        assert rows
        assert all(row["topic_index"] == row["position"] for row in rows)

    async def test_the_syllabus_version_is_marked_approved(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)
        await inject(db, clock, "/approve")
        await drive(worker, db, clock, settings=settings)

        version = await db.fetchrow("select * from syllabus_versions order by version desc")
        assert version["status"] == "approved"
        assert telemetry.count(Event.SYLLABUS_APPROVED) == 1
        assert telemetry.count(Event.COURSE_CREATED) == 1

    async def test_the_update_log_survives_the_steps_that_wrote_it(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """The entries are written several runs before the file is, so an
        update log kept only in memory would arrive empty."""
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)
        await inject(db, clock, "/approve")
        await drive(worker, db, clock, settings=settings)

        course = await db.fetchrow("select markdown_path from courses")
        content = read_file(course["markdown_path"])
        assert "Syllabus version 1 presented." in content
        assert "Syllabus version 1 approved." in content


# -------------------------------------------------------------- case 12


class TestCase12FreeTextApproval:
    """CP-AC-6. Clear replies act, ambiguity asks."""

    async def test_a_plain_approval_is_classified_and_acted_on(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)
        model_client.script(
            str(TaskSlot.REPLY_CLASSIFICATION),
            classification_payload(intent="approve", confidence=0.95),
        )
        await inject(db, clock, "looks good")
        await drive(worker, db, clock, settings=settings)

        assert await db.fetchval("select count(*) from courses") == 1
        classified = telemetry.properties_for(Event.REPLY_CLASSIFIED)[0]
        assert classified["intent"] == "approve"
        assert classified["via"] == "model"
        assert classified["confidence_band"] == "high"

    async def test_an_ambiguous_reply_produces_a_question_not_an_action(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)
        model_client.script(
            str(TaskSlot.REPLY_CLASSIFICATION),
            classification_payload(intent="approve", confidence=0.4),
        )
        mark = await last_outbox_id(db)
        await inject(db, clock, "yes but can we add more on X")
        await drive(worker, db, clock, settings=settings)

        assert await db.fetchval("select count(*) from courses") == 0
        assert await said(db, "not sure whether that is a yes", after=mark)
        assert telemetry.properties_for(Event.REPLY_CLASSIFIED)[0]["intent"] == "unclear"

    async def test_a_command_is_never_sent_to_the_classifier(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)
        await inject(db, clock, "/approve")
        await drive(worker, db, clock, settings=settings)

        assert model_client.calls_for(str(TaskSlot.REPLY_CLASSIFICATION)) == []
        assert telemetry.properties_for(Event.REPLY_CLASSIFIED)[0]["via"] == "command"

    async def test_a_classification_failure_asks_for_a_command(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)
        model_client.fail_forever = True
        mark = await last_outbox_id(db)
        await inject(db, clock, "looks good")
        await drive(worker, db, clock, settings=settings, limit=5)

        assert await db.fetchval("select count(*) from courses") == 0
        assert await said(db, "could not read that reply", after=mark)

    async def test_approving_twice_is_a_no_op_not_a_second_course(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """The edge case: a tap and a typed yes."""
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)
        await inject(db, clock, "/approve")
        await drive(worker, db, clock, settings=settings)
        await inject(db, clock, "/approve")
        await drive(worker, db, clock, settings=settings)

        assert await db.fetchval("select count(*) from courses") == 1
        assert await db.fetchval("select count(*) from topics") == 3


# -------------------------------------------------------------- case 13


class TestCase13RevisionsSupersedeAndAreCapped:
    """CP-AC-7."""

    async def test_three_revisions_succeed_and_the_fourth_is_refused(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)
        for index in range(1, 4):
            model_client.script(str(TaskSlot.SYLLABUS_DRAFT), draft_payload())
            await inject(db, clock, f"/revise change number {index}")
            await drive(worker, db, clock, settings=settings)

        session = await session_of(db)
        assert session is not None
        assert session.revisions == 3
        assert await db.fetchval("select max(version) from syllabus_versions") == 4

        mark = await last_outbox_id(db)
        await inject(db, clock, "/revise one more thing")
        await drive(worker, db, clock, settings=settings)

        assert await said(db, "as far as I go", after=mark)
        assert await db.fetchval("select max(version) from syllabus_versions") == 4
        requested = telemetry.properties_for(Event.SYLLABUS_REVISION_REQUESTED)
        assert [properties["within_cap"] for properties in requested] == [
            True,
            True,
            True,
            False,
        ]

    async def test_superseded_versions_are_retained(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """M8 and the audit trail in PRD section 7.2: what was offered stays
        on the record."""
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)
        model_client.script(str(TaskSlot.SYLLABUS_DRAFT), draft_payload())
        await inject(db, clock, "/revise more detail please")
        await drive(worker, db, clock, settings=settings)

        rows = await db.fetch("select version, status from syllabus_versions order by version")
        assert [(row["version"], row["status"]) for row in rows] == [
            (1, "superseded"),
            (2, "presented"),
        ]

    async def test_the_revision_request_reaches_the_redraft(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)
        model_client.script(str(TaskSlot.SYLLABUS_DRAFT), draft_payload())
        await inject(db, clock, "/revise add more on lock contention")
        await drive(worker, db, clock, settings=settings)

        redraft = model_client.calls_for(str(TaskSlot.SYLLABUS_DRAFT))[-1]
        contents = " ".join(content for _, content in redraft["messages"])
        assert "add more on lock contention" in contents


# ------------------------------------------------------- cases 14 and 16


class TestCase14StepBudgetAndHandoff:
    """CP-AC-8 and CP-AC-10, both measured from the runs table."""

    async def test_no_run_exceeds_the_step_budget(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """Weak on its own with fakes, because a fake returns instantly. The
        test that actually holds the budget is the one below it, and the real
        measurement is manual test 13."""
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)
        await inject(db, clock, "/approve")
        await drive(worker, db, clock, settings=settings)

        durations = await run_durations(db)
        assert durations
        assert all(duration < settings.planner_step_budget_seconds * 1000 for duration in durations)

    async def test_a_step_that_hangs_is_cut_off_at_the_budget(
        self, db, settings, clock, telemetry, alerter, planner, model_client, search_adapter
    ):
        """This is the guarantee. ADR 0007 decision 6 then absorbs the
        timeout, so the event completes and its attempt budget is intact."""
        import asyncio

        impatient = settings.model_copy(update={"planner_step_budget_seconds": 1})
        planner._settings = impatient
        worker = Worker(
            db,
            settings=impatient,
            clock=clock,
            telemetry=telemetry,
            alerter=alerter,
            handler=Handler(planner).handle,
        )

        original = model_client.complete

        async def slow(**kwargs):
            await asyncio.sleep(5)
            return await original(**kwargs)

        model_client.complete = slow
        script_a_plan(model_client)
        await complete_intake(worker, db, clock, impatient, model_client)
        await drive(worker, db, clock, settings=impatient, limit=3)

        failures = telemetry.properties_for(Event.PLANNER_STEP_FAILED)
        assert failures, "a hung step was not cut off"
        assert failures[0]["error_class"] in ("TimeoutError", "CancelledError")
        # The event completed: a vendor failure never consumes the attempt
        # budget that exists to protect against a broken handler.
        assert await db.fetchval("select count(*) from events where status = 'dead'") == 0

    async def test_the_handoff_between_steps_is_seconds_not_a_scheduler_tick(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """CP-AC-10. The only thing holding ADR 0007's reason for choosing a
        continuation event over a timer to account. A timer would have cost
        0 to 64 seconds per step, about 34 on average."""
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)

        gaps = await handoff_gaps(db)
        assert gaps
        gaps.sort()
        median = gaps[len(gaps) // 2]
        assert median < 10, f"median handoff was {median}s"

    async def test_a_plan_takes_several_runs_rather_than_one_long_one(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """One bounded step per run is the shape, not an implementation
        detail: it is what makes the budget and the responsiveness true."""
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)

        runs = await db.fetchval("select count(*) from runs where status = 'completed'")
        assert runs >= 6


# -------------------------------------------------------------- case 15


class TestCase15ResponsiveWhilePlanning:
    """CP-AC-9. A claim the architecture makes, and not self evident."""

    async def test_a_message_sent_mid_plan_is_answered_before_the_plan_finishes(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        script_a_plan(model_client)
        search_adapter.set_default_results([_hit("https://a.example.com/a", 0.95)])
        # The intake is walked by hand here rather than through the helper,
        # because the helper drives until the inbox is empty and this case
        # needs the plan caught in the middle.
        script_minutes(model_client)
        await inject(db, clock, "/setup Postgres advisory locks")
        for answer in ANSWERS:
            await drive(worker, db, clock, settings=settings, limit=3)
            await inject(db, clock, answer)
        clock.advance(seconds=settings.debounce_seconds + 1)
        await worker.run_once()
        clock.advance(seconds=settings.debounce_seconds + 1)
        await worker.run_once()

        session = await session_of(db)
        assert session is not None
        assert session.status is SessionStatus.PLANNING, "the plan finished before the test began"

        await inject(db, clock, "/status")
        clock.advance(seconds=settings.debounce_seconds + 1)
        await worker.run_once()
        answered_at = await db.fetchval(
            "select created_at from outbox where body like 'Setup status%' order by id desc limit 1"
        )
        assert answered_at is not None

        await drive(worker, db, clock, settings=settings)
        finished = await session_of(db)
        assert finished is not None
        assert finished.status is SessionStatus.AWAITING_APPROVAL
        presented_at = await db.fetchval(
            "select created_at from outbox where body like '%Syllabus version%' "
            "order by id desc limit 1"
        )
        assert answered_at < presented_at, "the status reply waited for the plan"

    async def test_a_mixed_batch_handles_both_members(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """The edge case. claim_batch takes everything claimable, so this is
        normal rather than something to engineer around."""
        script_a_plan(model_client)
        search_adapter.set_default_results([_hit("https://a.example.com/a", 0.95)])
        await complete_intake(worker, db, clock, settings, model_client)
        mark = await last_outbox_id(db)
        # A user message lands while a continuation is already waiting.
        await inject(db, clock, "/status")
        clock.advance(seconds=settings.debounce_seconds + 1)
        await worker.run_once()

        assert await said(db, "Setup status", after=mark)


# -------------------------------------------------------------- case 17


class TestCase17CrashMidStep:
    """CP-AC-11. Exactly once: one course, one syllabus message, no
    duplicate rows and no duplicate sends."""

    async def test_a_crash_between_the_call_and_the_commit_resumes_once(
        self,
        db,
        settings,
        clock,
        telemetry,
        alerter,
        planner,
        model_client,
        search_adapter,
        monkeypatch,
    ):
        import wiser.faults

        script_a_plan(model_client)
        search_adapter.set_default_results([_hit("https://a.example.com/a", 0.95)])
        armed = settings.model_copy(update={"fault_injection": "crash_mid_step"})
        worker = Worker(
            db,
            settings=armed,
            clock=clock,
            telemetry=telemetry,
            alerter=alerter,
            handler=Handler(planner).handle,
        )

        def die(code: int) -> None:
            raise SimulatedProcessDeath("killed between the call and the commit")

        monkeypatch.setattr(wiser.faults.os, "_exit", die)
        script_minutes(model_client)
        await inject(db, clock, "/setup Postgres advisory locks")
        for answer in ANSWERS:
            await drive(worker, db, clock, settings=armed, limit=4)
            await inject(db, clock, answer)
        clock.advance(seconds=armed.debounce_seconds + 1)
        await worker.run_once()
        # Armed once the minutes answer has been read, so the crash lands on
        # the planning step rather than on the intake call.
        planner._settings = armed
        planner._gateway._settings = armed
        clock.advance(seconds=armed.debounce_seconds + 1)
        with pytest.raises(SimulatedProcessDeath):
            await worker.run_once()

        # Disarm, let the lease recover the batch, and finish the plan.
        monkeypatch.undo()
        disarmed = settings
        planner._settings = disarmed
        planner._gateway._settings = disarmed
        recovered = Worker(
            db,
            settings=disarmed,
            clock=clock,
            telemetry=telemetry,
            alerter=alerter,
            handler=Handler(planner).handle,
        )
        model_client.script(str(TaskSlot.COURSE_ESTIMATE), estimate_payload())
        clock.advance(seconds=disarmed.claim_lease_seconds + 1)
        await drive(recovered, db, clock, settings=disarmed)
        await inject(db, clock, "/approve")
        await drive(recovered, db, clock, settings=disarmed)

        assert await db.fetchval("select count(*) from courses") == 1
        assert await db.fetchval("select count(*) from topics") == 3
        syllabus_messages = [body for body in await outbox_bodies(db) if "Syllabus version" in body]
        assert len(syllabus_messages) == 1
        keys = await db.fetch("select idempotency_key from outbox")
        assert len({row["idempotency_key"] for row in keys}) == len(keys)


# -------------------------------------------------------------- case 18


class TestCase18TheFileAndTheCommit:
    """CP-AC-12. The window ADR 0010's write ordering creates."""

    async def test_an_orphaned_file_is_overwritten_and_never_authoritative(
        self,
        db,
        settings,
        clock,
        telemetry,
        alerter,
        planner,
        model_client,
        search_adapter,
        course_dir,
        monkeypatch,
    ):
        import wiser.faults

        await plan_to_approval(
            worker=Worker(
                db,
                settings=settings,
                clock=clock,
                telemetry=telemetry,
                alerter=alerter,
                handler=Handler(planner).handle,
            ),
            db=db,
            clock=clock,
            settings=settings,
            model_client=model_client,
            search_adapter=search_adapter,
        )
        armed = settings.model_copy(update={"fault_injection": "crash_after_markdown"})
        planner._settings = armed
        crashing = Worker(
            db,
            settings=armed,
            clock=clock,
            telemetry=telemetry,
            alerter=alerter,
            handler=Handler(planner).handle,
        )

        def die(code: int) -> None:
            raise SimulatedProcessDeath("killed after the file was written")

        monkeypatch.setattr(wiser.faults.os, "_exit", die)
        await inject(db, clock, "/approve")
        clock.advance(seconds=armed.debounce_seconds + 1)
        await crashing.run_once()
        clock.advance(seconds=armed.debounce_seconds + 1)
        with pytest.raises(SimulatedProcessDeath):
            await crashing.run_once()

        orphan = next(course_dir.rglob("course.md"))
        assert orphan.exists()
        # A file with no committed row is inert.
        assert await db.fetchval("select count(*) from courses") == 0
        before = orphan.read_text()

        monkeypatch.undo()
        planner._settings = settings
        recovered = Worker(
            db,
            settings=settings,
            clock=clock,
            telemetry=telemetry,
            alerter=alerter,
            handler=Handler(planner).handle,
        )
        clock.advance(seconds=settings.claim_lease_seconds + 1)
        await drive(recovered, db, clock, settings=settings)

        assert await db.fetchval("select count(*) from courses") == 1
        assert len(list(course_dir.rglob("course.md"))) == 1
        assert orphan.read_text() == before, "the retry wrote different bytes"

    async def test_a_failed_file_write_fails_the_step_before_it_commits(
        self, db, settings, clock, worker, model_client, search_adapter, planner, monkeypatch
    ):
        """ADR 0010. The file is written first precisely so the two stores
        can never disagree in the direction that matters."""
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)

        def refuse(slug: str, content: str):
            raise CourseFileError("the volume is not mounted")

        monkeypatch.setattr(planner._files, "write", refuse)
        await inject(db, clock, "/approve")
        await drive(worker, db, clock, settings=settings, limit=6)

        assert await db.fetchval("select count(*) from courses") == 0
        session = await session_of(db)
        assert session is not None
        assert session.last_error is not None
        assert "CourseFileError" in session.last_error

    def test_a_missing_directory_fails_at_startup_not_at_the_first_course(self, tmp_path):
        """The edge case. A misconfigured volume must be found before a user
        is affected."""
        from wiser.planner.files import CourseFiles

        unwritable = tmp_path / "nope"
        unwritable.write_text("not a directory")

        with pytest.raises(CourseFileError):
            CourseFiles(unwritable / "courses").ensure_writable()


# -------------------------------------------------------------- case 19


class TestCase19Abandoning:
    """CP-AC-13. Nothing orphaned."""

    async def test_cancelling_leaves_no_rows_no_timers_and_no_continuation(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)
        assert await db.fetchval("select count(*) from timers where status = 'pending'") == 2

        await inject(db, clock, "/cancel")
        await drive(worker, db, clock, settings=settings)

        session = await db.fetchrow("select * from planner_sessions order by id desc limit 1")
        assert session["status"] == SessionStatus.ABANDONED.value
        assert await db.fetchval("select count(*) from courses") == 0
        assert await db.fetchval("select count(*) from timers where status = 'pending'") == 0
        assert await db.fetchval("select count(*) from timers where status = 'cancelled'") == 2
        assert (
            await db.fetchval(
                "select count(*) from events where source = 'internal' and status = 'pending'"
            )
            == 0
        )
        assert telemetry.properties_for(Event.INTAKE_ABANDONED)[0]["reason"] == "user"

    async def test_a_new_setup_can_start_after_abandoning(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """Which is the point of the partial unique index covering only the
        open statuses."""
        await complete_intake(worker, db, clock, settings, model_client)
        await inject(db, clock, "/cancel")
        await drive(worker, db, clock, settings=settings)

        await inject(db, clock, "/setup something else entirely")
        await drive(worker, db, clock, settings=settings, limit=3)

        session = await session_of(db)
        assert session is not None
        assert session.intake["concept"] == "something else entirely"


# -------------------------------------------------------------- case 20


class TestCase20OneCourseAtATime:
    """CP-AC-14. Enforced in the database, not only in code."""

    async def test_a_second_setup_while_one_is_open_is_refused(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)
        mark = await last_outbox_id(db)

        await inject(db, clock, "/setup a completely different subject")
        await drive(worker, db, clock, settings=settings, limit=4)

        assert await db.fetchval("select count(*) from planner_sessions") == 1
        assert await said(db, "already a course being set up", after=mark)

    async def test_a_second_setup_while_a_course_is_live_is_refused(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)
        await inject(db, clock, "/approve")
        await drive(worker, db, clock, settings=settings)
        mark = await last_outbox_id(db)

        await inject(db, clock, "/setup a completely different subject")
        await drive(worker, db, clock, settings=settings, limit=4)

        assert await db.fetchval("select count(*) from courses") == 1
        assert await said(db, "one course at a time", after=mark)

    async def test_the_database_refuses_a_second_open_session(self, db, clock):
        """The index, not the code. Two requests racing produce one session
        and one refusal even though the advisory lock makes that race
        impossible today."""
        from wiser.repository import insert_planner_session

        async with db.transaction() as conn:
            first = await insert_planner_session(
                conn, budget_scope="setup-a", chat_id=1, correlation_id=None, now=clock.now()
            )
        async with db.transaction() as conn:
            second = await insert_planner_session(
                conn, budget_scope="setup-b", chat_id=1, correlation_id=None, now=clock.now()
            )

        assert first is not None
        assert second is None

    async def test_the_database_refuses_a_second_live_course(self, db, clock):
        import asyncpg

        from wiser.models import DomainOp, DomainWrite
        from wiser.repository import apply_domain_write

        sessions = []
        for scope in ("setup-one", "setup-two"):
            sessions.append(
                await db.fetchval(
                    "insert into planner_sessions (budget_scope, chat_id, status, created_at, "
                    "updated_at) values ($1, 1, 'approved', now(), now()) returning id",
                    scope,
                )
            )

        def course(session_id: int, scope: str) -> DomainWrite:
            return DomainWrite(
                op=DomainOp.CREATE_COURSE,
                payload={
                    "budget_scope": scope,
                    "session_id": session_id,
                    "concept": "c",
                    "level": "l",
                    "goal": "g",
                    "minutes_per_day": 20,
                    "start_date": datetime(2026, 11, 21, tzinfo=UTC).date(),
                    "estimated_end_date": datetime(2026, 12, 4, tzinfo=UTC).date(),
                    "estimated_days": 14,
                    "syllabus_version": 1,
                    "topics": [],
                },
            )

        async with db.transaction() as conn:
            await apply_domain_write(conn, course(sessions[0], "setup-one"), now=clock.now())

        with pytest.raises(asyncpg.UniqueViolationError):
            async with db.transaction() as conn:
                await apply_domain_write(conn, course(sessions[1], "setup-two"), now=clock.now())


# -------------------------------------------------------------- case 21


class TestCase21QuietHoursGateTheSyllabus:
    """CP-AC-15. Planning continues; only delivery waits."""

    async def test_a_syllabus_produced_at_night_is_held_and_released(
        self, db, quiet_settings, clock, telemetry, alerter, planner, model_client, search_adapter
    ):
        clock.set(datetime(2026, 11, 18, 23, 0, tzinfo=UTC))
        worker = Worker(
            db,
            settings=quiet_settings,
            clock=clock,
            telemetry=telemetry,
            alerter=alerter,
            handler=Handler(planner).handle,
        )
        script_a_plan(model_client)
        search_adapter.set_default_results([_hit("https://a.example.com/a", 0.95)])
        script_minutes(model_client)
        await inject(db, clock, "/setup Postgres advisory locks")
        for answer in ANSWERS:
            await drive(worker, db, clock, settings=quiet_settings, limit=4)
            await inject(db, clock, answer)
        await drive(worker, db, clock, settings=quiet_settings)

        held = await db.fetch(
            "select body, send_after, held_for_quiet_hours from outbox order by id"
        )
        assert held
        assert all(row["held_for_quiet_hours"] for row in held)
        window_end = quiet_settings.quiet_hours.window_end(clock.now())
        assert all(row["send_after"] >= window_end for row in held)
        # Planning itself did not wait on the window.
        session = await session_of(db)
        assert session is not None
        assert session.status is SessionStatus.AWAITING_APPROVAL
        assert telemetry.count(Event.QUIET_HOURS_HELD) > 0


# ------------------------------------------------------------ CP-AC-17


class TestDraftRemindersAndExpiry:
    """CP-AC-17, the one advisory criterion in this phase."""

    async def test_a_reminder_fires_once_and_then_the_draft_expires(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)
        timers = await db.fetch("select * from timers where status = 'pending' order by due_at")
        assert len(timers) == 2
        assert all(row["kind"] == PLANNER_TIMER_KIND for row in timers)

        # Fire the reminder, as the scheduler would.
        mark = await last_outbox_id(db)
        clock.advance(seconds=settings.draft_reminder_hours * 3600 + 60)
        await _fire_due_timers(db, clock)
        await drive(worker, db, clock, settings=settings, limit=4)

        assert await said(db, "still waiting on you", after=mark)

        # A second reminder must not fire.
        mark = await last_outbox_id(db)
        await _fire_due_timers(db, clock)
        await drive(worker, db, clock, settings=settings, limit=4)
        assert not await said(db, "still waiting on you", after=mark)

        clock.advance(seconds=settings.draft_expiry_hours * 3600)
        await _fire_due_timers(db, clock)
        await drive(worker, db, clock, settings=settings, limit=4)

        session = await db.fetchrow("select * from planner_sessions order by id desc limit 1")
        assert session["status"] == SessionStatus.EXPIRED.value
        assert await db.fetchval("select count(*) from courses") == 0
        assert telemetry.properties_for(Event.INTAKE_ABANDONED)[-1]["reason"] == "expiry"

    async def test_a_revision_after_expiry_starts_again_rather_than_revising(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """The edge case: a revision of something that no longer exists."""
        await plan_to_approval(worker, db, clock, settings, model_client, search_adapter)
        clock.advance(seconds=settings.draft_expiry_hours * 3600 + 60)
        await _fire_due_timers(db, clock)
        await drive(worker, db, clock, settings=settings, limit=4)

        await inject(db, clock, "/setup something fresh")
        await drive(worker, db, clock, settings=settings, limit=3)

        session = await session_of(db)
        assert session is not None
        assert session.status is SessionStatus.INTAKE
        assert session.intake["concept"] == "something fresh"


async def _fire_due_timers(db, clock) -> int:
    """What the scheduler does, without running the scheduler.

    The scheduler has its own tests; these cases are about what the planner
    does when a timer arrives, so the tick is performed directly.
    """
    from wiser.repository import insert_timer_event

    fired = 0
    async with db.transaction() as conn:
        rows = await claim_due_timers(conn, now=clock.now())
        for row in rows:
            await insert_timer_event(
                conn,
                timer_id=row["id"],
                kind=row["kind"],
                payload=row["payload"],
                due_at=row["due_at"],
                correlation_id=row["correlation_id"],
                now=clock.now(),
            )
            fired += 1
    return fired


def _then_fail_forever(model_client):
    """Every model call fails from the first planning step on."""

    def arm() -> None:
        model_client.fail_forever = True

    return arm


class TestStepFailureAndRetry:
    """ADR 0007 decision 6 and ADR 0006 parameter 15."""

    async def test_a_vendor_failure_never_dead_letters_the_event(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await complete_intake(
            worker, db, clock, settings, model_client, after_intake=_then_fail_forever(model_client)
        )
        await drive(worker, db, clock, settings=settings, limit=6)

        assert await db.fetchval("select count(*) from events where status = 'dead'") == 0
        session = await session_of(db)
        assert session is not None
        assert session.step_attempts >= 1
        assert telemetry.count(Event.PLANNER_STEP_FAILED) >= 1

    async def test_a_failed_step_schedules_its_own_retry(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await complete_intake(
            worker, db, clock, settings, model_client, after_intake=_then_fail_forever(model_client)
        )
        await drive(worker, db, clock, settings=settings, limit=4)

        timers = await db.fetch("select * from timers where status = 'pending'")
        assert any(row["payload"]["purpose"] == "step_retry" for row in timers)

    async def test_a_research_failure_uses_the_research_schedule(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        script_a_plan(model_client)
        search_adapter.fail_forever = True
        await complete_intake(worker, db, clock, settings, model_client)
        await drive(worker, db, clock, settings=settings, limit=6)

        scheduled = telemetry.properties_for(Event.RESEARCH_RETRY_SCHEDULED)
        assert scheduled
        assert scheduled[0]["delay_s"] == settings.research_retry_schedule[0]

    async def test_the_user_is_told_after_the_retry_bound(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """Parameter 15 protects the user's attention rather than the event."""
        await complete_intake(
            worker, db, clock, settings, model_client, after_intake=_then_fail_forever(model_client)
        )
        for _ in range(settings.planner_step_max_attempts + 1):
            await drive(worker, db, clock, settings=settings, limit=3)
            clock.advance(seconds=max(settings.outbox_backoff_schedule) + 1)
            await _fire_due_timers(db, clock)

        session = await db.fetchrow("select * from planner_sessions order by id desc limit 1")
        assert session["status"] == SessionStatus.FAILED.value
        assert await said(db, "Planning failed")


class TestStaleContinuations:
    """The edge case: a continuation claimed when its step is already done."""

    async def test_a_duplicate_continuation_does_one_step_of_work(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        script_a_plan(model_client)
        search_adapter.set_default_results([_hit("https://a.example.com/a", 0.95)])
        await complete_intake(worker, db, clock, settings, model_client)
        await drive(worker, db, clock, settings=settings, limit=2)

        pending = await db.fetchrow(
            "select * from events where source = 'internal' and status = 'pending' "
            "order by id desc limit 1"
        )
        assert pending is not None
        # A redelivery of the same continuation, which the inbox cannot
        # deduplicate because an internal event carries no update_id.
        async with db.transaction() as conn:
            from wiser.models import EventKind
            from wiser.repository import insert_internal_event

            await insert_internal_event(
                conn,
                kind=EventKind.CONTINUATION,
                payload=pending["payload"],
                chat_id=pending["chat_id"],
                correlation_id=pending["correlation_id"],
                now=clock.now(),
            )

        before = model_client.call_count
        clock.advance(seconds=settings.debounce_seconds + 1)
        await worker.run_once()

        assert model_client.call_count - before <= 1, "a duplicate ran a second step"
