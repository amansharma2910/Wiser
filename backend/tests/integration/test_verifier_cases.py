"""Material verifier integration cases, and the shared pending-request case.

Numbering follows QA section 12.3 of docs/plans/implementation_plan_material-verifier_1.md,
with P4-AC-3 from the nudge-policy plan's shared criteria. A course is
approved through the real planner with two readings on its first topic.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from wiser.channels.fake import SimulatedProcessDeath
from wiser.models import SearchHit, TaskSlot
from wiser.repository import topic_reading
from wiser.telemetry.base import FORBIDDEN_PROPERTIES, Event
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.planning import drive, inject, last_outbox_id, outbox_bodies
from support.sessions import (
    TOPIC_EXTRACT,
    approve_course,
    fire_timers,
    pending_timers,
    reach_checkin,
    script_lesson,
    script_questions,
)

pytestmark = pytest.mark.integration


def read_file(path) -> str:
    """A blocking read in an async test, kept behind a helper as the planner
    and session suites do: the course file is kilobytes, read once."""
    return Path(path).read_text()


@pytest.fixture
def worker(db, settings, clock, telemetry, alerter, planner, sessions, nudger, replanner, verifier):
    return Worker(
        db,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        alerter=alerter,
        handler=Handler(
            planner, sessions, nudges=nudger, replans=replanner, verifier=verifier
        ).handle,
    )


def verdict(band: str = "worth_reading") -> dict:
    return {
        "verdict": band,
        "justification": f"Judged {band}: relevant to the topic and clearly written.",
        "core_ideas": ["Locks are advisory.", "They are held per session.", "Release them."],
    }


async def say(worker, db, clock, settings, text: str) -> None:
    await inject(db, clock, text)
    await drive(worker, db, clock, settings=settings)


async def items(db) -> list[dict]:
    rows = await db.fetch(
        "select * from read_list_items where course_id is not null and decision = 'accepted' "
        "order by topic_index, id"
    )
    return [dict(r) for r in rows]


ALTERNATIVES = [
    SearchHit(
        url="https://c.example.com/guide", title="A better guide", score=0.96, text=TOPIC_EXTRACT
    ),
    SearchHit(
        url="https://d.example.com/notes", title="Clear notes", score=0.94, text=TOPIC_EXTRACT
    ),
]


# --------------------------------------------- cases 3, MV-AC-1, 4, 5


class TestCase3VerifyByCommand:
    async def test_list_grade_and_repeat(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        assert len(await items(db)) == 2
        calls = model_client.call_count
        mark = await last_outbox_id(db)
        await say(worker, db, clock, settings, "/verify")
        listing = (await outbox_bodies(db, after=mark))[-1]
        assert "1. Locks explained" in listing and "2. More on locks" in listing
        assert model_client.call_count == calls

        searches = search_adapter.search_calls
        fetches = len(search_adapter.contents_calls)
        model_client.script(str(TaskSlot.VERIFY_GRADE), verdict())
        await say(worker, db, clock, settings, "/verify 1")
        report = (await outbox_bodies(db))[-1]
        assert "Verdict: Worth reading" in report and "Core ideas:" in report
        grade_call = model_client.calls_for(str(TaskSlot.VERIFY_GRADE))[0]
        assert "Advisory locks are application-defined locks." in str(grade_call)
        # MV-AC-4: the stored extract, with no search and no fetch.
        assert search_adapter.search_calls == searches
        assert len(search_adapter.contents_calls) == fetches
        row = (await items(db))[0]
        assert (row["verdict"], row["not_recommended"]) == ("worth_reading", False)
        assert len(row["core_ideas"]) == 3

        await say(worker, db, clock, settings, "/verify 1")
        assert len(model_client.calls_for(str(TaskSlot.VERIFY_GRADE))) == 1
        assert "verdict I gave before" in (await outbox_bodies(db))[-1]

        await say(worker, db, clock, settings, "/verify 9")
        assert "Send /verify and a number" in (await outbox_bodies(db))[-1]
        for name, properties in telemetry.events:
            if name.startswith(("verify", "source", "alternatives")):
                assert not set(properties) & FORBIDDEN_PROPERTIES


# ------------------------------------------- cases 7 and 9, MV-AC-6, 7, 8, 9


class TestCase7SkipAndAlternatives:
    async def skip_second(self, worker, db, clock, settings, model_client, search_adapter):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        search_adapter.set_default_results(ALTERNATIVES)
        model_client.script(str(TaskSlot.VERIFY_GRADE), verdict("skip"))
        await say(worker, db, clock, settings, "/verify 2")

    async def test_a_skip_flags_the_source_and_offers_checked_alternatives(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await self.skip_second(worker, db, clock, settings, model_client, search_adapter)
        skipped = (await items(db))[1]
        assert (skipped["decision"], skipped["not_recommended"]) == ("accepted", True)
        async with db.acquire() as conn:
            course_id = await conn.fetchval("select id from courses")
            reading = await topic_reading(conn, course_id, 1)
        assert skipped["url"] not in {r["url"] for r in reading}
        offer = (await outbox_bodies(db))[-1]
        assert "Alternatives for" in offer and "Reply 1, 2, both, or none" in offer
        offered = [p for n, p in telemetry.events if n == str(Event.ALTERNATIVES_OFFERED)]
        assert offered[0]["offered"] == 2
        assert offered[0]["searches"] <= 1 and offered[0]["fetches"] <= 6
        pending = await db.fetchval("select pending_request from courses")
        assert pending["kind"] == "alternatives_pick"

    async def test_a_confirmed_alternative_joins_the_topic(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await self.skip_second(worker, db, clock, settings, model_client, search_adapter)
        course = await db.fetchrow("select * from courses")
        await say(worker, db, clock, settings, "1")
        added = await db.fetchrow(
            "select * from read_list_items where url = 'https://c.example.com/guide'"
        )
        assert added["topic_id"] is not None and added["course_id"] == course["id"]
        async with db.acquire() as conn:
            reading = await topic_reading(conn, course["id"], 1)
        assert "https://c.example.com/guide" in {r["url"] for r in reading}
        after = await db.fetchrow("select * from courses")
        assert after["syllabus_version"] > course["syllabus_version"]
        assert after["pending_request"] is None
        assert read_file(after["markdown_path"]).count("Read list changed") == 1
        assert "Added to your read list" in (await outbox_bodies(db))[-1]

    async def test_none_adds_nothing_and_the_lesson_takes_over(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await self.skip_second(worker, db, clock, settings, model_client, search_adapter)
        await say(worker, db, clock, settings, "none")
        assert (
            await db.fetchval(
                "select count(*) from read_list_items where reason = 'verifier_alternative'"
            )
            == 0
        )
        resolved = [p for n, p in telemetry.events if n == str(Event.ALTERNATIVES_RESOLVED)]
        assert resolved[-1]["outcome"] == "none"


# ------------------------------------------------ case 4, MV-AC-2, P4-AC-3


class TestCase4PlainLanguageAndPendingRequests:
    async def recognised(self, worker, db, clock, settings, model_client, search_adapter):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        model_client.script(str(TaskSlot.VERIFY_INTENT), {"is_request": True, "item": 2})
        await say(worker, db, clock, settings, "is the second link any good?")
        assert "Verify reading 2" in (await outbox_bodies(db))[-1]
        assert model_client.calls_for(str(TaskSlot.VERIFY_GRADE)) == []

    async def test_yes_within_the_window_grades_it(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await self.recognised(worker, db, clock, settings, model_client, search_adapter)
        model_client.script(str(TaskSlot.VERIFY_GRADE), verdict())
        await say(worker, db, clock, settings, "yes")
        assert len(model_client.calls_for(str(TaskSlot.VERIFY_GRADE))) == 1
        assert (await items(db))[1]["verdict"] == "worth_reading"

    async def test_a_late_yes_grades_nothing(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await self.recognised(worker, db, clock, settings, model_client, search_adapter)
        clock.advance(seconds=11 * 60)
        await say(worker, db, clock, settings, "yes")
        assert model_client.calls_for(str(TaskSlot.VERIFY_GRADE)) == []
        assert await db.fetchval("select pending_request from courses") is None

    async def test_an_end_request_replaces_a_verify_confirmation(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await self.recognised(worker, db, clock, settings, model_client, search_adapter)
        await say(worker, db, clock, settings, "/endcourse")
        await say(worker, db, clock, settings, "yes")
        assert await db.fetchval("select status from courses") == "abandoned"
        assert model_client.calls_for(str(TaskSlot.VERIFY_GRADE)) == []

    async def test_a_verify_confirmation_replaces_an_end_request(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        await say(worker, db, clock, settings, "/endcourse")
        model_client.script(str(TaskSlot.VERIFY_INTENT), {"is_request": True, "item": 1})
        await say(worker, db, clock, settings, "is the first reading any good?")
        model_client.script(str(TaskSlot.VERIFY_GRADE), verdict())
        await say(worker, db, clock, settings, "yes")
        assert await db.fetchval("select status from courses") == "active"
        assert len(model_client.calls_for(str(TaskSlot.VERIFY_GRADE))) == 1

    async def test_nothing_is_classified_while_a_quiz_question_is_open(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        await reach_checkin(worker, db, clock, settings)
        script_lesson(model_client)
        script_questions(model_client, 1)
        await say(worker, db, clock, settings, "ready")
        await say(worker, db, clock, settings, "is the second link any good?")
        assert model_client.calls_for(str(TaskSlot.VERIFY_INTENT)) == []

    async def test_a_message_that_is_not_a_request_goes_back_once(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        model_client.script(str(TaskSlot.VERIFY_INTENT), {"is_request": False, "item": None})
        model_client.script(
            str(TaskSlot.FREEFORM_ANSWER), {"answer": "Locks are cooperative.", "grounded": True}
        )
        mark = await last_outbox_id(db)
        await say(worker, db, clock, settings, "what is an advisory lock?")
        bodies = await outbox_bodies(db, after=mark)
        assert len(bodies) == 1 and "Locks are cooperative." in bodies[0]


# ------------------------------------------ cases 5, 6, 11, MV-AC-3, 4, 11


class TestCase11Degradation:
    async def test_at_the_ceiling_verification_is_unavailable_and_nothing_pauses(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        await db.execute("update courses set run_ceiling_usd = 0")
        await say(worker, db, clock, settings, "/verify 1")
        assert "unavailable now" in (await outbox_bodies(db))[-1]
        assert model_client.calls_for(str(TaskSlot.VERIFY_GRADE)) == []
        assert (await items(db))[0]["verdict"] is None
        assert await db.fetchval("select status from courses") == "active"

    async def test_an_unreadable_source_gets_no_verdict(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        first = (await items(db))[0]
        await db.execute("update read_list_items set extract = null where id = $1", first["id"])
        search_adapter.unretrievable.add(first["url"])
        await say(worker, db, clock, settings, "/verify 1")
        assert "could not read reading 1" in (await outbox_bodies(db))[-1]
        assert model_client.calls_for(str(TaskSlot.VERIFY_GRADE)) == []
        assert telemetry.count(Event.SOURCE_UNREADABLE) == 1
        assert len(search_adapter.contents_calls) >= 1

    async def test_a_pasted_url_off_the_list_is_refused_with_no_calls(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        """MV-AC-3."""
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        calls, searches = model_client.call_count, search_adapter.search_calls
        await say(worker, db, clock, settings, "check this source https://elsewhere.example.com/x")
        assert "only verify readings on your read list" in (await outbox_bodies(db))[-1]
        assert model_client.call_count == calls
        assert search_adapter.search_calls == searches

    async def test_a_pasted_url_on_the_list_asks_to_confirm(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        await say(worker, db, clock, settings, "is https://b.example.com/more any good?")
        assert "Verify reading 2" in (await outbox_bodies(db))[-1]
        assert model_client.calls_for(str(TaskSlot.VERIFY_INTENT)) == []


# ------------------------------- ADR 0020 decision 1, research retries


class TestResearchRetry:
    """A search outage while finding alternatives is waited out on the
    ``verifier`` timer (parameter 20), not failed."""

    async def skip_during_outage(
        self, worker, db, clock, settings, model_client, search_adapter, *, forever=False
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        search_adapter.set_default_results(ALTERNATIVES)
        search_adapter.fail_forever = forever
        search_adapter.fail_next = 0 if forever else 1
        model_client.script(str(TaskSlot.VERIFY_GRADE), verdict("skip"))
        await say(worker, db, clock, settings, "/verify 2")

    async def fire_retry(self, worker, db, clock, settings) -> None:
        timer = (await pending_timers(db, kind="verifier", purpose="alternatives_retry"))[0]
        clock.set(timer["due_at"])
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)

    async def test_a_search_outage_is_retried_and_then_offers(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await self.skip_during_outage(worker, db, clock, settings, model_client, search_adapter)
        # The verdict and its skip effect stand while the search is retried.
        assert (await items(db))[1]["not_recommended"] is True
        assert "I could not search for alternatives just now" in (await outbox_bodies(db))[-1]
        assert await db.fetchval("select pending_request from courses") is None
        timers = await pending_timers(db, kind="verifier", purpose="alternatives_retry")
        assert len(timers) == 1
        assert timers[0]["payload"]["attempt"] == 1
        scheduled = [p for n, p in telemetry.events if n == str(Event.RESEARCH_RETRY_SCHEDULED)]
        assert scheduled[-1]["delay_s"] == settings.research_retry_schedule[0]
        assert scheduled[-1]["owner"] == "verifier"
        assert telemetry.count(Event.ALTERNATIVES_OFFERED) == 0

        grades = len(model_client.calls_for(str(TaskSlot.VERIFY_GRADE)))
        await self.fire_retry(worker, db, clock, settings)
        offer = (await outbox_bodies(db))[-1]
        assert "Alternatives for" in offer and "Reply 1, 2, both, or none" in offer
        assert (await db.fetchval("select pending_request from courses"))["kind"] == (
            "alternatives_pick"
        )
        # The retry looks for alternatives only: no second grading call.
        assert len(model_client.calls_for(str(TaskSlot.VERIFY_GRADE))) == grades
        assert await pending_timers(db, kind="verifier") == []

    async def test_the_retries_stop_when_the_schedule_is_used_up(
        self, db, settings, clock, telemetry, worker, model_client, search_adapter
    ):
        await self.skip_during_outage(
            worker, db, clock, settings, model_client, search_adapter, forever=True
        )
        for _ in settings.research_retry_schedule:
            await self.fire_retry(worker, db, clock, settings)
        bodies = await outbox_bodies(db)
        assert sum("I could not search for alternatives just now" in b for b in bodies) == 1
        assert "I still could not search for alternatives" in bodies[-1]
        assert await pending_timers(db, kind="verifier") == []
        assert telemetry.count(Event.RESEARCH_RETRY_SCHEDULED) == len(
            settings.research_retry_schedule
        )
        resolved = [p for n, p in telemetry.events if n == str(Event.ALTERNATIVES_RESOLVED)]
        assert resolved[-1]["outcome"] == "none"

    async def test_a_retry_on_a_paused_course_is_dropped(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await self.skip_during_outage(worker, db, clock, settings, model_client, search_adapter)
        await db.execute("update courses set status = 'paused', paused_reason = 'learner'")
        searches, mark = search_adapter.search_calls, await last_outbox_id(db)
        await self.fire_retry(worker, db, clock, settings)
        assert search_adapter.search_calls == searches
        assert await outbox_bodies(db, after=mark) == []

    async def test_a_retry_lost_to_a_crash_offers_exactly_once(
        self, db, settings, clock, worker, model_client, search_adapter
    ):
        await self.skip_during_outage(worker, db, clock, settings, model_client, search_adapter)
        timer = (await pending_timers(db, kind="verifier", purpose="alternatives_retry"))[0]
        clock.set(timer["due_at"])
        await fire_timers(db, clock)
        # The process dies inside the retry run, before it commits.
        search_adapter.fail_with, search_adapter.fail_next = SimulatedProcessDeath, 1
        clock.advance(seconds=settings.debounce_seconds + 1)
        with pytest.raises(SimulatedProcessDeath):
            await worker.run_once()
        clock.advance(seconds=settings.claim_lease_seconds + 1)
        await drive(worker, db, clock, settings=settings)
        bodies = await outbox_bodies(db)
        assert sum("Alternatives for" in b for b in bodies) == 1
        assert (await db.fetchval("select pending_request from courses"))["kind"] == (
            "alternatives_pick"
        )
