"""Phase 4 unit cases: the nudge policy, the re-plan rules and the router's
verify gate. Pure functions, no I/O.

Numbering follows the QA sections of docs/plans/implementation_plan_nudge-policy_1.md
(12.3 cases 1 to 4) and docs/plans/implementation_plan_weekly-replan_2.md
(12.3 cases 1 to 3).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from wiser.nudge.policy import (
    EscalatingDaily,
    UnknownPolicyError,
    get_policy,
    register,
)
from wiser.quiet_hours import QuietHours
from wiser.replan import rules
from wiser.worker.handler import verify_gate

UTC_TZ = ZoneInfo("UTC")
LONDON = ZoneInfo("Europe/London")
KOLKATA = ZoneInfo("Asia/Kolkata")
OFF = QuietHours(start=time(0, 0), end=time(0, 0), timezone=UTC_TZ)
DELAY = timedelta(hours=2)


# --------------------------------------------------------- case 1, NP-AC-1


class TestEscalatingDaily:
    policy = EscalatingDaily()

    def test_nudge_one_is_the_first_delay_after_the_anchor(self):
        anchor = datetime(2026, 11, 19, 19, 0, tzinfo=UTC)
        due = self.policy.due(1, anchor_at=anchor, tz=UTC_TZ, first_delay=DELAY)
        assert due.at == datetime(2026, 11, 19, 21, 0, tzinfo=UTC)
        assert due.day == date(2026, 11, 19)

    def test_nudges_two_and_three_take_a_slot_on_their_own_day(self):
        anchor = datetime(2026, 11, 19, 19, 0, tzinfo=UTC)
        two = self.policy.due(2, anchor_at=anchor, tz=UTC_TZ, first_delay=DELAY)
        three = self.policy.due(3, anchor_at=anchor, tz=UTC_TZ, first_delay=DELAY)
        assert (two.day, two.at) == (date(2026, 11, 20), None)
        assert (three.day, three.at) == (date(2026, 11, 21), None)

    def test_the_pause_is_local_midnight_after_day_three(self):
        anchor = datetime(2026, 11, 19, 19, 0, tzinfo=UTC)
        assert self.policy.pause_at(anchor_at=anchor, tz=UTC_TZ) == datetime(
            2026, 11, 22, 0, 0, tzinfo=UTC_TZ
        )

    def test_three_levels_rising_in_firmness(self):
        bodies = [
            self.policy.render(n, session_index=4, topic="Backprop", line=None) for n in (1, 2, 3)
        ]
        assert all("Session 4" in body and "Backprop" in body for body in bodies)
        assert "pause" in bodies[2] and "pause" not in bodies[0]

    def test_a_model_line_is_appended_and_an_empty_one_is_not(self):
        with_line = self.policy.render(1, session_index=1, topic="T", line="Gradients wait.")
        assert with_line.endswith("Gradients wait.")
        assert self.policy.render(1, session_index=1, topic="T", line="  ") == (
            self.policy.render(1, session_index=1, topic="T", line=None)
        )


# --------------------------------------------------- case 1, NP-AC-6, NP-AC-7


class TestDeliverable:
    policy = EscalatingDaily()
    quiet = QuietHours(start=time(22, 0), end=time(8, 0), timezone=UTC_TZ)

    def test_a_nudge_inside_quiet_hours_is_not_deliverable(self):
        anchor = datetime(2026, 11, 19, 20, 30, tzinfo=UTC)
        at = anchor + DELAY  # 22:30
        assert not self.policy.deliverable(1, at=at, anchor_at=anchor, tz=UTC_TZ, quiet=self.quiet)

    def test_a_nudge_on_the_wrong_local_day_is_not_deliverable(self):
        anchor = datetime(2026, 11, 19, 23, 0, tzinfo=UTC)
        at = anchor + DELAY  # 01:00 the next day
        assert not self.policy.deliverable(1, at=at, anchor_at=anchor, tz=UTC_TZ, quiet=OFF)

    def test_a_nudge_on_its_day_outside_quiet_hours_is_deliverable(self):
        anchor = datetime(2026, 11, 19, 19, 0, tzinfo=UTC)
        assert self.policy.deliverable(
            1, at=anchor + DELAY, anchor_at=anchor, tz=UTC_TZ, quiet=self.quiet
        )
        assert self.policy.deliverable(
            2,
            at=datetime(2026, 11, 20, 19, 0, tzinfo=UTC),
            anchor_at=anchor,
            tz=UTC_TZ,
            quiet=self.quiet,
        )


# -------------------------------------------------------- case 2, NP-AC-14


class TestLocalDayBoundaries:
    policy = EscalatingDaily()

    def test_days_follow_the_local_date_across_a_utc_boundary(self):
        # 20:00 UTC is 01:30 the next day in Kolkata.
        anchor = datetime(2026, 11, 19, 20, 0, tzinfo=UTC)
        due = self.policy.due(2, anchor_at=anchor, tz=KOLKATA, first_delay=DELAY)
        assert due.day == date(2026, 11, 21)
        assert self.policy.pause_at(anchor_at=anchor, tz=KOLKATA) == datetime(
            2026, 11, 23, 0, 0, tzinfo=KOLKATA
        )

    @pytest.mark.parametrize(
        "anchor",
        [
            # The clocks go back on 25 October 2026 in London.
            datetime(2026, 10, 24, 18, 0, tzinfo=UTC),
            # The clocks go forward on 29 March 2026.
            datetime(2026, 3, 28, 19, 0, tzinfo=UTC),
        ],
    )
    def test_the_pause_lands_at_local_midnight_across_a_clock_change(self, anchor):
        pause = self.policy.pause_at(anchor_at=anchor, tz=LONDON)
        local = pause.astimezone(LONDON)
        assert (local.hour, local.minute) == (0, 0)
        assert local.date() == anchor.astimezone(LONDON).date() + timedelta(days=3)


# --------------------------------------------------------- case 3, NP-AC-10


class TestRegistry:
    def test_the_default_policy_is_registered(self):
        assert get_policy("escalating-daily-v1").levels == 3

    def test_an_unknown_policy_is_refused_by_name(self):
        with pytest.raises(UnknownPolicyError, match="WISER_NUDGE_POLICY_ID"):
            get_policy("escalating-daly-v1")

    def test_a_second_policy_is_a_registration(self):
        class Gentle(EscalatingDaily):
            policy_id = "gentle-test-v1"
            levels = 1

        register(Gentle())
        assert get_policy("gentle-test-v1").levels == 1


# ---------------------------------------------------------- case 4, P4-AC-2


class TestVerifyGate:
    @pytest.mark.parametrize(
        "text",
        [
            "is the second link any good?",
            "check the first reading for me",
            "what about source number 2",
            "how good is #3",
        ],
    )
    def test_reading_requests_pass_the_gate(self, text):
        assert verify_gate(text)

    @pytest.mark.parametrize("text", ["thanks!", "ok cool", "I will do it tonight"])
    def test_chatter_does_not(self, text):
        assert not verify_gate(text)


# ------------------------------------------------ weekly-replan cases 2 and 3


SPANS = {1: 1, 2: 4, 3: 7, 4: 10}
START = date(2026, 11, 19)
FIRST_END = START + timedelta(days=13)  # 14 study days, every day


def proposal(topics, *, days=14, reinforce=(), explanation="Slower pace for topic 3."):
    return rules.Proposal(
        topics=list(topics),
        reinforce=list(reinforce),
        estimated_days=days,
        explanation=explanation,
    )


def errors_of(p, *, taught_through=5, weak=(2,), first_end=FIRST_END):
    return rules.validate(
        p,
        spans=SPANS,
        taught_through=taught_through,
        weak=list(weak),
        # On schedule: five sessions closed by the end of day 5.
        today=START + timedelta(days=4),
        closed=5,
        active_days=7,
        first_end=first_end,
        max_total_shift_days=3,
    )


class TestValidation:
    """WR-AC-4 and WR-AC-5: every bound, checked in code."""

    def test_a_proposal_within_every_bound_passes(self):
        assert errors_of(proposal([(3, 8), (4, 12)], days=16, reinforce=[2])) == []

    def test_a_taught_topic_cannot_move(self):
        p = proposal([(2, 6), (3, 8), (4, 12)], days=16)
        assert "topic_set_changed" in errors_of(p)

    def test_a_topic_cannot_be_dropped(self):
        assert "topic_set_changed" in errors_of(proposal([(3, 8)], days=14))

    def test_order_is_kept(self):
        assert "topic_order_changed" in errors_of(proposal([(3, 12), (4, 9)], days=14))

    def test_nothing_moves_into_days_already_taught(self):
        assert "moved_into_taught_days" in errors_of(proposal([(3, 5), (4, 10)]))

    def test_no_topic_starts_after_the_end(self):
        assert "topic_after_end" in errors_of(proposal([(3, 8), (4, 15)], days=14))

    def test_only_weak_topics_are_reinforced(self):
        assert "reinforced_topic_not_weak" in errors_of(proposal([(3, 8), (4, 10)], reinforce=[1]))

    def test_the_end_moves_at_most_three_days_in_total(self):
        assert errors_of(proposal([(3, 8), (4, 10)], days=17)) == []
        assert "total_shift_exceeded" in errors_of(proposal([(3, 8), (4, 10)], days=18))

    def test_the_cap_is_a_total_from_the_first_approval(self):
        # After an earlier re-plan moved the course to 16 days, a further
        # two days would end 4 days past the first approval's end.
        assert "total_shift_exceeded" in errors_of(proposal([(3, 9), (4, 12)], days=18))

    def test_an_explanation_is_required(self):
        assert "no_explanation" in errors_of(proposal([(3, 8), (4, 10)], explanation=" "))


class TestSummaryRules:
    now = datetime(2026, 11, 26, 19, 0, tzinfo=UTC)

    def answer(self, topic, band, days_ago, score):
        return rules.Answer(topic, band, Decimal(score), self.now - timedelta(days=days_ago))

    def test_weak_is_the_first_box_or_a_majority_of_misses_this_week(self):
        answers = [
            self.answer(2, "wrong", 1, "0"),
            self.answer(2, "partial", 2, "0.5"),
            self.answer(2, "correct", 3, "1"),
            self.answer(3, "correct", 1, "1"),
            self.answer(3, "wrong", 2, "0"),
            self.answer(4, "wrong", 10, "0"),  # last week: not counted
        ]
        weak = rules.weak_topics(answers, {1}, since=self.now - timedelta(days=7))
        assert weak == [1, 2]

    def test_weekly_averages(self):
        answers = [
            self.answer(1, "correct", 1, "1"),
            self.answer(1, "wrong", 2, "0"),
            self.answer(1, "correct", 9, "1"),
        ]
        since = self.now - timedelta(days=7)
        assert rules.average(answers, start=since, end=self.now) == Decimal("0.5")
        assert rules.average(answers, start=since - timedelta(days=7), end=since) == Decimal("1")
        assert rules.average([], start=since, end=self.now) is None


class TestFittedEnd:
    def test_a_reschedule_from_today_absorbs_a_slip(self):
        """A learner three days behind: day 8 of 14 with 5 sessions done.
        Re-planned to 13 sessions, the 8 left finish on day 15, within the
        3-day cap, where the original start-based date could not move."""
        today = START + timedelta(days=7)
        end = rules.fitted_end(today, 13 - 5, 7)
        assert end == START + timedelta(days=15)
        assert end <= FIRST_END + timedelta(days=3)


# ------------------------------------------------- P4-AC-2, the routing table


class _Owner:
    def __init__(self, *, pending=False, read_list=True, claims=False):
        self.pending, self.read_list, self.claims = pending, read_list, claims

    def context(self, outcome, **kwargs):
        return object()

    async def has_pending(self, ctx):
        return self.pending

    async def has_read_list(self, ctx):
        return self.read_list

    async def claims_pending(self, event, ctx):
        return self.claims


class _Sessions:
    def __init__(self, course, session):
        self._view = (course, session)

    async def view(self, ctx):
        return self._view


async def _route(
    text,
    *,
    step=None,
    pending_request=None,
    end_requested=False,
    proposal=False,
    claims=False,
    read_list=True,
):
    from types import SimpleNamespace

    from wiser.models import LearningStep
    from wiser.worker.handler import Handler

    course = SimpleNamespace(
        pending_request=pending_request,
        end_requested_at=datetime(2026, 11, 24, tzinfo=UTC) if end_requested else None,
    )
    session = SimpleNamespace(step=LearningStep(step)) if step else None
    handler = Handler(
        None,
        _Sessions(course, session),
        nudges=_Owner(),
        replans=_Owner(pending=proposal),
        verifier=_Owner(claims=claims, read_list=read_list),
    )
    event = SimpleNamespace(text=text)
    return await handler._route_live_text(event, text, None, {"replan": None, "verifier": None})


class TestRoutingTable:
    """P4-AC-2: ADR 0017 decision 3, every gate in its fixed order."""

    @pytest.mark.parametrize(
        ("text", "kwargs", "owner"),
        [
            ("yes", {"pending_request": {"kind": "verify_confirm"}, "claims": True}, "verifier"),
            ("yes", {"end_requested": True, "proposal": True}, "session"),
            ("/verify 2", {"proposal": True}, "verifier"),
            ("/approve", {}, "replan"),
            ("/status", {"proposal": True}, "session"),
            ("is the second link any good?", {"step": "question", "proposal": True}, "session"),
            ("looks good", {"step": "grading", "proposal": True}, "session"),
            ("yes", {"step": "checkin", "proposal": True}, "session"),
            ("looks good", {"proposal": True}, "replan"),
            ("is the second link any good?", {"step": "checkin", "proposal": True}, "verifier"),
            ("is the second link any good?", {}, "verifier"),
            ("is the second link any good?", {"read_list": False}, "session"),
            ("thanks!", {}, "session"),
        ],
    )
    async def test_each_message_reaches_the_owner_the_adr_names(self, text, kwargs, owner):
        assert await _route(text, **kwargs) == owner
