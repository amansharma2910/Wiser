"""Assisted live verification against the real Bot API.

What this can and cannot do, stated plainly because the distinction matters.

A bot cannot originate a message from a user to itself. The Bot API has no
such method, by design. So the inbound half of AC-1 cannot be automated with
a token alone: a person has to send the message. What this harness does is
remove everything else that was manual, by watching the database and
asserting the chain automatically once that one human action happens.

It covers, in polling mode:

* The credential is valid and names the bot (getMe).
* AC-1: the message produces an event, a run, and a delivered reply.
* AC-2: replaying that exact update ten times adds no event and no message.
* AC-12, briefly: a timer set through the live loop fires inside the target.

It does not cover manual test 3, which needs a second Telegram account, or
manual test 10, which needs a public HTTPS endpoint. Those stay manual, and
this says so rather than quietly skipping them.

The agent must already be running. This observes; it does not process.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import timedelta

from wiser.channels.base import ChannelAdapter, ChannelError
from wiser.clock import Clock
from wiser.config import Settings, TransportMode
from wiser.db import Database
from wiser.logging import get_logger
from wiser.repository import insert_timer

log = get_logger(__name__)


@dataclass
class Check:
    name: str
    criterion: str
    passed: bool
    detail: str = ""


@dataclass
class VerifyReport:
    checks: list[Check] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(check.passed for check in self.checks)

    def add(self, name: str, criterion: str, passed: bool, detail: str = "") -> Check:
        check = Check(name=name, criterion=criterion, passed=passed, detail=detail)
        self.checks.append(check)
        return check


class LiveVerifier:
    def __init__(
        self,
        db: Database,
        adapter: ChannelAdapter,
        *,
        settings: Settings,
        clock: Clock,
        timeout_seconds: int = 120,
        poll_seconds: float = 2.0,
        timer_timeout_seconds: int = 180,
        check_timer: bool = True,
    ) -> None:
        self._db = db
        self._adapter = adapter
        self._settings = settings
        self._clock = clock
        self._timeout = timeout_seconds
        self._poll = poll_seconds
        # The timer check waits on a scheduler tick, which is a different
        # order of magnitude from waiting on a person, so it gets its own budget.
        self._timer_timeout = timer_timeout_seconds
        self._check_timer = check_timer

    async def _wait_for(self, query: str, *args, timeout: int | None = None):
        """Poll a query until it returns a row, or give up."""
        deadline = asyncio.get_running_loop().time() + (timeout or self._timeout)
        while asyncio.get_running_loop().time() < deadline:
            row = await self._db.fetchrow(query, *args)
            if row is not None:
                return row
            await asyncio.sleep(self._poll)
        return None

    @staticmethod
    async def _say(prompt, text: str) -> None:
        """The prompt may be sync (a person reading a terminal) or async (a test)."""
        result = prompt(text)
        if asyncio.iscoroutine(result):
            await result

    async def run(self, *, prompt=print) -> VerifyReport:
        report = VerifyReport()

        # ---- refuse to verify against a stand-in --------------------------
        # QA section 12.2: a test that passes because the fake adapter behaves
        # differently from the real Bot API is a failed test. This harness
        # exists specifically to exercise the real one, so running it against
        # the fake would be worse than not running it.
        if getattr(self._adapter, "name", "") != "telegram":
            report.add(
                "channel",
                "the real Bot API is in use",
                False,
                f"adapter is '{getattr(self._adapter, 'name', 'unknown')}'. "
                "Set WISER_TELEGRAM_BOT_TOKEN and restart.",
            )
            return report

        # ---- the credential -------------------------------------------
        try:
            identity = await self._adapter.identity()
            report.add(
                "credential",
                "token is valid",
                True,
                f"bot is @{identity.username or identity.id}",
            )
        except ChannelError as exc:
            report.add("credential", "token is valid", False, str(exc))
            return report

        if self._settings.transport_mode != TransportMode.POLLING:
            report.skipped.append(
                "Transport is webhook. This harness drives polling mode only; "
                "run manual test 10 for the webhook path."
            )
        if not self._settings.telegram_allowlist:
            report.add("allowlist", "an allowlisted user is configured", False, "empty allowlist")
            return report

        started_at = self._clock.now()

        # ---- AC-1, inbound half: the one action a bot cannot perform ----
        await self._say(
            prompt,
            f"\n  Send any text message to @{identity.username} from your "
            f"allowlisted account now. Waiting up to {self._timeout} seconds.\n",
        )
        event = await self._wait_for(
            """
            select id, update_id, sender_id, chat_id, text, correlation_id
            from events
            where source = 'telegram' and created_at >= $1
            order by id desc limit 1
            """,
            started_at,
        )
        if event is None:
            report.add("AC-1 inbound", "a message reaches the inbox", False, "no event arrived")
            return report
        report.add(
            "AC-1 inbound",
            "a message reaches the inbox",
            True,
            f"event {event['id']}, update_id {event['update_id']}",
        )

        in_allowlist = event["sender_id"] in self._settings.telegram_allowlist
        report.add(
            "AC-1 sender",
            "the sender is the allowlisted user",
            in_allowlist,
            f"sender_id {event['sender_id']}",
        )

        # ---- AC-1, the rest of the chain -------------------------------
        run_row = await self._wait_for(
            "select id, status, events_processed from runs where started_at >= $1 "
            "and status = 'completed' order by started_at desc limit 1",
            started_at,
        )
        report.add(
            "AC-1 run",
            "a run is logged",
            run_row is not None,
            f"run {run_row['id']}" if run_row else "no completed run",
        )

        sent = await self._wait_for(
            "select id, status, provider_message_id, attempts from outbox "
            "where created_at >= $1 and status = 'sent' order by id desc limit 1",
            started_at,
        )
        report.add(
            "AC-1 reply",
            "a reply is delivered over the real Bot API",
            sent is not None,
            f"message_id {sent['provider_message_id']}" if sent else "nothing was sent",
        )
        if sent is None:
            return report

        # ---- AC-2: replay the real update, ten times -------------------
        before_events = await self._db.fetchval("select count(*) from events")
        before_outbox = await self._db.fetchval("select count(*) from outbox")
        raw = await self._db.fetchval("select payload from events where id = $1", event["id"])
        from wiser.ingest import Ingestor
        from wiser.models import Transport
        from wiser.telemetry.base import NullTelemetry

        ingestor = Ingestor(
            self._db, settings=self._settings, clock=self._clock, telemetry=NullTelemetry()
        )
        update = self._adapter.normalise(raw)
        outcomes = []
        for _ in range(10):
            result = await ingestor.ingest_committed(update, transport=Transport.POLLING)
            outcomes.append(str(result.outcome))

        await asyncio.sleep(self._settings.debounce_seconds + 3)
        after_events = await self._db.fetchval("select count(*) from events")
        after_outbox = await self._db.fetchval("select count(*) from outbox")
        report.add(
            "AC-2",
            "ten replays add no event and no message",
            after_events == before_events and after_outbox == before_outbox,
            f"events {before_events} to {after_events}, outbox {before_outbox} to {after_outbox}, "
            f"outcomes {outcomes.count('duplicate')} duplicate",
        )

        # ---- AC-12, briefly: a live timer fires inside the target ------
        if not self._check_timer:
            return self._close(report)

        due_at = self._clock.now() + timedelta(seconds=20)
        async with self._db.transaction() as conn:
            timer_id = await insert_timer(
                conn,
                kind="soak",
                due_at=due_at,
                payload={"verify": True},
                correlation_id="verify-live",
                now=self._clock.now(),
            )
        fired = await self._wait_for(
            "select fired_at, due_at from timers where id = $1 and status = 'fired'",
            timer_id,
            timeout=self._timer_timeout,
        )
        if fired is None:
            report.add("AC-12", "a live timer fires", False, "the timer never fired")
        else:
            lateness = (fired["fired_at"] - fired["due_at"]).total_seconds()
            report.add(
                "AC-12",
                "a live timer fires inside 5 minutes",
                0 <= lateness < 300,
                f"lateness {lateness:.1f}s",
            )

        return self._close(report)

    @staticmethod
    def _close(report: VerifyReport) -> VerifyReport:
        """What this harness deliberately does not cover, said out loud."""
        report.skipped.append(
            "Manual test 3 (a non-allowlisted sender) needs a second Telegram account."
        )
        report.skipped.append("Manual test 10 (the webhook drain) needs a public HTTPS endpoint.")
        report.skipped.append(
            "Manual test 5 (the 24 hour soak) is a standing production assertion. "
            "Use: wiser seed-timers --count 50 --hours 24, then wiser timer-report."
        )
        return report


def render(report: VerifyReport, out=print) -> None:
    out("")
    for check in report.checks:
        mark = "PASS" if check.passed else "FAIL"
        out(f"  [{mark}] {check.name}: {check.criterion}")
        if check.detail:
            out(f"         {check.detail}")
    if report.skipped:
        out("\n  Not covered here:")
        for note in report.skipped:
            out(f"    - {note}")
    out("")
    out("  RESULT: " + ("all checks passed" if report.passed else "at least one check failed"))
    out("")
