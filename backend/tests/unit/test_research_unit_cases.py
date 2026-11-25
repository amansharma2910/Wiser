"""Material researcher, automated test cases 1 to 5: unit, fast, no I/O.

Numbering follows QA section 12.3 of
docs/plans/implementation_plan_material-researcher_1.md.

QA section 12 is explicit about what makes this hard: ADR 0009 anchors accept
and reject to the best score in the same result set, so a test case is a
distribution rather than a number. Each class below names the shape it builds,
because a case that asserted against a constant would be testing a rule the
system does not have.
"""

from __future__ import annotations

import pytest

from wiser.config import Settings
from wiser.models import Band
from wiser.research.bands import (
    BandRule,
    band_result_set,
    canonical_url,
    domain_of,
    truncate_extract,
)
from wiser.research.service import build_query

# The ADR 0006 parameter 19 values.
RULE = BandRule(accept_margin=0.10, reject_margin=0.30, floor=0.30)


def bands(scores: list[float | None], rule: BandRule = RULE) -> list[Band]:
    return [banded.band for banded in band_result_set(scores, rule)]


# --------------------------------------------------------------- case 1


class TestCase1TheBandRuleOverThreeDistributions:
    """MR-AC-2 and MR-AC-3, over the three shapes the QA section names."""

    def test_a_tight_high_scoring_set(self):
        """Best 0.9. Accept at or above 0.80, reject below 0.60."""
        assert bands([0.90, 0.82, 0.55]) == [Band.ACCEPT, Band.ACCEPT, Band.REJECT]

    def test_a_spread_set(self):
        """Best 0.6. Accept at or above 0.50, reject below 0.30."""
        assert bands([0.60, 0.52, 0.45, 0.25]) == [
            Band.ACCEPT,
            Band.ACCEPT,
            Band.ESCALATE,
            Band.REJECT,
        ]

    def test_a_uniformly_poor_set(self):
        """MR-AC-3. Best 0.32, so nothing is accepted and nothing is paid to
        rank noise. A bad result set yields an empty topic, not its least bad
        member."""
        assert bands([0.32, 0.31, 0.20]) == [Band.REJECT, Band.REJECT, Band.REJECT]

    def test_the_same_raw_score_falls_differently_in_two_sets(self):
        """This is the behaviour a constant cannot produce, and the reason
        ADR 0009 chose relative bands at all."""
        in_a_strong_set = bands([0.90, 0.52])[1]
        in_a_weak_set = bands([0.60, 0.52])[1]

        assert in_a_strong_set is Band.REJECT
        assert in_a_weak_set is Band.ACCEPT

    def test_the_relative_score_is_recorded_against_the_best(self):
        """The tracking plan records the relative value and never the raw
        one, so nothing invites averaging across queries that do not share a
        scale."""
        banded = band_result_set([0.90, 0.82, 0.55], RULE)

        assert [b.relative for b in banded] == [0.0, -0.08, -0.35]


# --------------------------------------------------------------- case 2


class TestCase2TheFloorUnderTheRelativeRule:
    """An item that is relatively strong but absolutely weak is rejected."""

    def test_the_best_of_a_weak_set_is_still_rejected(self):
        assert bands([0.35, 0.34]) == [Band.REJECT, Band.REJECT]

    def test_a_set_that_just_clears_the_floor_can_accept(self):
        """At best 0.40 the set reaches floor plus the accept margin, so the
        rule engages normally."""
        assert bands([0.40, 0.39, 0.10])[0] is Band.ACCEPT

    def test_an_item_below_the_floor_is_rejected_even_in_a_good_set(self):
        """Best 0.95, so the reject threshold would be 0.65 on the relative
        rule alone; the floor is what stops a 0.2 ever being considered."""
        assert bands([0.95, 0.20])[1] is Band.REJECT

    def test_one_result_is_judged_against_the_floor_alone(self):
        """The edge case: a relative rule over one item is meaningless."""
        assert bands([0.50]) == [Band.ACCEPT]
        assert bands([0.25]) == [Band.REJECT]

    def test_every_result_equally_scored_degenerates_to_accepting_all(self):
        """The edge case, and what bounds it is the floor and the per topic
        budget rather than the band rule."""
        assert bands([0.70, 0.70, 0.70]) == [Band.ACCEPT] * 3
        assert bands([0.20, 0.20, 0.20]) == [Band.REJECT] * 3

    def test_a_missing_score_is_a_rejection_not_a_zero(self):
        """A result the vendor declined to score is not evidence of
        relevance, and treating it as zero would quietly change the best."""
        assert bands([0.90, None]) == [Band.ACCEPT, Band.REJECT]

    def test_a_score_outside_the_expected_range_is_data_not_an_error(self):
        """The edge case. The relative rule still works and the floor still
        applies."""
        assert bands([1.4, 1.35, 0.2]) == [Band.ACCEPT, Band.ACCEPT, Band.REJECT]

    def test_an_empty_set_produces_nothing(self):
        assert bands([]) == []


# --------------------------------------------------------------- case 3


class TestCase3Deduplication:
    """MR-AC-6. The same page, however it was spelled, is one key."""

    @pytest.mark.parametrize(
        ("left", "right"),
        [
            ("https://example.com/a/b", "https://example.com/a/b/"),
            ("https://example.com/a/b", "https://www.example.com/a/b"),
            ("https://example.com/a/b", "HTTPS://Example.COM/a/b"),
            ("https://example.com/a/b", "https://example.com/a/b#section"),
            ("https://example.com/a/b", "https://example.com/a/b?utm_source=newsletter"),
            ("https://example.com/a?x=1&y=2", "https://example.com/a?y=2&x=1"),
        ],
    )
    def test_variants_of_the_same_page_share_a_key(self, left, right):
        assert canonical_url(left) == canonical_url(right)

    @pytest.mark.parametrize(
        ("left", "right"),
        [
            ("https://example.com/a", "https://example.com/b"),
            ("https://example.com/post?id=1", "https://example.com/post?id=2"),
            ("https://example.com/a", "https://other.com/a"),
        ],
    )
    def test_different_pages_keep_different_keys(self, left, right):
        """Stripping every query parameter would collapse these, which is why
        only the tracking ones are dropped."""
        assert canonical_url(left) != canonical_url(right)


# --------------------------------------------------------------- case 4


class TestCase4DomainArithmetic:
    """ADR 0006 parameter 21. Two items per domain per course."""

    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            ("https://www.example.com/a", "example.com"),
            ("https://Example.com:8443/a", "example.com"),
            ("https://blog.example.com/a", "blog.example.com"),
            ("https://user@example.com/a", "example.com"),
        ],
    )
    def test_the_domain_is_the_host(self, url, expected):
        assert domain_of(url) == expected

    def test_a_subdomain_counts_separately(self):
        """Deliberately not a public suffix lookup: a dependency for a cap of
        two is worse than a subdomain counting on its own."""
        assert domain_of("https://blog.example.com/a") != domain_of("https://example.com/a")

    @pytest.mark.parametrize(
        ("already", "capped"),
        [(0, False), (1, False), (2, True), (3, True)],
    )
    def test_the_cap_bites_at_two(self, already, capped):
        cap = Settings(_env_file=None).domain_cap_per_course

        assert (already >= cap) is capped

    def test_the_cap_emptying_a_topic_is_a_legal_outcome(self):
        """MR-AC-6. Reported empty rather than filled with a duplicate."""
        counts = {"example.com": 2}
        candidates = ["https://example.com/one", "https://example.com/two"]

        accepted = [url for url in candidates if counts.get(domain_of(url), 0) < 2]

        assert accepted == []


# --------------------------------------------------------------- case 5


class TestCase5BudgetArithmetic:
    """ADR 0006 parameter 18. Four caps, each at and past its boundary."""

    @pytest.fixture
    def settings(self) -> Settings:
        return Settings(_env_file=None)

    def test_the_four_caps_are_the_documented_values(self, settings):
        """Judgements changed from 10 to 30 in Phase 5 (ADR 0024 decision 6,
        SF-AC-5), shared by Exa and the Octen fallback."""
        assert settings.research_searches_per_topic == 2
        assert settings.research_searches_per_course == 20
        assert settings.research_retrievals_per_course == 40
        assert settings.research_judgements_per_course == 30

    @pytest.mark.parametrize(
        ("used", "cap", "exhausted"),
        [(19, 20, False), (20, 20, True), (21, 20, True)],
    )
    def test_a_cap_is_reached_at_or_past(self, used, cap, exhausted):
        assert (used >= cap) is exhausted

    def test_the_caps_are_counted_separately(self, settings):
        """They fail differently: searches bound the vendor bill, retrievals
        bound time, escalated judgements bound model spend. One combined
        counter would hide which one ran out."""
        from wiser.models import ResearchUsage

        usage = ResearchUsage()
        usage.searches = settings.research_searches_per_course

        assert usage.searches >= settings.research_searches_per_course
        assert usage.retrievals < settings.research_retrievals_per_course
        assert usage.judgements < settings.research_judgements_per_course


class TestExtractCap:
    """ADR 0006 parameter 22, and the edge case about a truncated source."""

    def test_short_text_is_untouched_and_unflagged(self):
        text, truncated = truncate_extract("a short page", limit=100)

        assert text == "a short page"
        assert truncated is False

    def test_long_text_is_cut_and_flagged(self):
        """Phase 3 must know it is working from a partial source, so the flag
        travels with the row rather than being inferred from the length."""
        text, truncated = truncate_extract("x" * 500, limit=100)

        assert len(text) == 100
        assert truncated is True

    def test_text_exactly_at_the_cap_is_not_flagged(self):
        text, truncated = truncate_extract("x" * 100, limit=100)

        assert len(text) == 100
        assert truncated is False


class TestQueryConstruction:
    """M2 and ADR 0009's open question 4: templated, free and deterministic."""

    def test_the_query_carries_topic_concept_level_and_goal(self):
        query = build_query(
            concept="Postgres", topic="advisory locks", level="beginner", goal="ship safely"
        )

        assert "advisory locks" in query
        assert "Postgres" in query
        assert "beginner" in query
        assert "ship safely" in query

    def test_the_same_inputs_give_the_same_query(self):
        first = build_query(concept="a", topic="b", level="c", goal="d")
        second = build_query(concept="a", topic="b", level="c", goal="d")

        assert first == second

    def test_a_topic_that_already_names_the_concept_does_not_repeat_it(self):
        query = build_query(
            concept="advisory locks", topic="Postgres advisory locks", level="x", goal="y"
        )

        assert query.count("advisory locks") == 1

    def test_the_query_is_bounded(self):
        query = build_query(concept="c" * 300, topic="t" * 300, level="l" * 100, goal="g" * 300)

        assert len(query) <= 200
