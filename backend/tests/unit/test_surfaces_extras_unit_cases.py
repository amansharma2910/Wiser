"""Phase 5 Should and Could items: unit and contract cases.

Dashboard C1 (the course log parser and the contained read), dashboard S3's
read-only overlay, slot-picker C1 (the pure rules for the least busy day) and
slot-picker C2 (the Composio calendar list, several calendars per query, and
per-calendar errors), with no database and no network.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest

from wiser.calendar.base import BusyBlock, CalendarConnection, CalendarError
from wiser.calendar.composio import (
    FREE_BUSY_TOOL,
    LIST_CALENDARS_TOOL,
    ComposioCalendarAdapter,
    calendar_errors,
    calendar_list,
)
from wiser.planner.files import CourseFiles
from wiser.session.entries import log_entries, upsert
from wiser.session.slots import (
    ScheduleView,
    busy_minutes,
    coming_week_capacity,
    least_busy_day,
    next_study_day,
)

UTCZ = ZoneInfo("UTC")
CONNECTION = CalendarConnection(account_id="ca_123", user_id="wiser-learner")


def block(day: date, start: int, end: int) -> BusyBlock:
    return BusyBlock(
        datetime.combine(day, time(start), tzinfo=UTC), datetime.combine(day, time(end), tzinfo=UTC)
    )


# ------------------------------------------------------------ dashboard C1


class TestCourseLog:
    COURSE = (
        "# Postgres\n\n## Topics\n\n### 1. Locks\n\n"
        "## Update log\n\n- **2026-11-20**: Course approved.\n- **2026-11-21**: Shortened.\n"
    )

    def test_entries_come_back_in_file_order_with_their_sections(self):
        content = upsert(self.COURSE, kind="session", key="1", body="### Session 1\nDone.")
        content = upsert(content, kind="replan", key="7", body="### Re-plan applied")
        content = upsert(
            content, kind="reported", key="w1", body="- told", section="## Reported to the learner"
        )
        entries = log_entries(content)
        assert [(e["kind"], e["key"]) for e in entries] == [
            ("update", "2026-11-20"),
            ("update", "2026-11-21"),
            ("session", "1"),
            ("replan", "7"),
            ("reported", "w1"),
        ]
        assert entries[2]["section"] == "Sessions"
        assert entries[4]["section"] == "Reported to the learner"
        assert entries[0]["body"] == "Course approved."

    def test_a_file_with_no_log_gives_nothing(self):
        assert log_entries("# Postgres\n\n## Topics\n") == []

    def test_only_files_inside_the_directory_are_read(self, tmp_path):
        root = tmp_path / "courses"
        files = CourseFiles(root)
        inside = files.write("postgres", self.COURSE)
        outside = tmp_path / "secret.md"
        outside.write_text("not yours", encoding="utf-8")
        assert files.read_contained(inside) == self.COURSE
        assert files.read_contained(outside) is None
        assert files.read_contained(root / "postgres" / ".." / ".." / "secret.md") is None
        assert files.read_contained(root / "missing" / "course.md") is None


# ------------------------------------------------------------ dashboard S3


class TestScheduleView:
    def test_the_overlay_never_writes_the_base(self):
        base = SimpleNamespace(
            checkin_window_start=time(18),
            checkin_fixed_slot=time(19),
            composio_user_id="u",
            tz=UTCZ,
        )
        view = ScheduleView(base, {"checkin_fixed_slot": time(20), "timezone": "Europe/Berlin"})
        assert view.checkin_fixed_slot == time(20)
        assert view.checkin_window_start == time(18)
        assert view.tz == ZoneInfo("Europe/Berlin")
        assert base.checkin_fixed_slot == time(19)
        assert ScheduleView(base, {}).tz == UTCZ


# ------------------------------------------------------------ slot-picker C1


class TestLeastBusyDay:
    MONDAY = date(2026, 11, 23)

    def test_busy_minutes_count_overlaps_once_and_clip_to_the_window(self):
        busy = [block(self.MONDAY, 17, 19), block(self.MONDAY, 18, 20)]
        assert (
            busy_minutes(self.MONDAY, busy, window_start=time(18), window_end=time(21), tz=UTCZ)
            == 120
        )

    def test_the_least_busy_day_with_a_fit_wins_and_the_earliest_on_a_tie(self):
        tue, wed = self.MONDAY + timedelta(1), self.MONDAY + timedelta(2)
        busy = [block(self.MONDAY, 18, 20), block(tue, 18, 19)]
        args = {"window_start": time(18), "window_end": time(21), "minutes": 30, "tz": UTCZ}
        assert least_busy_day([self.MONDAY, tue, wed], busy, **args) == wed
        assert least_busy_day([self.MONDAY, tue], busy, **args) == tue
        assert least_busy_day([wed, wed + timedelta(1)], [], **args) == wed

    def test_a_day_with_no_fit_is_never_chosen(self):
        full = [block(self.MONDAY, 18, 21)]
        args = {"window_start": time(18), "window_end": time(21), "minutes": 30, "tz": UTCZ}
        assert least_busy_day([self.MONDAY], full, **args) is None

    def test_deferring_keeps_the_coming_week_s_check_ins_in_mid_week(self):
        """Five a week, studied Monday and Tuesday: Wednesday or Thursday both
        still hold five check-ins in the seven days from Wednesday."""
        delivered = [self.MONDAY - timedelta(days=d) for d in (4, 3)] + [
            self.MONDAY,
            self.MONDAY + timedelta(1),
        ]
        first = next_study_day(self.MONDAY + timedelta(1), delivered, 5)
        assert first == self.MONDAY + timedelta(2)
        target = coming_week_capacity(first, first, delivered, 5)
        assert coming_week_capacity(first + timedelta(1), first, delivered, 5) == target

    def test_a_course_studied_every_day_can_never_defer(self):
        delivered = [self.MONDAY - timedelta(days=d) for d in range(1, 7)]
        first = next_study_day(self.MONDAY - timedelta(1), delivered, 7)
        target = coming_week_capacity(first, first, delivered, 7)
        assert coming_week_capacity(first + timedelta(1), first, delivered, 7) < target


# ------------------------------------------------------------ slot-picker C2


def adapter(handler) -> ComposioCalendarAdapter:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return ComposioCalendarAdapter(
        "composio-key", auth_config_id="ac_1", base_url="https://composio.test", client=client
    )


def free_busy(calendars: dict) -> dict:
    return {"successful": True, "data": json.dumps({"kind": "calendar#freeBusy",
                                                    "calendars": calendars})}  # fmt: skip


class TestCalendarChoiceContract:
    START = datetime(2026, 11, 26, 18, tzinfo=UTC)
    END = datetime(2026, 11, 26, 21, tzinfo=UTC)

    async def test_every_chosen_calendar_is_queried_in_one_call(self):
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return httpx.Response(
                200,
                json=free_busy(
                    {
                        "primary": {"busy": [{"start": "2026-11-26T18:00:00Z",
                                              "end": "2026-11-26T19:00:00Z"}]},
                        "team@example.com": {"busy": [{"start": "2026-11-26T20:00:00Z",
                                                       "end": "2026-11-26T20:30:00Z"}]},
                    }
                ),
            )  # fmt: skip

        blocks = await adapter(handler).busy(
            connection=CONNECTION,
            start=self.START,
            end=self.END,
            calendars=("primary", "team@example.com"),
        )
        assert len(seen) == 1
        assert seen[0]["arguments"]["items"] == [{"id": "primary"}, {"id": "team@example.com"}]
        assert [(b.start.hour, b.end.minute) for b in blocks] == [(18, 0), (20, 30)]

    async def test_a_calendar_google_cannot_read_is_tolerated_but_all_failing_is_an_error(self):
        some = {
            "primary": {"busy": []},
            "gone@example.com": {"errors": [{"domain": "global", "reason": "notFound"}]},
        }
        assert calendar_errors(json.dumps({"calendars": some})) == (2, 1)
        blocks = await adapter(lambda r: httpx.Response(200, json=free_busy(some))).busy(
            connection=CONNECTION, start=self.START, end=self.END,
            calendars=("primary", "gone@example.com"),
        )  # fmt: skip
        assert blocks == []
        none = {"gone@example.com": {"errors": [{"domain": "global", "reason": "notFound"}]}}
        with pytest.raises(CalendarError):
            await adapter(lambda r: httpx.Response(200, json=free_busy(none))).busy(
                connection=CONNECTION, start=self.START, end=self.END,
                calendars=("gone@example.com",),
            )  # fmt: skip

    async def test_calendars_are_listed_across_pages_primary_first(self):
        pages = [
            {"items": [{"id": "team@example.com", "summary": "Team"}], "nextPageToken": "p2"},
            {"items": [{"id": "me@example.com", "summary": "Me", "primary": True},
                       {"id": "x@example.com"}]},
        ]  # fmt: skip
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            seen.append((request.url.path, body["arguments"]))
            return httpx.Response(
                200, json={"successful": True, "data": json.dumps(pages[len(seen) - 1])}
            )

        found = await adapter(handler).calendars(connection=CONNECTION)
        assert [(c.id, c.name, c.primary) for c in found] == [
            ("me@example.com", "Me", True),
            ("team@example.com", "Team", False),
            ("x@example.com", "Untitled calendar", False),
        ]
        assert seen[0][0] == f"/api/v3.1/tools/execute/{LIST_CALENDARS_TOOL}"
        assert seen[0][1]["min_access_role"] == "freeBusyReader"
        assert "page_token" not in seen[0][1] and seen[1][1]["page_token"] == "p2"

    def test_the_list_parser_accepts_data_as_an_object(self):
        found, token = calendar_list({"items": [{"id": "primary", "primary": True}]})
        assert [c.id for c in found] == ["primary"] and token is None

    async def test_the_recorder_replaces_chosen_calendar_ids(self):
        def handler(request: httpx.Request) -> httpx.Response:
            body = free_busy({"team@example.com": {"busy": []}, "primary": {"busy": []}})
            body["data"] = json.loads(body["data"])
            return httpx.Response(200, json=body)

        raw = await adapter(handler).raw_free_busy(
            connection=CONNECTION, start=self.START, end=self.END,
            calendars=("primary", "team@example.com"),
        )  # fmt: skip
        text = json.dumps(raw)
        assert "team@example.com" not in text and "calendar-1" in text
        assert FREE_BUSY_TOOL  # the recorder uses the same tool as the picker
