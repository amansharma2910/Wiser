"""Search fallback: the blocking criteria the first test pass left partial.

SF-AC-3 through to the planner's timer retry, SF-AC-4's log line, SF-AC-5
over a whole planning pass, SF-AC-9 (quizzes from an Octen extract),
SF-AC-11 and SF-AC-12 through the real verifier, and SF-AC-14's startup
warning. Numbering follows QA section 12 of
docs/plans/implementation_plan_search-fallback_1.md. A fake Exa and a fake
Octen stand in for the vendors, with the fake gateway and real Postgres.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

from wiser.config import Settings
from wiser.models import ResearchUsage, SearchHit, TaskSlot
from wiser.research.base import SearchTransientError
from wiser.research.fake import FakeSearchAdapter
from wiser.research.service import Researcher
from wiser.telemetry.base import Event
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.planning import drive, inject, outbox_bodies, script_a_plan, script_minutes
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

OCTEN_TEXT = "Octen's page says advisory locks are cooperative between sessions. " * 30
OCTEN_ALTERNATIVES = [
    SearchHit(url="https://c.example.org/guide", title="An Octen guide"),
    SearchHit(url="https://d.example.org/notes", title="Octen notes"),
]
EXA_ALTERNATIVES = [
    SearchHit(
        url="https://c.example.com/guide", title="A better guide", score=0.96, text=TOPIC_EXTRACT
    ),
    SearchHit(
        url="https://d.example.com/notes", title="Clear notes", score=0.94, text=TOPIC_EXTRACT
    ),
]


class FakeOcten(FakeSearchAdapter):
    name = "octen"


class ExaDown(SearchTransientError):
    """Exa's own error, distinguishable from anything Octen raises."""


@pytest.fixture
def octen() -> FakeOcten:
    adapter = FakeOcten()
    adapter.set_default_results(
        [
            SearchHit(url="https://o1.example.org/locks", title="Locks, unscored"),
            SearchHit(url="https://o2.example.org/more", title="More, unscored"),
        ]
    )
    return adapter


@pytest.fixture
def researcher(search_adapter, octen, gateway, settings, clock, telemetry, alerter) -> Researcher:
    return Researcher(
        search_adapter,
        gateway=gateway,
        settings=settings,
        clock=clock,
        telemetry=telemetry,
        fallback=octen,
        alerter=alerter,
    )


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


def judge(model_client, *, times: int = 2) -> None:
    for _ in range(times):
        model_client.script(
            str(TaskSlot.RELEVANCE_JUDGEMENT),
            {"relevant": True, "reason": "judged relevant to the topic"},
        )


def verdict(band: str) -> dict:
    return {
        "verdict": band,
        "justification": f"Judged {band}: relevant to the topic and clearly written.",
        "core_ideas": ["Locks are advisory.", "They are held per session.", "Release them."],
    }


async def say(worker, db, clock, settings, text: str) -> None:
    await inject(db, clock, text)
    await drive(worker, db, clock, settings=settings)


async def start_planning(worker, db, clock, settings, model_client) -> None:
    """Intake, then let the planning steps run until they stop."""
    script_a_plan(model_client, days=3)
    script_minutes(model_client, 30)
    await inject(db, clock, "/setup Postgres advisory locks")
    for answer in ("beginner", "ship a feature", "30"):
        await drive(worker, db, clock, settings=settings, limit=4)
        await inject(db, clock, answer)
    await drive(worker, db, clock, settings=settings, limit=8)


# ------------------------------------------------------------- SF-AC-3


class TestBothFailingReachesTheTimerRetry:
    async def test_the_planner_waits_on_its_research_retry_with_exa_s_error(
        self, worker, db, clock, settings, model_client, search_adapter, octen, telemetry
    ):
        """Both providers fail while planning: Exa's error, not Octen's,
        reaches the ADR 0009 research retry, and nothing reformulates."""
        search_adapter.fail_forever = True
        search_adapter.fail_with = ExaDown
        octen.fail_forever = True
        await start_planning(worker, db, clock, settings, model_client)

        assert octen.queries, "Octen was tried"
        assert octen.queries[0] == search_adapter.queries[0]
        timers = await db.fetch("select payload from timers where status = 'pending'")
        assert any(t["payload"].get("purpose") == "research_retry" for t in timers)
        scheduled = telemetry.properties_for(Event.RESEARCH_RETRY_SCHEDULED)
        assert scheduled and scheduled[0]["error_class"] == "ExaDown"
        assert scheduled[0]["delay_s"] == settings.research_retry_schedule[0]
        assert model_client.calls_for(str(TaskSlot.QUERY_REFORMULATION)) == []


# ------------------------------------------------------------- SF-AC-4


class TestTheProviderLogLine:
    async def test_one_line_per_call_with_provider_and_outcome_and_never_the_query(
        self, researcher, search_adapter, model_client, caplog
    ):
        search_adapter.fail_next = 1
        judge(model_client)
        with caplog.at_level(logging.INFO, logger="wiser.research.service"):
            await researcher.research_topic(
                course_id="scope",
                budget_scope="scope",
                topic_index=1,
                topic_title="Advisory locks",
                concept="Postgres",
                level="intermediate",
                goal="use them safely",
                usage=ResearchUsage(),
                seen=set(),
                domain_counts={},
            )
        lines = [r for r in caplog.records if r.getMessage() == "search provider call"]
        assert [(r.provider, r.fallback, r.outcome) for r in lines] == [
            ("exa", False, "transient"),
            ("octen", True, "ok"),
        ]
        query = search_adapter.queries[0]
        assert "advisory" in query.lower(), "the query is identifiable"
        for record in lines:
            assert query not in repr(record.__dict__)
        assert query not in caplog.text


# ------------------------------------------------------------- SF-AC-5


class TestTheCapsHoldOverAWholePass:
    async def test_exa_failing_every_call_never_breaks_a_course_cap(
        self, worker, db, clock, settings, model_client, search_adapter, octen
    ):
        settings.research_searches_per_course = 4
        settings.research_retrievals_per_course = 3
        settings.research_judgements_per_course = 2
        search_adapter.fail_forever = True
        octen.set_default_results(
            [SearchHit(url=f"https://o{i}.example.org/page", title=f"Page {i}") for i in range(6)]
        )
        judge(model_client, times=12)
        await approve_course(
            worker, db, clock, settings, model_client, search_adapter, topics=3, reading=True
        )

        provider_calls = len(search_adapter.queries) + len(octen.queries)
        assert provider_calls <= settings.research_searches_per_course
        # The caps bind: the pass ran out of searches and judgements.
        assert provider_calls == settings.research_searches_per_course
        fetched = sum(len(urls) for urls in octen.contents_calls) + sum(
            len(urls) for urls in search_adapter.contents_calls
        )
        assert fetched <= settings.research_retrievals_per_course
        judged = len(model_client.calls_for(str(TaskSlot.RELEVANCE_JUDGEMENT)))
        assert judged <= settings.research_judgements_per_course
        assert judged == settings.research_judgements_per_course
        usage = await db.fetchrow(
            "select searches_used, retrievals_used, judgements_used from planner_sessions"
        )
        assert usage["searches_used"] <= settings.research_searches_per_course
        assert usage["retrievals_used"] <= settings.research_retrievals_per_course
        assert usage["judgements_used"] <= settings.research_judgements_per_course

    async def test_the_shared_judgement_cap_is_thirty(self, settings):
        assert Settings.model_fields["research_judgements_per_course"].default == 30
        assert settings.research_judgements_per_course == 30


# ------------------------------------------------------------- SF-AC-9


class TestOctenSourcedQuizzes:
    async def test_questions_are_written_from_the_stored_octen_extract(
        self, worker, db, clock, settings, model_client, search_adapter, octen
    ):
        octen.set_default_results([SearchHit(url="https://o1.example.org/locks", title="Locks")])
        octen.script_content("https://o1.example.org/locks", OCTEN_TEXT)
        search_adapter.fail_forever = True
        judge(model_client, times=12)
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        stored = await db.fetchval(
            "select extract from read_list_items where decision = 'accepted' "
            "and provider = 'octen' and topic_index = 1"
        )
        assert stored and OCTEN_TEXT[:50] in stored

        await reach_checkin(worker, db, clock, settings)
        script_lesson(model_client)
        script_questions(model_client, 1)
        await say(worker, db, clock, settings, "ready")
        questions = str(model_client.calls_for(str(TaskSlot.QUIZ_QUESTIONS))[-1]["messages"])
        assert stored[:60] in questions


# ------------------------------------------------- SF-AC-11, SF-AC-12


class TestTheVerifierFallsBackToOcten:
    async def test_an_exa_failure_spends_the_reserve_on_octen_and_keeps_provenance(
        self, worker, db, clock, settings, model_client, search_adapter, octen, telemetry
    ):
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        exa_before, octen_before = len(search_adapter.queries), len(octen.queries)
        search_adapter.fail_next = 1
        octen.set_default_results(OCTEN_ALTERNATIVES)
        judge(model_client, times=2)
        model_client.script(str(TaskSlot.VERIFY_GRADE), verdict("skip"))
        await say(worker, db, clock, settings, "/verify 2")

        assert len(search_adapter.queries) == exa_before + 1
        assert len(octen.queries) == octen_before + 1
        assert model_client.calls_for(str(TaskSlot.QUERY_REFORMULATION)) == []
        offered = telemetry.properties_for(Event.ALTERNATIVES_OFFERED)[-1]
        assert offered["searches"] == 2 and offered["offered"] == 2
        pending = await db.fetchval("select pending_request from courses")
        assert [c["provider"] for c in pending["candidates"]] == ["octen", "octen"]

        await say(worker, db, clock, settings, "1")
        provider = await db.fetchval(
            "select provider from read_list_items where url = 'https://c.example.org/guide'"
        )
        assert provider == "octen"

    async def test_a_pending_candidate_without_a_provider_is_stored_as_exa(
        self, worker, db, clock, settings, model_client, search_adapter
    ):
        """A request saved before Phase 5 has no provider on its candidates."""
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        search_adapter.set_default_results(EXA_ALTERNATIVES)
        model_client.script(str(TaskSlot.VERIFY_GRADE), verdict("skip"))
        await say(worker, db, clock, settings, "/verify 2")
        pending = await db.fetchval("select pending_request from courses")
        for candidate in pending["candidates"]:
            candidate.pop("provider", None)
        await db.execute("update courses set pending_request = $1", pending)

        await say(worker, db, clock, settings, "1")
        provider = await db.fetchval(
            "select provider from read_list_items where url = 'https://c.example.com/guide'"
        )
        assert provider == "exa"


class TestTheVerifierWithNoOctenKey:
    @pytest.fixture
    def researcher(self, search_adapter, gateway, settings, clock, telemetry) -> Researcher:
        return Researcher(
            search_adapter, gateway=gateway, settings=settings, clock=clock, telemetry=telemetry
        )

    async def test_each_attempt_makes_one_search_and_later_ones_are_timer_retries(
        self, worker, db, clock, settings, model_client, search_adapter
    ):
        """SF-AC-12 with no fallback: at most one search per attempt, never a
        reformulation with the reserved call, and the retry on a timer."""
        await approve_course(worker, db, clock, settings, model_client, search_adapter)
        search_adapter.fail_forever = True
        before = search_adapter.search_calls
        model_client.script(str(TaskSlot.VERIFY_GRADE), verdict("skip"))
        await say(worker, db, clock, settings, "/verify 2")
        assert search_adapter.search_calls == before + 1
        assert "I could not search for alternatives just now" in (await outbox_bodies(db))[-1]

        [timer] = await pending_timers(db, kind="verifier", purpose="alternatives_retry")
        clock.set(timer["due_at"])
        await fire_timers(db, clock)
        await drive(worker, db, clock, settings=settings)
        assert search_adapter.search_calls == before + 2
        assert model_client.calls_for(str(TaskSlot.QUERY_REFORMULATION)) == []


# ------------------------------------------------------------- SF-AC-14


class TestNoOctenKey:
    def test_startup_warns_once_and_builds_no_fallback(self, settings, caplog):
        from wiser.factories import build_fallback_search

        settings.octen_api_key = ""
        with caplog.at_level(logging.WARNING, logger="wiser.factories"):
            assert build_fallback_search(settings) is None
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "no Octen key" in warnings[0].getMessage()

    async def test_with_a_key_the_octen_adapter_is_built(self, settings):
        from wiser.factories import build_fallback_search
        from wiser.research.octen import OctenAdapter

        settings.octen_api_key = "octen-test-key"
        adapter = build_fallback_search(settings)
        assert isinstance(adapter, OctenAdapter)
        await adapter.close()
