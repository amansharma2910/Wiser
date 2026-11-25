"""The material verifier: grading a read-list source on request.

ADR 0020 and material-verifier v1. The learner asks with ``/verify <n>``, or
in plain words, which a classifier reads and Wiser confirms before anything
is graded (M2). Three properties, each held by a criterion:

**Graded only on fetched content** (M4, MV-AC-4). The stored extract is
graded as stored. With none, one fetch; if that fails, no verdict.

**A skip stops the source being used, and nothing else** (M7, MV-AC-6). The
item keeps its ingest ``decision`` and gains ``not_recommended``, which
``topic_reading`` honours, so no later lesson, question or review draws on
it. The open session is never altered.

**Only confirmed alternatives join** (M8, MV-AC-7, MV-AC-8). They come
through the researcher's own checks, capped by parameter 48, and are offered
under a pending request that only "1", "2", "both" or "none" answers.

**A search outage is waited out** (ADR 0020 decision 1). A search failure
while finding alternatives sets a ``verifier`` timer on the research retry
schedule (parameter 20) instead of failing the run. The skip verdict is
already committed, so a retry only looks for alternatives again.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field

from wiser.backoff import backoff_delay
from wiser.clock import Clock
from wiser.config import Settings
from wiser.db import Database
from wiser.gateway.base import ModelError, SpendCeilingError
from wiser.gateway.service import ModelGateway
from wiser.logging import get_logger
from wiser.models import (
    ContinuationOwner,
    CourseRecord,
    CourseStatus,
    DomainOp,
    DomainWrite,
    EventRecord,
    ResearchUsage,
    RunOutcome,
    TaskSlot,
    TimerRequest,
)
from wiser.owner_support import OwnerBase, OwnerContext, instant
from wiser.planner.files import CourseFiles
from wiser.repository import (
    course_canonical_urls,
    course_domain_counts,
    course_read_list,
    course_topics,
)
from wiser.research.base import SearchError
from wiser.session import entries
from wiser.session.state import is_confirmation
from wiser.telemetry.base import Event, Telemetry

log = get_logger(__name__)

VERIFIER_TIMER_KIND = "verifier"
ALTERNATIVES_RETRY = "alternatives_retry"
VERIFY_CONFIRM = "verify_confirm"
ALTERNATIVES_PICK = "alternatives_pick"
_VERIFY = re.compile(r"^/verify(?:@\w+)?\s*(\d+)?\s*(again)?\s*$", re.IGNORECASE)
_PICK = re.compile(r"^\s*(1|2|both|none|neither)\s*[.!]*\s*$", re.IGNORECASE)
_URL = re.compile(r"https?://\S+", re.IGNORECASE)
_BAND_LABEL = {"worth_reading": "Worth reading", "mixed": "Mixed", "skip": "Skip"}


class VerifyIntent(BaseModel):
    is_request: bool
    item: int | None = None


class Verdict(BaseModel):
    verdict: Literal["worth_reading", "mixed", "skip"]
    justification: str = Field(max_length=1200)
    core_ideas: list[str] = Field(min_length=3, max_length=5)


INTENT_SYSTEM = (
    "A learner on a short course sent a message. Decide whether they are asking you to check "
    "whether one specific reading on their numbered read list is worth their time. If so, give "
    "its number. If they mean something else, or it is unclear which reading, answer false."
)
GRADE_SYSTEM = (
    "You judge whether a source is worth a learner's limited time for one topic of a short "
    "course. Judge only from the text given. Return one verdict: worth_reading, mixed, or skip. "
    "Justify it in two or three sentences covering both relevance to the topic and the learner, "
    "and the quality of the source. Then list three to five core ideas the source teaches."
)


class Verifier(OwnerBase):
    def __init__(
        self,
        *,
        db: Database,
        gateway: ModelGateway,
        settings: Settings,
        clock: Clock,
        telemetry: Telemetry,
        researcher: Any,
        search: Any,
        files: CourseFiles,
    ) -> None:
        super().__init__(db=db, gateway=gateway, settings=settings)
        self._clock = clock
        self._telemetry = telemetry
        self._researcher = researcher
        self._search = search
        self._files = files

    # -------------------------------------------------------- the router

    async def has_read_list(self, ctx: OwnerContext) -> bool:
        course = await self.load(ctx)
        if course is None:
            return False
        return bool(await self._items(ctx))

    async def claims_pending(self, event: EventRecord, ctx: OwnerContext) -> bool:
        """ADR 0017 decision 3, step 1. True only for the exact reply grammar
        within the window. Anything else clears the request and routes on."""
        course = await self.load(ctx)
        pending = course.pending_request if course else None
        if not pending:
            return False
        text = (event.text or "").strip()
        created = instant(pending.get("created_at"))
        window = timedelta(minutes=self._settings.verifier_confirm_minutes)
        inbound_at = event.created_at or self._clock.now()
        kind = pending.get("kind")
        within = created is not None and inbound_at - created <= window
        matches = (kind == VERIFY_CONFIRM and is_confirmation(text)) or (
            kind == ALTERNATIVES_PICK and bool(_PICK.match(text))
        )
        if within and matches:
            ctx.scratch["claimed"] = pending
            return True
        self._clear(ctx, outcome="declined" if within else "lapsed")
        return False

    async def handle(self, event: EventRecord, ctx: OwnerContext, *, now: datetime) -> bool:
        course = await self.load(ctx)
        source = event.source.value
        if course is None:
            return source != "telegram"
        if source == "internal":
            await self._continuation(ctx, event.payload, now=now)
            return True
        if source == "timer":
            await self._timer(ctx, event.payload.get("payload") or {}, now=now)
            return True
        text = (event.text or "").strip()
        inbound_at = event.created_at or now
        claimed = ctx.scratch.pop("claimed", None)
        if claimed is not None:
            await self._answer_pending(ctx, claimed, text, inbound_at=inbound_at, now=now)
            return True
        command = _VERIFY.match(text)
        if command is not None:
            await self._command(ctx, command, inbound_at=inbound_at, now=now)
            return True
        if text.startswith("/"):
            # /verify with an argument it cannot read.
            await self._list(ctx, inbound_at=inbound_at)
            return True
        url = _URL.search(text)
        if url is not None:
            # M3, deterministic: a pasted link is matched against the read list
            # with no model call. One on the list is a request for that item.
            await self._pasted(ctx, url.group(0).rstrip(".,)"), inbound_at=inbound_at)
            return True
        # A gated plain message: read by the classifier in a step of its own.
        self.continuation(
            ctx,
            ContinuationOwner.VERIFIER,
            purpose="intent",
            text=text[:1000],
            inbound_at=inbound_at.isoformat(),
        )
        return True

    async def _continuation(self, ctx: OwnerContext, payload: dict, *, now: datetime) -> None:
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        if payload.get("course_id") != course.id:
            return
        if payload.get("purpose") == "intent":
            await self._intent(ctx, payload, now=now)
        elif payload.get("purpose") == "grade":
            await self._grade(ctx, payload, now=now)

    async def _timer(self, ctx: OwnerContext, payload: dict, *, now: datetime) -> None:
        """ADR 0020 decision 1. A research retry looks for alternatives again,
        unless the course, the item or the learner has moved on."""
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        if payload.get("purpose") != ALTERNATIVES_RETRY or payload.get("course_id") != course.id:
            return
        items = await self._items(ctx)
        item = next((i for i in items if i["id"] == payload.get("item_id")), None)
        reason = None
        if course.status is not CourseStatus.ACTIVE:
            reason = "course_not_active"
        elif item is None or item["verdict"] != "skip":
            reason = "item_changed"
        elif course.pending_request:
            # One pending request per course, and the learner's newer one stands.
            reason = "request_pending"
        if reason is not None:
            log.info("alternatives retry dropped", extra={"reason": reason})
            return
        await self._offer(
            ctx,
            item,
            int(payload.get("item_index") or 0),
            inbound_at=None,
            now=now,
            attempt=int(payload.get("attempt") or 0),
        )

    # ------------------------------------------------------------ requests

    async def _command(self, ctx: OwnerContext, command, *, inbound_at, now) -> None:
        """M1. /verify lists; /verify n grades item n; out of range lists."""
        number = command.group(1)
        items = await self._items(ctx)
        if number is None or not 1 <= int(number) <= len(items):
            await self._list(ctx, inbound_at=inbound_at)
            return
        index = int(number)
        item = items[index - 1]
        regrade = command.group(2) is not None
        self._requested(
            ctx, index, via="command", stored=item["verdict"] is not None and not regrade
        )
        await self._start_grading(ctx, item, index, regrade=regrade, inbound_at=inbound_at)

    async def _list(self, ctx: OwnerContext, *, inbound_at: datetime) -> None:
        items = await self._items(ctx)
        if not items:
            self.say(
                ctx,
                "Your read list is empty, so there is nothing to verify.",
                inbound_at=inbound_at,
            )
            return
        lines = ["Your read list. Send /verify and a number to check one.", ""]
        for index, item in enumerate(items, start=1):
            verdict = f" ({_BAND_LABEL[item['verdict']]})" if item["verdict"] else ""
            flag = " [not recommended]" if item["not_recommended"] else ""
            lines.append(f"{index}. {item['title'] or item['url']}{verdict}{flag}")
        self.say(ctx, "\n".join(lines), inbound_at=inbound_at)

    async def _start_grading(
        self, ctx: OwnerContext, item, index: int, *, regrade: bool, inbound_at: datetime
    ) -> None:
        if item["verdict"] is not None and not regrade:
            # M6: a stored verdict costs nothing to repeat.
            self.say(ctx, _report(item, index, stored=True), inbound_at=inbound_at)
            if item["not_recommended"]:
                self.continuation(
                    ctx,
                    ContinuationOwner.VERIFIER,
                    purpose="grade",
                    item_id=item["id"],
                    item_index=index,
                    alternatives_only=True,
                    inbound_at=inbound_at.isoformat(),
                )
            return
        self.continuation(
            ctx,
            ContinuationOwner.VERIFIER,
            purpose="grade",
            item_id=item["id"],
            item_index=index,
            regrade=regrade,
            inbound_at=inbound_at.isoformat(),
        )

    async def _pasted(self, ctx: OwnerContext, url: str, *, inbound_at: datetime) -> None:
        items = await self._items(ctx)
        index = next(
            (
                i
                for i, item in enumerate(items, start=1)
                if item["url"].rstrip("/") == url.rstrip("/")
            ),
            None,
        )
        if index is None:
            self.say(
                ctx,
                "I can only verify readings on your read list. Send /verify to see it.",
                inbound_at=inbound_at,
            )
            return
        item = items[index - 1]
        self._set_pending(
            ctx,
            {
                "kind": VERIFY_CONFIRM,
                "item_id": item["id"],
                "item_index": index,
                "created_at": inbound_at.isoformat(),
            },
        )
        self.say(
            ctx,
            f"Verify reading {index}, {item['title'] or item['url']}? Reply yes within "
            f"{self._settings.verifier_confirm_minutes} minutes.",
            inbound_at=inbound_at,
        )

    async def _intent(self, ctx: OwnerContext, payload: dict, *, now: datetime) -> None:
        """M2. A recognised request is never acted on directly: Wiser names
        the item it understood and asks for a yes."""
        text = str(payload.get("text") or "")
        inbound_at = instant(payload.get("inbound_at")) or now
        items = await self._items(ctx)
        if not items or not await self.affordable(ctx):
            self.hand_back(ctx, text=text, inbound_at=inbound_at)
            return
        listing = "\n".join(
            f"{i}. {item['title'] or item['url']}" for i, item in enumerate(items, start=1)
        )
        try:
            result = await self._gateway.structured(
                TaskSlot.VERIFY_INTENT,
                schema=VerifyIntent,
                system=INTENT_SYSTEM,
                prompt=intent_prompt(listing, text),
                **self.budget(ctx),
            )
        except (ModelError, TimeoutError, SpendCeilingError):
            self.hand_back(ctx, text=text, inbound_at=inbound_at)
            return
        if not result.is_request or result.item is None or not 1 <= result.item <= len(items):
            self.hand_back(ctx, text=text, inbound_at=inbound_at)
            return
        item = items[result.item - 1]
        self._set_pending(
            ctx,
            {
                "kind": VERIFY_CONFIRM,
                "item_id": item["id"],
                "item_index": result.item,
                "created_at": inbound_at.isoformat(),
            },
        )
        self.say(
            ctx,
            f"Verify reading {result.item}, {item['title'] or item['url']}? Reply yes within "
            f"{self._settings.verifier_confirm_minutes} minutes.",
            inbound_at=inbound_at,
        )

    async def _answer_pending(
        self, ctx: OwnerContext, pending: dict, text: str, *, inbound_at, now
    ) -> None:
        self._set_pending(ctx, None)
        if pending.get("kind") == VERIFY_CONFIRM:
            self._telemetry.emit(
                Event.VERIFY_CONFIRMATION_OFFERED,
                {"course_id": ctx.course.id if ctx.course else None, "outcome": "confirmed"},
            )
            items = await self._items(ctx)
            item = next((i for i in items if i["id"] == pending.get("item_id")), None)
            if item is None:
                return
            index = int(pending.get("item_index") or 0)
            self._requested(ctx, index, via="plain_language", stored=item["verdict"] is not None)
            await self._start_grading(ctx, item, index, regrade=False, inbound_at=inbound_at)
            return
        await self._pick(ctx, pending, text, inbound_at=inbound_at, now=now)

    # -------------------------------------------------------------- grading

    async def _grade(self, ctx: OwnerContext, payload: dict, *, now: datetime) -> None:
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        inbound_at = instant(payload.get("inbound_at")) or now
        index = int(payload.get("item_index") or 0)
        items = await self._items(ctx)
        item = next((i for i in items if i["id"] == payload.get("item_id")), None)
        if item is None:
            return
        if payload.get("alternatives_only"):
            await self._offer(ctx, item, index, inbound_at=inbound_at, now=now)
            return
        if not await self.affordable(ctx):
            self.say(
                ctx, "Verification is unavailable now. Try again later.", inbound_at=inbound_at
            )
            return
        extract, truncated, fetched = await self._content(item)
        if not extract:
            self._telemetry.emit(
                Event.SOURCE_UNREADABLE, {"course_id": course.id, "item_index": index}
            )
            self.say(
                ctx,
                f"I could not read reading {index}, so I will not guess at a verdict. "
                "The page may be down or blocked.",
                inbound_at=inbound_at,
            )
            return
        titles = await self._titles(course.id)
        try:
            result = await self._gateway.structured(
                TaskSlot.VERIFY_GRADE,
                schema=Verdict,
                system=GRADE_SYSTEM,
                prompt=_grade_prompt(course, item, titles, extract),
                **self.budget(ctx),
            )
        except (ModelError, TimeoutError, SpendCeilingError) as exc:
            log.warning("verification failed", extra={"error_class": type(exc).__name__})
            self.say(
                ctx, "Verification is unavailable now. Try again later.", inbound_at=inbound_at
            )
            return
        ideas = [idea.strip() for idea in result.core_ideas if idea.strip()][:5]
        ctx.outcome.writes.append(
            DomainWrite(
                op=DomainOp.SAVE_VERDICT,
                payload={
                    "item_id": item["id"],
                    "verdict": result.verdict,
                    "justification": result.justification,
                    "core_ideas": ideas,
                    "model": self._settings.model_for(TaskSlot.VERIFY_GRADE),
                },
            )
        )
        self._telemetry.emit(
            Event.SOURCE_VERIFIED,
            {
                "course_id": course.id,
                "item_index": index,
                "topic_position": item["topic_position"],
                "verdict": result.verdict,
                "extract_truncated": truncated,
                "fetched": fetched,
                "regrade": bool(payload.get("regrade")),
            },
        )
        graded = {
            **dict(item),
            "verdict": result.verdict,
            "verdict_justification": result.justification,
            "core_ideas": ideas,
            "extract_truncated": truncated,
        }
        self.say(ctx, _report(graded, index, stored=False), inbound_at=inbound_at)
        if result.verdict == "skip":
            await self._offer(ctx, item, index, inbound_at=inbound_at, now=now)

    async def preview(self, index: int, *, now: datetime) -> dict[str, Any]:
        """Material-verifier S2. Grade read-list item ``index`` against the
        real gateway with nothing stored or sent (``wiser verify-source``)."""
        ctx = self.context(RunOutcome())
        course = await self.load(ctx)
        if course is None:
            return {"error": "no live course"}
        items = await self._items(ctx)
        if not 1 <= index <= len(items):
            return {"error": f"no reading {index}; the list has {len(items)}"}
        item = items[index - 1]
        extract, truncated, fetched = await self._content(item)
        if not extract:
            return {"error": "the source could not be read", "fetched": fetched}
        titles = await self._titles(course.id)
        result = await self._gateway.structured(
            TaskSlot.VERIFY_GRADE,
            schema=Verdict,
            system=GRADE_SYSTEM,
            prompt=_grade_prompt(course, item, titles, extract),
            **self.budget(ctx),
        )
        return {
            "item": index,
            "title": item["title"] or item["url"],
            "verdict": result.verdict,
            "justification": result.justification,
            "core_ideas": result.core_ideas,
            "extract_truncated": truncated,
            "fetched": fetched,
            "stored_verdict": item["verdict"],
        }

    async def _content(self, item) -> tuple[str, bool, bool]:
        """M4. The stored extract as stored; one fetch only when it is empty."""
        extract = (item["extract"] or "")[: self._settings.extract_max_chars]
        if extract.strip():
            return extract, bool(item["extract_truncated"]), False
        try:
            pages = await self._search.contents([item["url"]])
        except Exception as exc:  # noqa: BLE001  any vendor failure means no verdict
            log.warning("verifier fetch failed", extra={"error_class": type(exc).__name__})
            return "", False, True
        page = pages.get(item["url"]) if pages else None
        text = (page.text if page else "") or ""
        cap = self._settings.extract_max_chars
        return text[:cap], len(text) > cap, True

    # --------------------------------------------------------- alternatives

    async def _offer(
        self, ctx: OwnerContext, item, index: int, *, inbound_at, now, attempt: int = 0
    ) -> None:
        """M8. Up to parameter 45 alternatives, through the researcher's
        checks, held to parameter 48's search and fetch caps. ``attempt``
        counts the research retries already made (ADR 0020 decision 1)."""
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        titles = await self._titles(course.id)
        position = item["topic_position"]
        async with self._db.acquire() as conn:
            seen = await course_canonical_urls(conn, course.id)
            domains = await course_domain_counts(conn, course.id)
        settings = self._settings
        # ADR 0024 decision 7: one more search, spendable only on the fallback
        # provider. With no fallback configured, nothing changes.
        reserve = settings.verifier_fallback_searches if self._researcher.has_fallback else 0
        usage = ResearchUsage(
            searches=max(
                settings.research_searches_per_course - settings.verifier_max_searches - reserve, 0
            ),
            fallback_reserve=reserve,
            retrievals=max(
                settings.research_retrievals_per_course - settings.verifier_max_fetches, 0
            ),
            judgements=max(settings.research_judgements_per_course - 2, 0),
        )
        start = (usage.searches, usage.retrievals)
        candidates = []
        exhausted = False
        if await self.affordable(ctx):
            try:
                found = await self._researcher.research_topic(
                    course_id=course.id,
                    budget_scope=self.budget(ctx)["budget_scope"],
                    ceiling=self.budget(ctx)["ceiling"],
                    topic_index=position,
                    topic_title=titles.get(position, ""),
                    concept=course.concept,
                    level=course.level,
                    goal=course.goal,
                    usage=usage,
                    seen=set(seen),
                    domain_counts=dict(domains),
                    deadline=ctx.deadline,
                    run_id=ctx.run_id,
                    correlation_id=ctx.correlation_id,
                )
                candidates = found.accepted[: settings.verifier_alternatives]
            except SearchError as exc:
                if self._retry(ctx, item, index, attempt=attempt, exc=exc, now=now):
                    if attempt == 0:
                        self.say(
                            ctx,
                            "I could not search for alternatives just now. I will try again "
                            "shortly and tell you what I find.",
                            inbound_at=inbound_at,
                        )
                    return
                exhausted = True
            except (ModelError, TimeoutError, SpendCeilingError) as exc:
                log.warning("alternative search failed", extra={"error_class": type(exc).__name__})
        self._telemetry.emit(
            Event.ALTERNATIVES_OFFERED,
            {
                "course_id": course.id,
                "item_index": index,
                "topic_position": position,
                "offered": len(candidates),
                "searches": usage.searches - start[0],
                "fetches": usage.retrievals - start[1],
            },
        )
        topic = titles.get(position, f"Topic {position}")
        if not candidates:
            self._telemetry.emit(
                Event.ALTERNATIVES_RESOLVED,
                {
                    "course_id": course.id,
                    "item_index": index,
                    "topic_position": position,
                    "picked": 0,
                    "outcome": "none",
                },
            )
            found = (
                f"I still could not search for alternatives for {topic}."
                if exhausted
                else f"I found no alternative for {topic} that passed my checks."
            )
            self.say(
                ctx,
                f"{found} Later sessions on it will teach from the lesson itself.",
                inbound_at=inbound_at,
            )
            return
        self._set_pending(
            ctx,
            {
                "kind": ALTERNATIVES_PICK,
                "item_id": item["id"],
                "item_index": index,
                "topic_position": position,
                "created_at": now.isoformat(),
                "candidates": [_candidate(c) for c in candidates],
            },
        )
        lines = [f"Alternatives for {topic}:", ""]
        for number, c in enumerate(candidates, start=1):
            lines.append(f"{number}. {c.title or c.url}\n{c.url}")
        choices = "1, 2, both, or none" if len(candidates) > 1 else "1 or none"
        lines += ["", f"Reply {choices} within {settings.verifier_confirm_minutes} minutes."]
        self.say(ctx, "\n".join(lines), inbound_at=inbound_at)

    def _retry(
        self, ctx: OwnerContext, item, index: int, *, attempt: int, exc: Exception, now
    ) -> bool:
        """Set the next research retry timer. False once parameter 20's
        schedule is used up, so the caller gives up with no alternative."""
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        schedule = self._settings.research_retry_schedule
        error_class = type(exc).__name__
        log.warning(
            "alternative search failed",
            extra={"error_class": error_class, "attempt": attempt + 1},
        )
        if attempt >= len(schedule):
            return False
        delay = backoff_delay(attempt + 1, schedule, jitter=False)
        self._telemetry.emit(
            Event.RESEARCH_RETRY_SCHEDULED,
            {
                "course_id": course.id,
                "attempt": attempt + 1,
                "delay_s": int(delay),
                "error_class": error_class,
                "owner": "verifier",
            },
        )
        ctx.outcome.timers.append(
            TimerRequest(
                kind=VERIFIER_TIMER_KIND,
                due_at=now + timedelta(seconds=delay),
                payload={
                    "purpose": ALTERNATIVES_RETRY,
                    "course_id": course.id,
                    "item_id": item["id"],
                    "item_index": index,
                    "attempt": attempt + 1,
                },
            )
        )
        return True

    async def _pick(self, ctx: OwnerContext, pending: dict, text: str, *, inbound_at, now) -> None:
        """M8 to M10. Confirmed alternatives join the topic, with a new
        syllabus version and one course file entry."""
        course = ctx.course
        assert course is not None  # noqa: S101  loaded by the caller
        answer = text.strip().lower().rstrip(".!")
        candidates = pending.get("candidates") or []
        if answer in {"none", "neither"}:
            chosen = []
        elif answer == "both":
            chosen = candidates
        else:
            number = int(answer)
            chosen = candidates[number - 1 : number] if number <= len(candidates) else []
        position = int(pending.get("topic_position") or 0)
        self._telemetry.emit(
            Event.ALTERNATIVES_RESOLVED,
            {
                "course_id": course.id,
                "item_index": pending.get("item_index"),
                "topic_position": position,
                "picked": len(chosen),
                "outcome": "picked" if chosen else "none",
            },
        )
        titles = await self._titles(course.id)
        topic = titles.get(position, f"Topic {position}")
        if not chosen:
            self.say(
                ctx,
                f"Understood. Later sessions on {topic} will teach from the lesson itself.",
                inbound_at=inbound_at,
            )
            return
        for c in chosen:
            ctx.outcome.writes.append(
                DomainWrite(
                    op=DomainOp.ADD_ALTERNATIVE,
                    payload={
                        "session_id": course.session_id,
                        "course_id": course.id,
                        "topic_position": position,
                        **c,
                    },
                )
            )
        if course.session_id is not None:
            ctx.outcome.writes.append(
                DomainWrite(
                    op=DomainOp.SAVE_APPROVED_SYLLABUS_VERSION,
                    payload={
                        "course_id": course.id,
                        "session_id": course.session_id,
                        "content": {
                            "kind": "read_list_change",
                            "topic_position": position,
                            "skipped_item_id": pending.get("item_id"),
                            "added": [c["url"] for c in chosen],
                        },
                    },
                )
            )
        self._entry(ctx, position, topic, chosen, key=str(pending.get("created_at")), now=now)
        names = ", ".join(c["title"] or c["url"] for c in chosen)
        self.say(
            ctx,
            f"Added to your read list for {topic}: {names}. Later lessons and reviews on it "
            "will use them.",
            inbound_at=inbound_at,
        )

    # ------------------------------------------------------------- helpers

    async def _items(self, ctx: OwnerContext) -> list:
        course = ctx.course
        if course is None:
            return []
        if "items" not in ctx.scratch:
            async with self._db.acquire() as conn:
                ctx.scratch["items"] = list(await course_read_list(conn, course.id))
        return ctx.scratch["items"]

    async def _titles(self, course_id: int) -> dict[int, str]:
        async with self._db.acquire() as conn:
            rows = await course_topics(conn, course_id)
        return {row["position"]: row["title"] for row in rows}

    def _set_pending(self, ctx: OwnerContext, value: dict | None) -> None:
        """ADR 0017 decision 3: one pending request per course. Setting one
        clears an end-course request, so the newest stands."""
        changes: dict[str, Any] = {"pending_request": value}
        if value is not None:
            changes["end_requested_at"] = None
        self.set_course(ctx, **changes)

    def _clear(self, ctx: OwnerContext, *, outcome: str) -> None:
        course = ctx.course
        pending = course.pending_request if course else None
        if not pending:
            return
        self._set_pending(ctx, None)
        if pending.get("kind") == VERIFY_CONFIRM:
            self._telemetry.emit(
                Event.VERIFY_CONFIRMATION_OFFERED, {"course_id": course.id, "outcome": outcome}
            )
        else:
            self._telemetry.emit(
                Event.ALTERNATIVES_RESOLVED,
                {
                    "course_id": course.id,
                    "item_index": pending.get("item_index"),
                    "topic_position": pending.get("topic_position"),
                    "picked": 0,
                    "outcome": "lapsed",
                },
            )

    def _requested(self, ctx: OwnerContext, index: int, *, via: str, stored: bool) -> None:
        self._telemetry.emit(
            Event.VERIFY_REQUESTED,
            {
                "course_id": ctx.course.id if ctx.course else None,
                "item_index": index,
                "via": via,
                "stored": stored,
            },
        )

    def _entry(self, ctx: OwnerContext, position: int, topic: str, chosen, *, key, now) -> None:
        course = ctx.course
        if course is None or not course.markdown_path:
            return
        current = self._files.read_path(course.markdown_path)
        if current is None:
            raise entries.EntryError("the course file is missing")
        day = now.astimezone(self.tz).date().isoformat()
        added = "\n".join(f"- {c['title'] or c['url']}: {c['url']}" for c in chosen)
        body = f"### Read list changed {day}: {topic}\n\n{added}"
        updated = entries.upsert(
            # Keyed on the offer, so a retried run writes the entry once.
            current,
            kind="readlist",
            key=f"{position}-" + re.sub(r"[^0-9A-Za-z_-]", "", key),
            body=body,
        )
        if updated != current:
            self._files.write_path(course.markdown_path, updated)


def _candidate(item) -> dict[str, Any]:
    return {
        "url": item.url,
        "url_canonical": item.url_canonical,
        "domain": item.domain,
        "title": item.title,
        "extract": item.extract,
        "extract_truncated": item.extract_truncated,
        "score": item.score,
        "score_relative": item.score_relative,
        "judge": item.judge.value,
        "provider": item.provider,
    }


def _report(item, index: int, *, stored: bool) -> str:
    ideas = item["core_ideas"] or []
    lines = [
        f"Reading {index}: {item['title'] or item['url']}",
        f"Verdict: {_BAND_LABEL[item['verdict']]}",
        "",
        item["verdict_justification"] or "",
    ]
    if ideas:
        lines += ["", "Core ideas:", *[f"- {idea}" for idea in ideas]]
    if item.get("extract_truncated"):
        lines += ["", "Graded on the first part of the page, which is what I stored."]
    if item["verdict"] == "skip":
        lines += ["", "I recommend skipping it. It stays on your list, marked not recommended."]
    if stored:
        lines += [
            "",
            f"This is the verdict I gave before. Send /verify {index} again to grade it afresh.",
        ]
    return "\n".join(lines)


def _grade_prompt(course: CourseRecord, item, titles: dict[int, str], extract: str) -> str:
    return grade_prompt(
        concept=course.concept,
        level=course.level,
        goal=course.goal,
        minutes=course.minutes_per_day,
        topic=titles.get(item["topic_position"], ""),
        title=item["title"] or item["url"],
        extract=extract,
    )


def grade_prompt(
    *, concept: str, level: str, goal: str, minutes: int, topic: str, title: str, extract: str
) -> str:
    """Shared with ``wiser verify-eval``, so the gate grades with the real
    prompt."""
    return "\n".join(
        [
            f"Course: {concept}. Learner level: {level}. Goal: {goal}. "
            f"Time: {minutes} minutes a day.",
            f"Topic: {topic}",
            f"Source title: {title}",
            "Source text:",
            extract,
        ]
    )


def intent_prompt(listing: str, text: str) -> str:
    """Shared with ``wiser verify-intent-eval``."""
    return f"Read list:\n{listing}\n\nMessage: {text}"
