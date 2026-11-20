"""Material researcher, automated test cases 6 to 13.

Fake search adapter, fake gateway, real Postgres. Numbering follows QA
section 12.3 of docs/plans/implementation_plan_material-researcher_1.md.

The result sets below are constructed as distributions rather than as single
scores, because ADR 0009's bands are relative to the set. A case that scripted
one result and asserted against a threshold would be testing a rule this
system does not have.
"""

from __future__ import annotations

import pytest

from wiser.gateway.base import ModelTransientError
from wiser.models import (
    Decision,
    Judge,
    ResearchUsage,
    SearchHit,
    TaskSlot,
)
from wiser.research.base import SearchTransientError
from wiser.telemetry.base import Event

pytestmark = pytest.mark.integration

SCOPE = "course-under-test"


def hit(url: str, score: float, *, text: str | None = "page text " * 40, title="A page"):
    return SearchHit(url=url, title=title, score=score, text=text)


def rejection_reasons(telemetry) -> list[str]:
    return [
        properties["reason"] for properties in telemetry.properties_for(Event.CANDIDATE_REJECTED)
    ]


async def research(
    researcher,
    search_adapter,
    *,
    topic_index=1,
    usage=None,
    seen=None,
    domains=None,
    topic="Advisory locks",
):
    return await researcher.research_topic(
        course_id=SCOPE,
        budget_scope=SCOPE,
        topic_index=topic_index,
        topic_title=topic,
        concept="Postgres",
        level="intermediate",
        goal="use them safely",
        usage=usage if usage is not None else ResearchUsage(),
        seen=seen if seen is not None else set(),
        domain_counts=domains if domains is not None else {},
    )


# --------------------------------------------------------------- case 6


class TestCase6RetrievalIsAHardGate:
    """MR-AC-1. PRD section 5.2 requires retrieval, not merely a good score."""

    async def test_a_high_scoring_unretrievable_link_never_reaches_the_read_list(
        self, researcher, search_adapter, telemetry
    ):
        search_adapter.unretrievable.add("https://dead.example.com/a")
        search_adapter.script_results(
            [
                hit("https://dead.example.com/a", 0.95, text=None),
                hit("https://live.example.com/b", 0.90),
            ]
        )

        outcome = await research(researcher, search_adapter)

        urls = [item.url for item in outcome.accepted]
        assert "https://dead.example.com/a" not in urls
        assert "https://live.example.com/b" in urls
        reasons = rejection_reasons(telemetry)
        assert "no_content" in reasons

    async def test_empty_content_is_distinguishable_from_unretrievable(
        self, researcher, search_adapter, telemetry
    ):
        """A single falsy check would blur the two, and the rejection reason
        is what makes the north star diagnosable."""
        search_adapter.script_content("https://empty.example.com/a", "   ")
        search_adapter.script_results(
            [
                hit("https://empty.example.com/a", 0.95, text=None),
                hit("https://b.example.com/b", 0.9),
            ]
        )

        outcome = await research(researcher, search_adapter)

        assert "https://empty.example.com/a" not in [i.url for i in outcome.accepted]
        reasons = rejection_reasons(telemetry)
        assert "empty_content" in reasons

    async def test_a_rejected_candidate_is_still_recorded_with_its_reason(
        self, researcher, search_adapter
    ):
        search_adapter.unretrievable.add("https://dead.example.com/a")
        search_adapter.script_results([hit("https://dead.example.com/a", 0.95, text=None)])

        outcome = await research(researcher, search_adapter)

        rejected = [item for item in outcome.items if item.decision is Decision.REJECTED]
        assert rejected
        assert rejected[0].reason
        assert rejected[0].extract is None


# --------------------------------------------------------------- case 7


class TestCase7EscalationOnlyAtTheMargin:
    """MR-AC-4, asserted by call count.

    A cost assertion would pass against a fake that charges nothing, and the
    cheapness of this policy is the reason it was chosen over judging
    everything."""

    async def test_one_clear_accept_one_clear_reject_and_one_borderline(
        self, researcher, search_adapter, model_client, telemetry
    ):
        model_client.script(
            str(TaskSlot.RELEVANCE_JUDGEMENT),
            {"relevant": True, "reason": "it teaches the topic directly"},
        )
        search_adapter.script_results(
            [
                hit("https://a.example.com/clear-accept", 0.90),
                hit("https://b.example.com/borderline", 0.72),
                hit("https://c.example.com/clear-reject", 0.40),
            ]
        )

        outcome = await research(researcher, search_adapter)

        assert len(model_client.calls_for(str(TaskSlot.RELEVANCE_JUDGEMENT))) == 1
        assert telemetry.count(Event.JUDGEMENT_ESCALATED) == 1
        judges = {item.url: item.judge for item in outcome.accepted}
        assert judges["https://a.example.com/clear-accept"] is Judge.SCORE
        assert judges["https://b.example.com/borderline"] is Judge.MODEL

    async def test_a_set_with_no_borderline_items_escalates_nothing(
        self, researcher, search_adapter, model_client
    ):
        search_adapter.script_results(
            [hit("https://a.example.com/a", 0.90), hit("https://b.example.com/b", 0.30)]
        )

        await research(researcher, search_adapter)

        assert model_client.calls_for(str(TaskSlot.RELEVANCE_JUDGEMENT)) == []

    async def test_a_uniformly_poor_set_escalates_nothing_either(
        self, researcher, search_adapter, model_client, telemetry
    ):
        """MR-AC-3. Spending a model call to rank noise is the opposite of
        what a cheap-by-design policy is for."""
        search_adapter.script_results(
            [hit("https://a.example.com/a", 0.32), hit("https://b.example.com/b", 0.31)]
        )

        outcome = await research(researcher, search_adapter)

        assert outcome.accepted == []
        assert model_client.calls_for(str(TaskSlot.RELEVANCE_JUDGEMENT)) == []
        assert telemetry.count(Event.TOPIC_LEFT_UNSOURCED) == 1


# --------------------------------------------------------------- case 8


class TestCase8AFailedJudgementRejects:
    """MR-AC-5. Nothing reaches the read list because a check could not be
    completed."""

    async def test_a_judgement_that_errors_rejects_the_candidate(
        self, researcher, search_adapter, model_client, telemetry
    ):
        model_client.fail_forever = True
        model_client.fail_with = ModelTransientError
        search_adapter.script_results(
            [hit("https://a.example.com/a", 0.90), hit("https://b.example.com/b", 0.72)]
        )

        outcome = await research(researcher, search_adapter)

        urls = [item.url for item in outcome.accepted]
        assert "https://a.example.com/a" in urls, "the clear accept needed no judgement"
        assert "https://b.example.com/b" not in urls
        reasons = rejection_reasons(telemetry)
        assert "judgement_failed" in reasons

    async def test_a_judgement_that_says_no_rejects_with_its_reason(
        self, researcher, search_adapter, model_client
    ):
        model_client.script(
            str(TaskSlot.RELEVANCE_JUDGEMENT),
            {"relevant": False, "reason": "it is a product page, not a tutorial"},
        )
        search_adapter.script_results(
            [hit("https://a.example.com/a", 0.90), hit("https://b.example.com/b", 0.72)]
        )

        outcome = await research(researcher, search_adapter)

        rejected = [item for item in outcome.items if item.decision is Decision.REJECTED]
        assert rejected[0].reason == "it is a product page, not a tutorial"
        assert rejected[0].judge is Judge.MODEL


# --------------------------------------------------------------- case 9


class TestCase9DuplicatesAndDomains:
    """MR-AC-6."""

    async def test_the_same_url_across_two_topics_appears_once(
        self, researcher, search_adapter, telemetry
    ):
        seen: set[str] = set()
        domains: dict[str, int] = {}
        usage = ResearchUsage()
        shared = hit("https://shared.example.com/page", 0.90)
        search_adapter.script_results([shared, hit("https://other.example.com/a", 0.88)])
        search_adapter.script_results([shared, hit("https://third.example.com/b", 0.87)])

        first = await research(
            researcher, search_adapter, topic_index=1, usage=usage, seen=seen, domains=domains
        )
        second = await research(
            researcher, search_adapter, topic_index=2, usage=usage, seen=seen, domains=domains
        )

        assert "https://shared.example.com/page" in [i.url for i in first.accepted]
        assert "https://shared.example.com/page" not in [i.url for i in second.items]
        reasons = rejection_reasons(telemetry)
        assert "duplicate" in reasons

    async def test_the_domain_cap_is_enforced_across_the_course(
        self, researcher, search_adapter, telemetry
    ):
        seen: set[str] = set()
        domains: dict[str, int] = {}
        usage = ResearchUsage()
        for topic_index in (1, 2):
            search_adapter.script_results(
                [
                    hit(f"https://one.example.com/{topic_index}a", 0.92),
                    hit(f"https://one.example.com/{topic_index}b", 0.91),
                ]
            )
            await research(
                researcher,
                search_adapter,
                topic_index=topic_index,
                usage=usage,
                seen=seen,
                domains=domains,
            )

        assert domains["one.example.com"] == 2
        reasons = rejection_reasons(telemetry)
        assert "domain_cap" in reasons

    async def test_the_cap_emptying_a_topic_reports_it_empty(
        self, researcher, search_adapter, telemetry
    ):
        """Rather than filling it with a duplicate, which is the failure the
        cap exists to prevent in the first place."""
        domains = {"one.example.com": 2}
        search_adapter.script_results([hit("https://one.example.com/c", 0.95)])

        outcome = await research(researcher, search_adapter, domains=domains)

        assert outcome.accepted == []
        assert outcome.unsourced_reason == "all_rejected"
        assert telemetry.count(Event.TOPIC_LEFT_UNSOURCED) == 1


# -------------------------------------------------------------- case 10


class TestCase10BudgetsAreEnforcedAndVisible:
    """MR-AC-7. Each of the four budgets, driven to exhaustion in turn."""

    async def test_the_per_course_search_budget_ends_the_pass(
        self, researcher, search_adapter, settings, telemetry
    ):
        usage = ResearchUsage(searches=settings.research_searches_per_course)

        outcome = await research(researcher, search_adapter, usage=usage)

        assert search_adapter.search_calls == 0
        assert outcome.unsourced_reason == "budget_exhausted"
        kinds = [
            properties["budget_kind"]
            for properties in telemetry.properties_for(Event.RESEARCH_BUDGET_EXHAUSTED)
        ]
        assert "searches_course" in kinds

    async def test_the_per_topic_search_budget_bounds_the_reformulation(
        self, researcher, search_adapter, settings, model_client
    ):
        """Two per topic is one query plus one reformulation, so a topic can
        never spend the whole course pool on its own."""
        model_client.script(str(TaskSlot.QUERY_REFORMULATION), {"query": "another try"})
        search_adapter.script_results([])
        search_adapter.script_results([])

        await research(researcher, search_adapter)

        assert search_adapter.search_calls == settings.research_searches_per_topic

    async def test_the_retrieval_budget_ends_the_pass_cleanly(
        self, researcher, search_adapter, settings, telemetry
    ):
        usage = ResearchUsage(retrievals=settings.research_retrievals_per_course)
        # Text absent, so retrieval is required and the budget bites.
        search_adapter.script_results([hit("https://a.example.com/a", 0.95, text=None)])

        outcome = await research(researcher, search_adapter, usage=usage)

        assert outcome.accepted == []
        kinds = [
            properties["budget_kind"]
            for properties in telemetry.properties_for(Event.RESEARCH_BUDGET_EXHAUSTED)
        ]
        assert "retrievals" in kinds

    async def test_the_judgement_budget_rejects_rather_than_accepting_on_trust(
        self, researcher, search_adapter, settings, model_client, telemetry
    ):
        usage = ResearchUsage(judgements=settings.research_judgements_per_course)
        search_adapter.script_results(
            [hit("https://a.example.com/a", 0.90), hit("https://b.example.com/b", 0.72)]
        )

        outcome = await research(researcher, search_adapter, usage=usage)

        assert model_client.calls_for(str(TaskSlot.RELEVANCE_JUDGEMENT)) == []
        assert "https://b.example.com/b" not in [i.url for i in outcome.accepted]
        kinds = [
            properties["budget_kind"]
            for properties in telemetry.properties_for(Event.RESEARCH_BUDGET_EXHAUSTED)
        ]
        assert "judgements" in kinds

    async def test_inline_text_costs_no_retrieval_budget(self, researcher, search_adapter):
        """The search already carried the text, so there is no round trip to
        bound. Counting it would exhaust the budget for work never done."""
        usage = ResearchUsage()
        search_adapter.script_results([hit("https://a.example.com/a", 0.95)])

        await research(researcher, search_adapter, usage=usage)

        assert usage.retrievals == 0
        assert usage.searches == 1


# -------------------------------------------------------------- case 11


class TestCase11TransientFailure:
    """MR-AC-8. The researcher raises; the planner is what schedules the
    retry, and that half is asserted in the planner cases."""

    async def test_a_search_failure_surfaces_rather_than_being_swallowed(
        self, researcher, search_adapter
    ):
        search_adapter.fail_next = 1

        with pytest.raises(SearchTransientError):
            await research(researcher, search_adapter)

    async def test_a_retried_pass_completes_the_read_list(self, researcher, search_adapter):
        search_adapter.fail_next = 1
        with pytest.raises(SearchTransientError):
            await research(researcher, search_adapter)

        search_adapter.script_results([hit("https://a.example.com/a", 0.95)])
        outcome = await research(researcher, search_adapter)

        assert len(outcome.accepted) == 1


# -------------------------------------------------------------- case 12


class TestCase12ZeroResults:
    """MR-AC-9. Exactly one reformulation: not two, and not zero."""

    async def test_one_reformulation_then_the_topic_is_reported_empty(
        self, researcher, search_adapter, model_client, telemetry
    ):
        model_client.script(str(TaskSlot.QUERY_REFORMULATION), {"query": "a better query"})
        search_adapter.script_results([])
        search_adapter.script_results([])

        outcome = await research(researcher, search_adapter)

        assert len(model_client.calls_for(str(TaskSlot.QUERY_REFORMULATION))) == 1
        assert search_adapter.search_calls == 2
        assert outcome.unsourced_reason == "no_results"
        issued = telemetry.properties_for(Event.SEARCH_ISSUED)
        assert [properties["reformulated"] for properties in issued] == [False, True]

    async def test_a_reformulation_that_finds_something_completes_the_topic(
        self, researcher, search_adapter, model_client
    ):
        model_client.script(str(TaskSlot.QUERY_REFORMULATION), {"query": "a better query"})
        search_adapter.script_results([])
        search_adapter.script_results([hit("https://a.example.com/a", 0.95)])

        outcome = await research(researcher, search_adapter)

        assert len(outcome.accepted) == 1

    async def test_a_reformulation_that_fails_leaves_the_topic_empty_quietly(
        self, researcher, search_adapter, model_client
    ):
        model_client.fail_forever = True
        search_adapter.script_results([])

        outcome = await research(researcher, search_adapter)

        assert outcome.unsourced_reason == "no_results"
        assert search_adapter.search_calls == 1


# -------------------------------------------------------------- case 13


class TestCase13AcceptedItemsCarryTheirEvidence:
    """MR-AC-10. Phase 3 writes a quiz from the row alone."""

    async def test_every_accepted_item_has_content_a_timestamp_and_a_verdict(
        self, researcher, search_adapter, clock
    ):
        search_adapter.script_results([hit("https://a.example.com/a", 0.95)])

        outcome = await research(researcher, search_adapter)

        item = outcome.accepted[0]
        assert item.extract and item.extract.strip()
        assert item.retrieved_at == clock.now()
        assert item.decision is Decision.ACCEPTED
        assert item.reason
        assert item.judge in (Judge.SCORE, Judge.MODEL)
        assert item.score_relative is not None

    async def test_an_oversized_extract_is_truncated_and_says_so(
        self, researcher, search_adapter, settings
    ):
        """The edge case. Phase 3 has to know it is working from a partial
        source rather than infer it from the length."""
        search_adapter.script_content("https://a.example.com/a", "x" * 50_000)
        search_adapter.script_results([hit("https://a.example.com/a", 0.95, text=None)])

        outcome = await research(researcher, search_adapter)

        item = outcome.accepted[0]
        assert len(item.extract) == settings.extract_max_chars
        assert item.extract_truncated is True

    async def test_the_items_round_trip_through_postgres(
        self, researcher, search_adapter, db, clock
    ):
        """The read list is written through a domain write, so what the test
        proves is that the row keeps everything the dataclass carried."""
        from wiser.models import DomainWrite
        from wiser.repository import apply_domain_write, read_list_for_session

        session_id = await db.fetchval(
            "insert into planner_sessions (budget_scope, chat_id, created_at, updated_at) "
            "values ($1, 1, now(), now()) returning id",
            SCOPE,
        )
        search_adapter.script_results([hit("https://a.example.com/a", 0.95)])
        outcome = await research(researcher, search_adapter)

        from wiser.planner.service import Planner

        write: DomainWrite = Planner._read_list_write(
            object.__new__(Planner), session_id, outcome.accepted[0]
        )
        async with db.transaction() as conn:
            await apply_domain_write(conn, write, now=clock.now())
            stored = await read_list_for_session(conn, session_id, accepted_only=True)

        assert len(stored) == 1
        assert stored[0].url == "https://a.example.com/a"
        assert stored[0].extract
        assert stored[0].judge is Judge.SCORE
        assert stored[0].retrieved_at is not None

    async def test_a_duplicate_write_is_a_no_op(self, researcher, search_adapter, db, clock):
        """M11. A step that runs twice produces one row, which is what makes
        the crash recovery safe."""
        from wiser.planner.service import Planner
        from wiser.repository import apply_domain_write

        session_id = await db.fetchval(
            "insert into planner_sessions (budget_scope, chat_id, created_at, updated_at) "
            "values ($1, 1, now(), now()) returning id",
            f"{SCOPE}-dup",
        )
        search_adapter.script_results([hit("https://a.example.com/a", 0.95)])
        outcome = await research(researcher, search_adapter)
        write = Planner._read_list_write(object.__new__(Planner), session_id, outcome.accepted[0])

        async with db.transaction() as conn:
            await apply_domain_write(conn, write, now=clock.now())
            await apply_domain_write(conn, write, now=clock.now())

        assert (
            await db.fetchval(
                "select count(*) from read_list_items where session_id = $1", session_id
            )
            == 1
        )


class TestTelemetryCarriesNoContent:
    """The tracking plan records a domain hash and a topic index, never a URL
    or a query string."""

    async def test_no_url_or_query_appears_in_an_emitted_property(
        self, researcher, search_adapter, telemetry
    ):
        search_adapter.script_results(
            [hit("https://secret.example.com/a", 0.95), hit("https://b.example.com/b", 0.2)]
        )

        await research(researcher, search_adapter)

        for _, properties in telemetry.events:
            flattened = " ".join(str(value) for value in properties.values())
            assert "secret.example.com" not in flattened
            assert "Advisory locks" not in flattened

    async def test_an_accepted_candidate_records_a_domain_hash(
        self, researcher, search_adapter, telemetry
    ):
        from wiser.research.service import domain_hash

        search_adapter.script_results([hit("https://a.example.com/a", 0.95)])

        await research(researcher, search_adapter)

        properties = telemetry.properties_for(Event.CANDIDATE_ACCEPTED)[0]
        assert properties["domain_hash"] == domain_hash("a.example.com")
        assert properties["score_relative"] == 0.0
