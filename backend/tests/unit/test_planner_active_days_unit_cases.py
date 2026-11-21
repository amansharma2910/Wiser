"""Course-planner v2, unit test cases 1 to 5: active days per week.

Numbering follows QA section 12.3 of
docs/plans/implementation_plan_course-planner_2.md. Pure functions only, no
I/O.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest

from wiser.planner import copy as say
from wiser.planner.markdown import render_course_markdown
from wiser.planner.state import (
    accept_active_days,
    calendar_days,
    daily_minutes,
    end_date,
    length_check,
    mentions_days,
    schedule_days,
    study_day_date,
    weeks_of,
)

START = date(2026, 12, 1)


# --------------------------------------------------------------- case 1


class TestCase1ThePrefilter:
    @pytest.mark.parametrize(
        "reply",
        [
            "weekdays only",
            "Weekends",
            "no days off",
            "a day off on Sundays",
            "every day",
            "daily",
            "3 days a week",
            "4 days per week",
            "twice, so 2 times a week",
            "I have a week to learn this",
        ],
    )
    def test_a_reply_mentioning_days_goes_to_the_model(self, reply):
        """CP-AC-18. Generous on purpose: a false match costs one call."""
        assert mentions_days(reply)

    @pytest.mark.parametrize(
        "reply",
        ["beginner", "ship a feature at work", "dailies", "weekly standups", "20", "most days"],
    )
    def test_an_ordinary_short_reply_does_not(self, reply):
        """CP-AC-21. Word boundaries, so "dailies" is not "daily"."""
        assert not mentions_days(reply)


# --------------------------------------------------------------- case 2


class TestCase2WeeklyTotals:
    @pytest.mark.parametrize(
        ("minutes", "per_week", "days", "expected"),
        [
            (300, True, 5, 60),
            (300, True, 7, 43),
            (300, True, 0, 43),
            (150, True, 4, 38),
            (60, False, 5, 60),
            (1200, True, 1, 1200),
        ],
    )
    def test_a_weekly_figure_is_spread_over_the_days_studied(
        self, minutes, per_week, days, expected
    ):
        """CP-AC-22. Halves round up; 0 days means not stated, so 7."""
        assert daily_minutes(minutes, per_week=per_week, active_days=days) == expected


# --------------------------------------------------------------- case 3


class TestCase3CalendarLength:
    @pytest.mark.parametrize(
        ("study", "active", "expected"),
        [(14, 7, 14), (14, 5, 20), (14, 1, 98), (16, 5, 23), (15, 3, 35), (14, 0, 14)],
    )
    def test_calendar_length_from_study_days(self, study, active, expected):
        """CP-AC-23. M19's formula, and 7 for anything out of range."""
        assert calendar_days(study, active) == expected

    def test_the_end_date_at_five_days_a_week(self):
        """v2 success criterion 2: an end date 19 days after the start."""
        assert end_date(START, calendar_days(14, 5)) == date(2026, 12, 20)

    @pytest.mark.parametrize("study", [1, 7, 14, 21, 40])
    def test_seven_days_a_week_is_v1_exactly(self, study):
        """CP-AC-23 characterisation: v1 used the estimate as calendar days."""
        assert calendar_days(study, 7) == study
        assert end_date(START, calendar_days(study, 7)) == end_date(START, study)

    @pytest.mark.parametrize(("study", "active", "warns"), [(16, 5, True), (16, 7, False)])
    def test_the_warning_measures_calendar_time(self, study, active, warns):
        """CP-AC-24."""
        check = length_check(calendar_days(study, active), threshold_days=21)
        assert check.over_threshold is warns
        assert check.estimated_weeks == weeks_of(calendar_days(study, active))


# --------------------------------------------------------------- case 4


class TestCase4DisplayDates:
    def test_seven_days_a_week_shows_each_index_as_that_day(self):
        days = schedule_days(3, 14)
        shown = [study_day_date(START, d, study_days=14, active_days=7) for d in days]
        assert [(d - START).days + 1 for d in shown] == days

    def test_five_days_a_week_spreads_across_the_calendar(self):
        """CP-AC-25. Indexes stay within the estimate, dates span 20 days."""
        assert study_day_date(START, 1, study_days=14, active_days=5) == START
        last = study_day_date(START, 14, study_days=14, active_days=5)
        assert last <= end_date(START, calendar_days(14, 5))
        assert (last - START).days == 18

    def test_the_syllabus_states_active_days_and_dates(self):
        body = say.syllabus(
            concept="Postgres",
            days=14,
            active_days=5,
            start=START,
            minutes_per_day=60,
            overview="Overview.",
            topics=[{"position": 1, "title": "Locks", "scheduled_day": 1, "subtopics": []}],
            notes={},
            reading={},
            unsourced=[],
            closing="",
            version=1,
        )
        assert "3 weeks, 14 study days, 5 days a week, about 60 minutes a day." in body
        assert f"1. Locks (study day 1, {START.isoformat()})" in body

    def test_the_markdown_states_active_days_and_dates(self):
        content = render_course_markdown(
            concept="Postgres",
            level="beginner",
            goal="ship",
            minutes_per_day=60,
            start=START,
            end=end_date(START, calendar_days(14, 5)),
            estimated_days=14,
            active_days=5,
            syllabus_version=1,
            overview="Overview.",
            sequencing_rationale="Order.",
            topics=[{"position": 1, "title": "Locks", "scheduled_day": 1}],
            reading={},
            unsourced=[],
            oversize=None,
            log=[],
            closing="",
            now=datetime(2026, 11, 30),
        )
        assert "- Time per day: 60 minutes, 5 days a week" in content
        assert "(14 study days over 20 days)" in content
        assert f"Starts on study day 1 ({START.isoformat()})." in content


# --------------------------------------------------------------- case 5


class TestCase5Sentinels:
    @pytest.mark.parametrize(
        ("days", "expected"), [(0, None), (8, None), (-1, None), (1, 1), (7, 7)]
    )
    def test_only_one_to_seven_is_a_stated_count(self, days, expected):
        """CP-AC-19. 0 is not stated; 8 is ignored rather than asked about."""
        assert accept_active_days(days) == expected
