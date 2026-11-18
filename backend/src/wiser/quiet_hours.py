"""Quiet hours arithmetic.

M12 holds outbound messages whose send time falls inside the quiet window and
releases them when the window ends. The window is evaluated in the configured
local timezone, so it follows the wall clock across a DST transition rather
than drifting, which is the edge case listed in QA section 12.4.

Nothing here touches the database or the clock. It is pure arithmetic so that
the midnight-spanning cases are cheap to test (automated test case 1).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class QuietHours:
    """A daily local-time window during which nothing is sent."""

    start: time
    end: time
    timezone: ZoneInfo

    @property
    def enabled(self) -> bool:
        """A zero length window disables the feature."""
        return self.start != self.end

    def to_local(self, moment: datetime) -> datetime:
        if moment.tzinfo is None:
            raise ValueError("quiet hours require a timezone aware instant")
        return moment.astimezone(self.timezone)

    def is_quiet(self, moment: datetime) -> bool:
        """True when the instant falls inside the window."""
        if not self.enabled:
            return False
        local = self.to_local(moment).time()
        if self.start < self.end:
            return self.start <= local < self.end
        # The window spans midnight, for example 22:00 to 08:00.
        return local >= self.start or local < self.end

    def window_end(self, moment: datetime) -> datetime:
        """The UTC instant at which the window containing ``moment`` ends.

        Returns ``moment`` unchanged when the instant is not inside a window,
        so callers can use the result as a send time without branching.
        """
        if not self.is_quiet(moment):
            return moment.astimezone(UTC)
        local = self.to_local(moment)
        if self.start < self.end:
            end_date = local.date()
        elif local.time() >= self.start:
            # Still on the evening side of midnight, so the window ends tomorrow.
            end_date = local.date() + timedelta(days=1)
        else:
            end_date = local.date()
        end_local = datetime.combine(end_date, self.end, tzinfo=self.timezone)
        return end_local.astimezone(UTC)

    def release_time(
        self, moment: datetime, held_index: int, release_rate_seconds: int
    ) -> datetime:
        """When a message queued at ``moment`` should be sent.

        Outside the window this is ``moment`` itself. Inside it, the message is
        held until the window ends and then paced: the nth message already
        waiting for the same window goes out ``n * release_rate`` later. This
        is what AC-17 asserts, and computing it at queue time rather than at
        send time means the pacing survives a restart.
        """
        if not self.is_quiet(moment):
            return moment.astimezone(UTC)
        return self.window_end(moment) + timedelta(seconds=held_index * release_rate_seconds)
