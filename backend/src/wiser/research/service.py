"""The material researcher.

One topic at a time, because a pass over a whole syllabus cannot fit inside
the planner's step budget and the step machine is what keeps the agent
responsive while it works.

The order of the gates is the design, and it is ordered by cost:

1. **Deduplication and the domain cap** come first and cost nothing.
2. **The band rule** comes next and also costs nothing, because the score
   arrived with the search result.
3. **Retrieval** comes next, and only for candidates that could still be
   accepted. PRD section 5.2 makes this a hard gate: a link reaches the read
   list only after its content has been fetched, so a high score with no
   content is a rejection, never an acceptance.
4. **The model judgement** comes last and only at the margin, which is the
   whole reason the policy was chosen. MR-AC-4 asserts the call count rather
   than the cost, because a cost assertion would pass against a fake that
   charges nothing.

Everything here is bounded by the four budgets in ADR 0006 parameter 18. They
are counted separately because they fail differently: searches bound the
vendor bill, retrievals bound time, and escalated judgements bound model spend.
"""

from __future__ import annotations

import hashlib
import time
import uuid
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from wiser.alerts.base import AlertType
from wiser.clock import Clock
from wiser.config import Settings
from wiser.gateway.base import ModelError
from wiser.gateway.service import ModelGateway
from wiser.logging import get_logger
from wiser.models import (
    Band,
    BudgetKind,
    Decision,
    Judge,
    PageContent,
    ReadListItem,
    RejectReason,
    ResearchUsage,
    SearchHit,
    TaskSlot,
    TopicResearch,
)
from wiser.research.bands import (
    BandedScore,
    BandRule,
    band_result_set,
    canonical_url,
    domain_of,
    truncate_extract,
)
from wiser.research.base import SearchAdapter, SearchAuthError, SearchError
from wiser.research.schemas import ReformulatedQuery, RelevanceJudgement
from wiser.telemetry.base import Event, Telemetry

log = get_logger(__name__)

JUDGEMENT_SYSTEM = (
    "You decide whether one web page is useful reading for one topic of a short "
    "course. Answer only from the page text you are given. Say it is relevant "
    "only if a learner at the stated level would learn the topic from it."
)
REFORMULATION_SYSTEM = (
    "You rewrite a failed web search query. Return one short query that is more "
    "likely to find teaching material on the topic. Use plain search terms."
)

# How many accepted items one topic aims for. Not an ADR 0006 parameter: the
# plan asks for "at least one verified item per topic, under a per-course cap",
# and two is the smallest number that gives a reader a choice. The per-course
# caps are what actually bound the pass.
ITEMS_PER_TOPIC = 2


class _Unretrievable:
    """A sentinel, because None already means "a budget stopped the pass"."""


_UNRETRIEVABLE = _Unretrievable()


class Researcher:
    def __init__(
        self,
        adapter: SearchAdapter,
        *,
        gateway: ModelGateway,
        settings: Settings,
        clock: Clock,
        telemetry: Telemetry,
        fallback: SearchAdapter | None = None,
        alerter: Any | None = None,
        ledger: Any | None = None,
    ) -> None:
        self._adapter = adapter
        self._gateway = gateway
        self._settings = settings
        self._clock = clock
        self._telemetry = telemetry
        # ADR 0024. Octen answers a query Exa failed or found nothing for.
        # An Octen auth or balance failure disables it until restart.
        self._fallback = fallback
        self._fallback_disabled = False
        self._alerter = alerter
        # Search-fallback S2: every provider call, counted for the health view.
        self._ledger = ledger
        # Search-fallback C1. Consecutive Exa errors, and while the circuit
        # is open, the instant until which Exa is skipped for Octen. Held in
        # memory: one process (ADR 0002), and a restart simply tries Exa.
        self._primary_failures = 0
        self._primary_skipped_until: datetime | None = None

    @property
    def has_fallback(self) -> bool:
        return self._fallback is not None and not self._fallback_disabled

    @property
    def adapter_name(self) -> str:
        return self._adapter.name

    @property
    def rule(self) -> BandRule:
        return BandRule(
            accept_margin=self._settings.relevance_accept_margin,
            reject_margin=self._settings.relevance_reject_margin,
            floor=self._settings.relevance_floor,
        )

    async def research_topic(
        self,
        *,
        course_id: int | str,
        budget_scope: str,
        topic_index: int,
        topic_title: str,
        concept: str,
        level: str,
        goal: str,
        usage: ResearchUsage,
        seen: set[str],
        domain_counts: dict[str, int],
        ceiling: Decimal | None = None,
        deadline: float | None = None,
        run_id: uuid.UUID | None = None,
        correlation_id: str | None = None,
    ) -> TopicResearch:
        """One topic's pass. ``usage``, ``seen`` and ``domain_counts`` are
        updated in place, because they are per-course state that the caller
        persists and carries into the next topic."""
        outcome = TopicResearch(topic_index=topic_index)

        if usage.searches >= self._settings.research_searches_per_course - usage.fallback_reserve:
            self._budget_exhausted(course_id, BudgetKind.SEARCHES_COURSE)
            outcome.unsourced_reason = "budget_exhausted"
            self._unsourced(course_id, topic_index, outcome.unsourced_reason)
            return outcome

        query = build_query(concept=concept, topic=topic_title, level=level, goal=goal)
        hits = await self._search(
            course_id=course_id,
            topic_index=topic_index,
            query=query,
            attempt=1,
            reformulated=False,
            usage=usage,
        )

        if not hits:
            hits = await self._retry_with_reformulation(
                course_id=course_id,
                budget_scope=budget_scope,
                topic_index=topic_index,
                topic_title=topic_title,
                concept=concept,
                level=level,
                goal=goal,
                usage=usage,
                ceiling=ceiling,
                deadline=deadline,
                run_id=run_id,
                correlation_id=correlation_id,
            )
        if not hits:
            outcome.unsourced_reason = "no_results"
            self._unsourced(course_id, topic_index, outcome.unsourced_reason)
            return outcome

        if hits[0].provider == "octen":
            # Decision 5: Octen has no score, so its result set skips the
            # bands and every hit goes to the model judgement.
            banded = [BandedScore(Band.ESCALATE, None, None) for _ in hits]
        else:
            banded = band_result_set([hit.score for hit in hits], self.rule)
        for hit, band in sorted(
            zip(hits, banded, strict=True),
            key=lambda pair: (pair[1].score is None, -(pair[1].score or 0.0)),
        ):
            if len(outcome.accepted) >= ITEMS_PER_TOPIC:
                break
            item = await self._consider(
                hit,
                band,
                course_id=course_id,
                budget_scope=budget_scope,
                topic_index=topic_index,
                topic_title=topic_title,
                level=level,
                usage=usage,
                seen=seen,
                domain_counts=domain_counts,
                ceiling=ceiling,
                deadline=deadline,
                run_id=run_id,
                correlation_id=correlation_id,
            )
            if item is None:
                continue
            outcome.items.append(item)
            seen.add(item.url_canonical)
            if item.decision is Decision.ACCEPTED:
                domain_counts[item.domain] = domain_counts.get(item.domain, 0) + 1

        if not outcome.accepted:
            outcome.unsourced_reason = "all_rejected"
            self._unsourced(course_id, topic_index, outcome.unsourced_reason)
        return outcome

    # --------------------------------------------------------- one candidate

    async def _consider(
        self,
        hit: SearchHit,
        band: BandedScore,
        *,
        course_id: int | str,
        budget_scope: str,
        topic_index: int,
        topic_title: str,
        level: str,
        usage: ResearchUsage,
        seen: set[str],
        domain_counts: dict[str, int],
        ceiling: Decimal | None,
        deadline: float | None,
        run_id: uuid.UUID | None = None,
        correlation_id: str | None = None,
    ) -> ReadListItem | None:
        canonical = canonical_url(hit.url)
        domain = domain_of(hit.url)

        if canonical in seen:
            # Not persisted: the row already exists under whichever topic
            # claimed it first, and the unique index would reject a second.
            self._rejected(
                course_id,
                topic_index,
                provider=hit.provider,
                reason=RejectReason.DUPLICATE,
                relative=band.relative,
            )
            return None
        if domain_counts.get(domain, 0) >= self._settings.domain_cap_per_course:
            self._rejected(
                course_id,
                topic_index,
                provider=hit.provider,
                reason=RejectReason.DOMAIN_CAP,
                relative=band.relative,
            )
            return self._item(
                hit,
                band,
                topic_index=topic_index,
                canonical=canonical,
                domain=domain,
                decision=Decision.REJECTED,
                reason="domain cap reached for this course",
                judge=Judge.SCORE,
            )

        if band.band is Band.REJECT:
            floor = self._settings.relevance_floor
            below_floor = band.score is None or band.score < floor
            reason = RejectReason.BELOW_FLOOR if below_floor else RejectReason.BELOW_BAND
            self._rejected(
                course_id, topic_index, provider=hit.provider, reason=reason, relative=band.relative
            )
            return self._item(
                hit,
                band,
                topic_index=topic_index,
                canonical=canonical,
                domain=domain,
                decision=Decision.REJECTED,
                reason=f"relevance score {reason.value.replace('_', ' ')}",
                judge=Judge.SCORE,
            )

        content = await self._retrieve(
            hit, course_id=course_id, topic_index=topic_index, usage=usage, band=band
        )
        if content is _UNRETRIEVABLE:
            return self._item(
                hit,
                band,
                topic_index=topic_index,
                canonical=canonical,
                domain=domain,
                decision=Decision.REJECTED,
                reason="content could not be retrieved",
                judge=Judge.SCORE,
            )
        if content is None:
            return None  # a budget ended the pass; nothing to record
        if not content.text.strip():
            self._rejected(
                course_id,
                topic_index,
                provider=hit.provider,
                reason=RejectReason.EMPTY_CONTENT,
                relative=band.relative,
            )
            return self._item(
                hit,
                band,
                topic_index=topic_index,
                canonical=canonical,
                domain=domain,
                decision=Decision.REJECTED,
                reason="retrieved content was empty",
                judge=Judge.SCORE,
            )

        extract, truncated = truncate_extract(content.text, limit=self._settings.extract_max_chars)
        judge = Judge.SCORE
        reason = "relevance score in the accept band for this result set"

        if band.band is Band.ESCALATE:
            if usage.judgements >= self._settings.research_judgements_per_course:
                self._budget_exhausted(course_id, BudgetKind.JUDGEMENTS)
                capped = (
                    RejectReason.JUDGEMENT_CAP
                    if hit.provider == "octen"
                    else RejectReason.JUDGEMENT_FAILED
                )
                self._rejected(
                    course_id,
                    topic_index,
                    provider=hit.provider,
                    reason=capped,
                    relative=band.relative,
                )
                return self._item(
                    hit,
                    band,
                    topic_index=topic_index,
                    canonical=canonical,
                    domain=domain,
                    decision=Decision.REJECTED,
                    reason="judgement budget exhausted before this candidate",
                    judge=Judge.SCORE,
                )
            judge = Judge.MODEL
            verdict = await self._judge(
                extract,
                provider=hit.provider,
                course_id=course_id,
                topic_index=topic_index,
                score_relative=band.relative,
                topic_title=topic_title,
                level=level,
                budget_scope=budget_scope,
                usage=usage,
                ceiling=ceiling,
                deadline=deadline,
                run_id=run_id,
                correlation_id=correlation_id,
            )
            if verdict is None:
                # MR-AC-5. A check that could not be completed rejects. Nothing
                # reaches the read list because a judgement failed.
                self._rejected(
                    course_id,
                    topic_index,
                    provider=hit.provider,
                    reason=RejectReason.JUDGEMENT_FAILED,
                    relative=band.relative,
                )
                return self._item(
                    hit,
                    band,
                    topic_index=topic_index,
                    canonical=canonical,
                    domain=domain,
                    decision=Decision.REJECTED,
                    reason="the relevance judgement failed",
                    judge=Judge.MODEL,
                )
            if not verdict.relevant:
                self._rejected(
                    course_id,
                    topic_index,
                    provider=hit.provider,
                    reason=RejectReason.JUDGEMENT_REJECTED,
                    relative=band.relative,
                )
                return self._item(
                    hit,
                    band,
                    topic_index=topic_index,
                    canonical=canonical,
                    domain=domain,
                    decision=Decision.REJECTED,
                    reason=verdict.reason,
                    judge=Judge.MODEL,
                )
            reason = verdict.reason

        self._telemetry.emit(
            Event.CANDIDATE_ACCEPTED,
            {
                "course_id": str(course_id),
                "topic_index": topic_index,
                "judge": str(judge),
                "score_relative": band.relative,
                "domain_hash": domain_hash(domain),
                "provider": hit.provider,
            },
        )
        return self._item(
            hit,
            band,
            topic_index=topic_index,
            canonical=canonical,
            domain=domain,
            decision=Decision.ACCEPTED,
            reason=reason,
            judge=judge,
            extract=extract,
            truncated=truncated,
            content=content,
        )

    # ------------------------------------------------------------ the parts

    async def _search(
        self,
        *,
        course_id: int | str,
        topic_index: int,
        query: str,
        attempt: int,
        reformulated: bool,
        usage: ResearchUsage,
    ) -> list[SearchHit]:
        """ADR 0024 decision 3. Exa first; on an error or no hits, the same
        query to Octen if a search remains under the course cap (the reserve
        is Octen's to spend). Every provider call counts and is visible. If
        both fail, or Octen cannot be called, Exa's error propagates, so the
        timer retry runs exactly as before. If Octen answers with nothing,
        the result is empty and the reformulation runs (SF-AC-7)."""
        if self._circuit_open():
            # C1. Exa failed repeatedly and recently: the query goes straight
            # to Octen. Octen's error propagates, so the timer retries run;
            # an empty answer lets the reformulation run, as for Exa.
            assert self._fallback is not None  # noqa: S101  _circuit_open checked it
            hits, error = await self._provider_call(
                self._fallback, "octen", fallback=True, course_id=course_id,
                topic_index=topic_index, query=query, attempt=attempt,
                reformulated=reformulated, usage=usage, short_circuit=True,
            )  # fmt: skip
            if error is not None:
                raise error
            return hits
        hits, error = await self._provider_call(
            self._adapter, "exa", fallback=False, course_id=course_id, topic_index=topic_index,
            query=query, attempt=attempt, reformulated=reformulated, usage=usage,
        )  # fmt: skip
        self._primary_result(error)
        if (error is not None or not hits) and self.has_fallback:
            if usage.searches < self._settings.research_searches_per_course:
                assert self._fallback is not None  # noqa: S101  has_fallback checked it
                fallback_hits, fallback_error = await self._provider_call(
                    self._fallback, "octen", fallback=True, course_id=course_id,
                    topic_index=topic_index, query=query, attempt=attempt,
                    reformulated=reformulated, usage=usage,
                )  # fmt: skip
                if fallback_hits:
                    return fallback_hits
                if fallback_error is None:
                    # SF-AC-7. Octen answered and found nothing, so the query
                    # is the problem, not the provider: the empty result goes
                    # to the reformulation, as an empty Exa answer would.
                    return []
            else:
                self._budget_exhausted(course_id, BudgetKind.SEARCHES_COURSE)
        if error is not None:
            raise error
        return hits

    def _circuit_open(self) -> bool:
        """C1. Exa is skipped only while a fallback can take the query."""
        until = self._primary_skipped_until
        return until is not None and self.has_fallback and self._clock.now() < until

    def _primary_result(self, error: SearchError | None) -> None:
        """C1. Any answer from Exa, hits or none, closes the circuit; an
        error counts, and the threshold opens it for the configured period.
        After the period one query tries Exa again, and if that fails the
        count is still over the threshold, so the circuit reopens at once."""
        if error is None:
            if self._primary_skipped_until is not None:
                log.info("search short circuit closed", extra={"provider": "exa"})
            self._primary_failures = 0
            self._primary_skipped_until = None
            return
        self._primary_failures += 1
        threshold = self._settings.search_circuit_failures
        if threshold <= 0 or self._primary_failures < threshold or not self.has_fallback:
            return
        minutes = self._settings.search_circuit_minutes
        self._primary_skipped_until = self._clock.now() + timedelta(minutes=minutes)
        log.warning(
            "search short circuit opened",
            extra={"provider": "exa", "failures": self._primary_failures, "minutes": minutes},
        )
        self._telemetry.emit(
            Event.SEARCH_CIRCUIT_OPENED,
            {"provider": "exa", "failures": self._primary_failures, "minutes": minutes},
        )

    async def _provider_call(
        self,
        adapter: SearchAdapter,
        provider: str,
        *,
        fallback: bool,
        course_id: int | str,
        topic_index: int,
        query: str,
        attempt: int,
        reformulated: bool,
        usage: ResearchUsage,
        short_circuit: bool = False,
    ) -> tuple[list[SearchHit], SearchError | None]:
        self._telemetry.emit(
            Event.SEARCH_ISSUED,
            {
                "course_id": str(course_id),
                "topic_index": topic_index,
                "attempt": attempt,
                "reformulated": reformulated,
                "provider": provider,
                "fallback": fallback,
                "short_circuit": short_circuit,
            },
        )
        usage.searches += 1
        began = time.monotonic()
        error: SearchError | None = None
        hits: list[SearchHit] = []
        try:
            hits = await adapter.search(query, limit=self._settings.search_results_per_query)
        except SearchError as exc:
            error = exc
        hits = [replace(hit, provider=provider) for hit in hits]
        outcome = (
            "auth"
            if isinstance(error, SearchAuthError)
            else "transient"
            if error is not None
            else ("ok" if hits else "empty")
        )
        latency_ms = int((time.monotonic() - began) * 1000)
        self._telemetry.emit(
            Event.SEARCH_COMPLETED,
            {
                "course_id": str(course_id),
                "topic_index": topic_index,
                "provider": provider,
                "fallback": fallback,
                "outcome": outcome,
                "hits": len(hits),
                "latency_ms": latency_ms,
                "short_circuit": short_circuit,
            },
        )
        # Decision 3: the path is visible without PostHog. Never the query.
        log.info(
            "search provider call",
            extra={
                "provider": provider,
                "fallback": fallback,
                "outcome": outcome,
                "hits": len(hits),
                "latency_ms": latency_ms,
                "short_circuit": short_circuit,
            },
        )
        if self._ledger is not None:
            await self._ledger.record(
                provider=provider,
                fallback=fallback,
                outcome=outcome,
                hits=len(hits),
                latency_ms=latency_ms,
                now=self._clock.now(),
            )
        if isinstance(error, SearchAuthError):
            await self._auth_failure(provider, error)
        return hits, error

    async def _auth_failure(self, provider: str, error: SearchAuthError) -> None:
        """Decision 9. One deduplicated alert per provider; a failed Octen key
        or balance turns the fallback off until restart."""
        if provider == "octen":
            self._fallback_disabled = True
        if self._alerter is None:
            return
        try:
            await self._alerter.raise_on_transition(
                f"search_auth_failed_{provider}",
                unhealthy=True,
                alert_type=AlertType.SEARCH_AUTH,
                subject=f"Wiser: the {provider} search key was refused",
                body=f"Research uses the other provider or none until it is fixed. {error}",
            )
        except Exception:
            log.exception("could not raise the search auth alert")

    async def _retry_with_reformulation(
        self,
        *,
        course_id: int | str,
        budget_scope: str,
        topic_index: int,
        topic_title: str,
        concept: str,
        level: str,
        goal: str,
        usage: ResearchUsage,
        ceiling: Decimal | None,
        deadline: float | None,
        run_id: uuid.UUID | None = None,
        correlation_id: str | None = None,
    ) -> list[SearchHit]:
        """MR-AC-9. Exactly one reformulation: not two, and not zero."""
        if self._settings.research_searches_per_topic < 2:
            return []
        if usage.searches >= self._settings.research_searches_per_course - usage.fallback_reserve:
            self._budget_exhausted(course_id, BudgetKind.SEARCHES_COURSE)
            return []
        try:
            rewritten = await self._gateway.structured(
                TaskSlot.QUERY_REFORMULATION,
                schema=ReformulatedQuery,
                system=REFORMULATION_SYSTEM,
                prompt=(
                    f"Concept: {concept}\nTopic: {topic_title}\nLearner level: {level}\n"
                    f"Goal: {goal}\nThe previous search returned nothing. "
                    "Write one better query."
                ),
                budget_scope=budget_scope,
                ceiling=ceiling,
                deadline=deadline,
                run_id=run_id,
                correlation_id=correlation_id,
            )
        except ModelError:
            log.warning(
                "query reformulation failed; the topic stays unsourced",
                extra={"topic_index": topic_index},
            )
            return []
        return await self._search(
            course_id=course_id,
            topic_index=topic_index,
            query=rewritten.query,
            attempt=2,
            reformulated=True,
            usage=usage,
        )

    async def _retrieve(
        self,
        hit: SearchHit,
        *,
        course_id: int | str,
        topic_index: int,
        usage: ResearchUsage,
        band: BandedScore,
    ) -> PageContent | _Unretrievable | None:
        """The hard gate from PRD section 5.2.

        Returns the content, ``_UNRETRIEVABLE`` when the page could not be
        fetched, or None when a budget stopped the pass before trying.
        """
        if hit.text and hit.text.strip():
            # The search already carried the text, so this costs no round trip
            # and no retrieval budget.
            return PageContent(
                url=hit.url, text=hit.text, title=hit.title, published_at=hit.published_at
            )
        if usage.retrievals >= self._settings.research_retrievals_per_course:
            self._budget_exhausted(course_id, BudgetKind.RETRIEVALS)
            return None
        usage.retrievals += 1
        # Decision 3: Octen hits go straight to the direct fetch, never through
        # Exa's contents endpoint, which is probably failing too.
        adapter = self._fallback if hit.provider == "octen" and self._fallback else self._adapter
        found = await adapter.contents([hit.url])
        content = found.get(hit.url)
        if content is None:
            self._rejected(
                course_id,
                topic_index,
                RejectReason.NO_CONTENT,
                band.relative,
                provider=hit.provider,
            )
            return _UNRETRIEVABLE
        return content

    async def judge_extract(
        self,
        extract: str,
        *,
        topic_title: str,
        level: str,
        budget_scope: str,
        ceiling: Decimal | None,
    ) -> RelevanceJudgement | None:
        """Search-fallback S1's probe: the same judgement a candidate gets,
        outside a planning pass. Never used on the planning path."""
        return await self._judge(
            extract,
            course_id=budget_scope,
            topic_index=0,
            score_relative=None,
            topic_title=topic_title,
            level=level,
            budget_scope=budget_scope,
            usage=ResearchUsage(),
            ceiling=ceiling,
            deadline=None,
            provider="octen",
        )

    async def _judge(
        self,
        extract: str,
        *,
        course_id: int | str,
        topic_index: int,
        score_relative: float | None,
        topic_title: str,
        level: str,
        budget_scope: str,
        usage: ResearchUsage,
        ceiling: Decimal | None,
        deadline: float | None,
        run_id: uuid.UUID | None = None,
        correlation_id: str | None = None,
        provider: str = "exa",
    ) -> RelevanceJudgement | None:
        self._telemetry.emit(
            Event.JUDGEMENT_ESCALATED,
            {
                "course_id": str(course_id),
                "topic_index": topic_index,
                "score_relative": score_relative,
                "provider": provider,
            },
        )
        usage.judgements += 1
        try:
            return await self._gateway.structured(
                TaskSlot.RELEVANCE_JUDGEMENT,
                schema=RelevanceJudgement,
                system=JUDGEMENT_SYSTEM,
                prompt=(
                    f"Topic: {topic_title}\nLearner level: {level}\n\nPage text:\n{extract[:6000]}"
                ),
                budget_scope=budget_scope,
                ceiling=ceiling,
                deadline=deadline,
                run_id=run_id,
                correlation_id=correlation_id,
            )
        except ModelError as exc:
            log.warning(
                "relevance judgement failed; rejecting the candidate",
                extra={"topic_index": topic_index, "error_class": type(exc).__name__},
            )
            return None

    # ------------------------------------------------------------- plumbing

    def _item(
        self,
        hit: SearchHit,
        band: BandedScore,
        *,
        topic_index: int,
        canonical: str,
        domain: str,
        decision: Decision,
        reason: str,
        judge: Judge,
        extract: str | None = None,
        truncated: bool = False,
        content: PageContent | None = None,
    ) -> ReadListItem:
        return ReadListItem(
            topic_index=topic_index,
            url=hit.url,
            url_canonical=canonical,
            domain=domain,
            decision=decision,
            reason=reason[:500],
            judge=judge,
            title=(content.title if content and content.title else hit.title),
            extract=extract,
            extract_truncated=truncated,
            published_at=(content.published_at if content else hit.published_at),
            paywalled=bool(content.paywalled) if content else False,
            score=band.score,
            score_relative=band.relative,
            retrieved_at=self._clock.now() if extract else None,
            provider=hit.provider,
        )

    def _rejected(
        self,
        course_id: int | str,
        topic_index: int,
        reason: RejectReason,
        relative: float | None,
        *,
        provider: str = "exa",
    ) -> None:
        self._telemetry.emit(
            Event.CANDIDATE_REJECTED,
            {
                "course_id": str(course_id),
                "topic_index": topic_index,
                "reason": str(reason),
                "score_relative": relative,
                "provider": provider,
            },
        )

    def _budget_exhausted(self, course_id: int | str, kind: BudgetKind) -> None:
        log.info("research budget exhausted", extra={"budget_kind": str(kind)})
        self._telemetry.emit(
            Event.RESEARCH_BUDGET_EXHAUSTED,
            {"course_id": str(course_id), "budget_kind": str(kind)},
        )

    def _unsourced(self, course_id: int | str, topic_index: int, reason: str) -> None:
        self._telemetry.emit(
            Event.TOPIC_LEFT_UNSOURCED,
            {"course_id": str(course_id), "topic_index": topic_index, "reason": reason},
        )


def build_query(*, concept: str, topic: str, level: str, goal: str) -> str:
    """M2. Templated, not generated.

    Free and deterministic, which is why ADR 0009 chose it. A model only ever
    writes a query on the zero-result retry, where determinism has already
    failed to find anything.
    """
    parts = [topic.strip()]
    if concept.strip().lower() not in topic.strip().lower():
        parts.append(concept.strip())
    parts.append(f"{level.strip()} tutorial")
    if goal.strip():
        parts.append(goal.strip())
    return " ".join(part for part in parts if part)[:200]


def domain_hash(domain: str) -> str:
    """The tracking plan records which domain without recording which site."""
    return hashlib.sha256(domain.encode()).hexdigest()[:12]
