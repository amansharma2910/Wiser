"""The nudge policy: pure decisions, chosen by configuration.

ADR 0018 decision 1 and nudge-policy M6. A policy answers three questions
about one stall and nothing else: when is a given nudge due, is it still
deliverable at the moment it fires, and when does the course pause. It reads
no state, sends nothing and calls no model, so a second policy is a class and
a registration, and Phase 6 can compare policies against the ``nudges`` log
without touching the agent.

Each policy owns its templates, one per firmness level (M7). The model line
is added by the owner, never by the policy.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import ClassVar, Protocol
from zoneinfo import ZoneInfo

from wiser.quiet_hours import QuietHours


class UnknownPolicyError(ValueError):
    """An unknown policy ID refuses startup (NP-AC-10). A typo must never
    silently disable nudges."""


@dataclass(frozen=True)
class Due:
    """When a nudge is due. ``at`` is set for a fixed time; None means take a
    slot picker slot on ``day`` (ADR 0006 parameter 39)."""

    level: int
    day: date
    at: datetime | None


class NudgePolicy(Protocol):
    policy_id: str
    levels: int

    def due(
        self, level: int, *, anchor_at: datetime, tz: ZoneInfo, first_delay: timedelta
    ) -> Due: ...

    def deliverable(
        self, level: int, *, at: datetime, anchor_at: datetime, tz: ZoneInfo, quiet: QuietHours
    ) -> bool: ...

    def pause_at(self, *, anchor_at: datetime, tz: ZoneInfo) -> datetime: ...

    def render(self, level: int, *, session_index: int, topic: str, line: str | None) -> str: ...


def anchor_day(anchor_at: datetime, tz: ZoneInfo) -> date:
    return anchor_at.astimezone(tz).date()


def local_midnight(day: date, tz: ZoneInfo) -> datetime:
    """The start of a local day. Built from the local date, so a daylight
    saving change inside the stall moves nothing (NP-AC-14)."""
    return datetime.combine(day, time(0, 0), tzinfo=tz)


class EscalatingDaily:
    """``escalating-daily-v1``, ADR 0006 parameter 40. One nudge a day for
    three local days at rising firmness, then a ``missed`` pause at the end
    of day 3."""

    policy_id = "escalating-daily-v1"
    levels = 3

    TEMPLATES: ClassVar[dict[int, str]] = {
        1: "Session {session}, {topic}, is still waiting for you whenever you have a moment.",
        2: (
            "Session {session}, {topic}, has been waiting since yesterday. "
            "Even ten minutes on it today keeps the course moving."
        ),
        3: (
            "Session {session}, {topic}, has waited three days. If it is not picked up today, "
            "the course will pause at the end of the day. Reply ready, or /skip to move on."
        ),
    }

    def due(self, level: int, *, anchor_at: datetime, tz: ZoneInfo, first_delay: timedelta) -> Due:
        day = anchor_day(anchor_at, tz) + timedelta(days=level - 1)
        if level == 1:
            return Due(level=1, day=day, at=anchor_at + first_delay)
        return Due(level=level, day=day, at=None)

    def deliverable(
        self, level: int, *, at: datetime, anchor_at: datetime, tz: ZoneInfo, quiet: QuietHours
    ) -> bool:
        """A nudge lands on its own local day and outside quiet hours, or not
        at all (M3). The outbox only holds, so the drop is decided here."""
        day = anchor_day(anchor_at, tz) + timedelta(days=level - 1)
        return at.astimezone(tz).date() == day and not quiet.is_quiet(at)

    def pause_at(self, *, anchor_at: datetime, tz: ZoneInfo) -> datetime:
        return local_midnight(anchor_day(anchor_at, tz) + timedelta(days=self.levels), tz)

    def render(self, level: int, *, session_index: int, topic: str, line: str | None) -> str:
        body = self.TEMPLATES[level].format(session=session_index, topic=topic or "today's topic")
        return f"{body}\n\n{line.strip()}" if line and line.strip() else body


_POLICIES: dict[str, NudgePolicy] = {EscalatingDaily.policy_id: EscalatingDaily()}


def register(policy: NudgePolicy) -> None:
    """A second policy is a registration and a configuration value (M6)."""
    _POLICIES[policy.policy_id] = policy


def get_policy(policy_id: str) -> NudgePolicy:
    try:
        return _POLICIES[policy_id]
    except KeyError:
        known = ", ".join(sorted(_POLICIES))
        raise UnknownPolicyError(
            f"unknown nudge policy {policy_id!r}; known policies are {known}. "
            "Check WISER_NUDGE_POLICY_ID."
        ) from None
