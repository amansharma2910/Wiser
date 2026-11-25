"""Search fallback: integration cases.

Numbering follows QA section 12.3 of docs/plans/implementation_plan_search-fallback_1.md.
Two fake search adapters stand in for Exa and Octen, with the fake gateway
and real Postgres. The ``researcher`` fixture is overridden here so the
planner and the verifier built on it carry the fallback too.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from wiser.models import Decision, Judge, ResearchUsage, SearchHit, TaskSlot
from wiser.research.base import SearchAuthError, SearchTransientError
from wiser.research.fake import FakeSearchAdapter
from wiser.research.service import Researcher
from wiser.telemetry.base import FORBIDDEN_PROPERTIES, Event

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.sessions import approve_course

pytestmark = pytest.mark.integration

SCOPE = "course-under-test"


class FakeOcten(FakeSearchAdapter):
    name = "octen"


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


def judge(model_client, *, relevant: bool = True, times: int = 2) -> None:
    for _ in range(times):
        model_client.script(
            str(TaskSlot.RELEVANCE_JUDGEMENT),
            {"relevant": relevant, "reason": "judged relevant to the topic"},
        )


async def research(researcher, *, usage=None, topic_index=1):
    return await researcher.research_topic(
        course_id=SCOPE,
        budget_scope=SCOPE,
        topic_index=topic_index,
        topic_title="Advisory locks",
        concept="Postgres",
        level="intermediate",
        goal="use them safely",
        usage=usage if usage is not None else ResearchUsage(),
        seen=set(),
        domain_counts={},
    )


class TestCase3And4TheFallback:
    """SF-AC-1, SF-AC-2, SF-AC-4, SF-AC-8."""

    async def test_an_exa_error_is_answered_by_octen_and_every_hit_is_judged(
        self, researcher, search_adapter, octen, model_client, telemetry
    ):
        search_adapter.fail_next = 1
        judge(model_client)
        usage = ResearchUsage()
        outcome = await research(researcher, usage=usage)

        assert octen.queries == search_adapter.queries, "the same query"
        assert {item.provider for item in outcome.items} == {"octen"}
        assert all(item.judge is Judge.MODEL for item in outcome.accepted)
        assert len(outcome.accepted) == 2
        assert usage.searches == 2
        issued = telemetry.properties_for(Event.SEARCH_ISSUED)
        assert [(p["provider"], p["fallback"]) for p in issued] == [
            ("exa", False),
            ("octen", True),
        ]
        completed = telemetry.properties_for(Event.SEARCH_COMPLETED)
        assert [p["outcome"] for p in completed] == ["transient", "ok"]
        for name, props in telemetry.raw:
            if name.startswith("search_"):
                assert not set(props) & FORBIDDEN_PROPERTIES, (name, props)
        assert model_client.calls_for(str(TaskSlot.QUERY_REFORMULATION)) == []

    async def test_an_empty_exa_result_goes_to_octen_before_any_reformulation(
        self, researcher, search_adapter, octen, model_client
    ):
        search_adapter.script_results([])
        judge(model_client)
        outcome = await research(researcher)
        assert len(octen.queries) == 1
        assert model_client.calls_for(str(TaskSlot.QUERY_REFORMULATION)) == []
        assert {item.provider for item in outcome.accepted} == {"octen"}

    async def test_octen_hits_are_fetched_directly_never_through_exa(
        self, researcher, search_adapter, octen, model_client
    ):
        search_adapter.fail_next = 1
        judge(model_client)
        await research(researcher)
        assert search_adapter.contents_calls == []
        assert len(octen.contents_calls) == 2


class TestCase5BothFail:
    """SF-AC-3 and SF-AC-7."""

    async def test_both_errors_propagate_the_exa_error(self, researcher, search_adapter, octen):
        search_adapter.fail_next = 1
        octen.fail_next = 1
        with pytest.raises(SearchTransientError):
            await research(researcher)

    async def test_an_exa_error_and_an_empty_octen_answer_reformulate_once(
        self, researcher, search_adapter, octen, model_client
    ):
        """SF-AC-7, plan case 4. Octen answered, so the query is the problem:
        the reformulation runs, and no error reaches the timer retry."""
        search_adapter.fail_next = 1
        octen.script_results([])
        model_client.script(str(TaskSlot.QUERY_REFORMULATION), {"query": "postgres advisory lock"})
        judge(model_client)
        outcome = await research(researcher)
        assert len(model_client.calls_for(str(TaskSlot.QUERY_REFORMULATION))) == 1
        assert len(search_adapter.queries) == 2
        assert search_adapter.queries[1] == "postgres advisory lock"
        assert outcome.accepted, "the reformulated query found reading"

    async def test_an_exa_error_and_an_octen_error_propagate_exa_s(
        self, researcher, search_adapter, octen
    ):
        """SF-AC-3: the primary's error, not the fallback's, reaches the retry."""

        class ExaDown(SearchTransientError):
            pass

        search_adapter.fail_next = 1
        search_adapter.fail_with = ExaDown
        octen.fail_next = 1
        with pytest.raises(ExaDown):
            await research(researcher)

    async def test_both_empty_still_reformulates_once(
        self, researcher, search_adapter, octen, model_client
    ):
        search_adapter.script_results([])
        octen.script_results([])
        model_client.script(str(TaskSlot.QUERY_REFORMULATION), {"query": "postgres advisory lock"})
        search_adapter.script_results([])
        octen.script_results([])
        outcome = await research(researcher)
        assert len(model_client.calls_for(str(TaskSlot.QUERY_REFORMULATION))) == 1
        assert outcome.unsourced_reason == "no_results"
        assert len(search_adapter.queries) == 2 and len(octen.queries) == 2


class TestCase6Caps:
    """SF-AC-5, SF-AC-6 (advisory) and the shared judgement cap."""

    async def test_no_fallback_when_the_last_search_is_spent(
        self, researcher, search_adapter, octen, settings, telemetry
    ):
        search_adapter.fail_next = 1
        usage = ResearchUsage(searches=settings.research_searches_per_course - 1)
        with pytest.raises(SearchTransientError):
            await research(researcher, usage=usage)
        assert octen.queries == []
        assert usage.searches == settings.research_searches_per_course

    async def test_unjudged_octen_hits_are_rejected_at_the_judgement_cap(
        self, researcher, search_adapter, settings, telemetry
    ):
        search_adapter.fail_next = 1
        usage = ResearchUsage(judgements=settings.research_judgements_per_course)
        outcome = await research(researcher, usage=usage)
        assert outcome.accepted == []
        reasons = [p["reason"] for p in telemetry.properties_for(Event.CANDIDATE_REJECTED)]
        assert reasons.count("judgement_cap") == 2

    async def test_the_verifier_reserve_is_octen_s_alone(
        self, researcher, search_adapter, octen, model_client, settings
    ):
        """SF-AC-12: a reserved call goes to Octen, never to a reformulation."""
        cap = settings.research_searches_per_course
        search_adapter.fail_next = 1
        octen.script_results([])
        usage = ResearchUsage(searches=cap - 2, fallback_reserve=1)
        # Exa errored and Octen found nothing: the result is empty, and the
        # reformulation is refused because the reserve is spent.
        outcome = await research(researcher, usage=usage)
        assert outcome.accepted == []
        assert len(octen.queries) == 1
        assert model_client.calls_for(str(TaskSlot.QUERY_REFORMULATION)) == []
        assert usage.searches == cap


class TestCase9Alerts:
    """SF-AC-13."""

    async def test_an_exa_auth_error_alerts_once_and_still_falls_back(
        self, researcher, search_adapter, octen, model_client, alert_sender
    ):
        search_adapter.fail_forever = True
        search_adapter.fail_with = SearchAuthError
        judge(model_client, times=4)
        for topic in (1, 2):
            outcome = await research(researcher, topic_index=topic)
            assert outcome.accepted
        alerts = [a for a in alert_sender.alerts if str(a.alert_type) == "search_auth"]
        assert len(alerts) == 1

    async def test_an_octen_balance_failure_disables_the_fallback(
        self, researcher, search_adapter, octen, alert_sender
    ):
        search_adapter.fail_next = 2
        octen.fail_next = 1
        octen.fail_with = SearchAuthError
        with pytest.raises(SearchTransientError):
            await research(researcher)
        assert not researcher.has_fallback
        with pytest.raises(SearchTransientError):
            await research(researcher, topic_index=2)
        assert len(octen.queries) == 1
        assert [str(a.alert_type) for a in alert_sender.alerts] == ["search_auth"]


class TestCase3Planning:
    """SF-AC-11 and SF-AC-15's automated half: a course planned with Exa down."""

    async def test_a_course_is_planned_from_octen_with_provenance(
        self, worker, db, clock, settings, model_client, search_adapter, octen
    ):
        judge(model_client, times=12)
        search_adapter.fail_forever = True
        await approve_course(
            worker, db, clock, settings, model_client, search_adapter, reading=True
        )
        rows = await db.fetch(
            "select provider, judge, decision from read_list_items where decision = 'accepted'"
        )
        assert rows, "nothing was sourced"
        assert {(r["provider"], r["judge"]) for r in rows} == {("octen", "model")}
        assert all(r["decision"] == Decision.ACCEPTED.value for r in rows)


@pytest.fixture
def worker(db, settings, clock, telemetry, alerter, planner, sessions, nudger, replanner, verifier):
    from wiser.worker.handler import Handler
    from wiser.worker.service import Worker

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
