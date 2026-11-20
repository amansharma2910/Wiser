"""The gateway: everything a caller needs and nothing a caller should decide.

A caller asks for a structured result and gets a validated object or a typed
error. Between those two points this module owns model selection, the spend
ceiling, retries, the one bounded re-ask, the ledger and the telemetry. None
of that is a decision a call site should be able to take differently, which is
the reason the gateway exists as a gateway rather than as a client.

Two rules here are load bearing rather than stylistic.

**The ceiling is checked before dispatch.** M6 is explicit that a refusal
costs nothing, so the check happens before the request is built, and the
refusal is a typed error rather than a truncated or downgraded answer.

**Spend commits in its own transaction**, per ADR 0008's amendment. It is a
deliberate exception to ADR 0007's rule that domain writes reach Postgres
through RunOutcome: a ceiling enforced from recorded spend cannot depend on
the success of the run it is bounding, or a repeating crash spends on every
attempt and trips nothing. The ledger is append only and is never read back
as domain state, which keeps the exception as narrow as it can be.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from wiser.alerts.base import AlertType
from wiser.alerts.service import Alerter
from wiser.backoff import backoff_delay
from wiser.clock import Clock
from wiser.config import Settings
from wiser.db import Database
from wiser.faults import FaultPoint, crash_if_armed
from wiser.gateway.base import (
    ModelClient,
    ModelError,
    ModelSchemaError,
    ModelTransientError,
    SpendCeilingError,
    strict_schema,
)
from wiser.gateway.pricing import price
from wiser.logging import get_logger
from wiser.models import (
    CallOutcome,
    CostSource,
    ModelCallRecord,
    ModelMessage,
    ModelResponse,
    ModelUsage,
    TaskSlot,
)
from wiser.repository import (
    get_state,
    insert_model_call,
    scope_spend,
    set_state,
    spend_between,
)
from wiser.state_keys import DAILY_SPEND_ALERTED_DAY
from wiser.telemetry.base import Event, Telemetry

log = get_logger(__name__)

T = TypeVar("T", bound=BaseModel)

REASK_PREAMBLE = (
    "Your previous reply did not satisfy the required schema. "
    "The validation error was: {error}. "
    "Reply again with JSON that satisfies the schema exactly, and nothing else."
)


class ModelGateway:
    def __init__(
        self,
        client: ModelClient,
        *,
        db: Database,
        settings: Settings,
        clock: Clock,
        telemetry: Telemetry,
        alerter: Alerter | None = None,
    ) -> None:
        self._client = client
        self._db = db
        self._settings = settings
        self._clock = clock
        self._telemetry = telemetry
        self._alerter = alerter

    @property
    def client_name(self) -> str:
        return self._client.name

    # ----------------------------------------------------------- spending

    async def spend(self, budget_scope: str) -> Decimal:
        async with self._db.acquire() as conn:
            return await scope_spend(conn, budget_scope)

    async def spend_today(self, now: datetime | None = None) -> Decimal:
        """Today in the configured local timezone, as quiet hours already are.

        The edge case in QA section 12.4 is a clock change during a spend
        window, and following the configured zone is what keeps the daily
        threshold meaning one local day rather than drifting.
        """
        now = now or self._clock.now()
        start, end = self._local_day_bounds(now)
        async with self._db.acquire() as conn:
            return await spend_between(conn, start=start, end=end)

    def ceiling_for(self, override: Decimal | None = None) -> Decimal:
        """The configured ceiling, or the raised one an explicit resume set."""
        return override if override is not None else self._settings.course_spend_ceiling_usd

    async def check_ceiling(self, budget_scope: str, *, ceiling: Decimal | None = None) -> None:
        """M6. Raises before anything is dispatched, or returns quietly."""
        limit = self.ceiling_for(ceiling)
        spent = await self.spend(budget_scope)
        if spent >= limit:
            self._telemetry.emit(
                Event.SPEND_CEILING_REACHED,
                {
                    "budget_scope": budget_scope,
                    "spend_usd": float(spent),
                    "ceiling_usd": float(limit),
                },
            )
            log.warning(
                "refusing a model call on the spend ceiling",
                extra={"budget_scope": budget_scope, "spend_usd": float(spent)},
            )
            raise SpendCeilingError(budget_scope, spent, limit)

    # ------------------------------------------------------------- calling

    async def structured(
        self,
        slot: TaskSlot,
        *,
        schema: type[T],
        prompt: str,
        budget_scope: str,
        system: str | None = None,
        ceiling: Decimal | None = None,
        run_id: uuid.UUID | None = None,
        correlation_id: str | None = None,
        deadline: float | None = None,
    ) -> T:
        """One validated object, or a typed error. M1 and M14.

        ``deadline`` is a monotonic loop time, not a wall clock instant. A
        retry that cannot finish before it is skipped rather than started,
        which is what keeps the planner's step budget a property of the code
        rather than a hope. See CP-AC-8.
        """
        await self.check_ceiling(budget_scope, ceiling=ceiling)

        model = self._settings.model_for(slot)
        json_schema = strict_schema(schema)
        base_messages = self._messages(system, prompt)
        messages = base_messages

        reasks_left = self._settings.model_schema_reask_budget
        while True:
            response, attempts, latency_ms = await self._dispatch(
                slot,
                model=model,
                messages=messages,
                json_schema=json_schema,
                budget_scope=budget_scope,
                run_id=run_id,
                correlation_id=correlation_id,
                deadline=deadline,
            )
            usage = self._priced(response)
            try:
                result = schema.model_validate_json(response.text)
            except ValidationError as exc:
                error = _first_error(exc)
                await self._settle(
                    slot,
                    budget_scope=budget_scope,
                    response=response,
                    usage=usage,
                    outcome=CallOutcome.SCHEMA_VIOLATION,
                    latency_ms=latency_ms,
                    attempts=attempts,
                    error_class="ValidationError",
                    run_id=run_id,
                    correlation_id=correlation_id,
                )
                self._telemetry.emit(
                    Event.MODEL_SCHEMA_VIOLATION,
                    {"task_slot": str(slot), "model": response.model, "reasked": reasks_left > 0},
                )
                if reasks_left <= 0:
                    log.error(
                        "model response violated its schema after the re-ask budget",
                        extra={"task_slot": str(slot), "model": response.model},
                    )
                    raise ModelSchemaError(
                        f"{slot} response failed validation after one re-ask: {error}"
                    ) from exc
                reasks_left -= 1
                # Only the validation error is fed back, never the offending
                # reply. M12 keeps completions out of anything durable, and
                # the error alone is what the model needs to correct itself.
                messages = [
                    *base_messages,
                    ModelMessage(role="user", content=REASK_PREAMBLE.format(error=error)),
                ]
                continue

            await self._settle(
                slot,
                budget_scope=budget_scope,
                response=response,
                usage=usage,
                outcome=CallOutcome.OK,
                latency_ms=latency_ms,
                attempts=attempts,
                error_class=None,
                run_id=run_id,
                correlation_id=correlation_id,
            )
            self._telemetry.emit(
                Event.MODEL_CALL_COMPLETED,
                {
                    "task_slot": str(slot),
                    "model": response.model,
                    "tokens_in": usage.tokens_in,
                    "tokens_out": usage.tokens_out,
                    "cost_usd": float(usage.cost_usd) if usage.cost_usd is not None else None,
                    "cost_source": str(usage.cost_source),
                    "latency_ms": latency_ms,
                    "attempts": attempts,
                    "budget_scope": budget_scope,
                },
            )
            return result

    async def _settle(
        self,
        slot: TaskSlot,
        *,
        budget_scope: str,
        response: ModelResponse,
        usage: ModelUsage,
        outcome: CallOutcome,
        latency_ms: int,
        attempts: int,
        error_class: str | None,
        run_id: uuid.UUID | None,
        correlation_id: str | None,
    ) -> None:
        """One ledger row per call the provider answered, then the day check.

        Exactly one row, whatever the caller does with the result: a response
        that violates its schema was still paid for, and a re-ask is a second
        call with a second row. Double counting here would make the ceiling
        fire early, and skipping the violation row would make it fire late.
        """
        await self._record(
            ModelCallRecord(
                budget_scope=budget_scope,
                task_slot=slot,
                model=response.model,
                outcome=outcome,
                usage=usage,
                latency_ms=latency_ms,
                attempts=attempts,
                error_class=error_class,
                run_id=run_id,
                correlation_id=correlation_id,
            )
        )
        # Manual test 11 and MG-AC-5. The spend row is committed and the run
        # outcome is not, which is the window ADR 0008's separate commit
        # creates and crash_before_commit cannot reach.
        crash_if_armed(self._settings.fault_injection, FaultPoint.CRASH_MID_STEP)
        log.info(
            "model call settled",
            extra={
                "task_slot": str(slot),
                "model": response.model,
                "outcome": str(outcome),
                "attempts": attempts,
                "latency_ms": latency_ms,
            },
        )
        await self._check_daily_threshold()

    async def _dispatch(
        self,
        slot: TaskSlot,
        *,
        model: str,
        messages: list[ModelMessage],
        json_schema: dict,
        budget_scope: str,
        run_id: uuid.UUID | None,
        correlation_id: str | None,
        deadline: float | None,
    ) -> tuple[ModelResponse, int, int]:
        """M8 and M9. Bounded retries on transient classes only.

        Returns the raw response with the attempt count and the latency of the
        attempt that succeeded. Nothing is recorded here: the ledger row is
        written once, by _settle, after the caller knows whether the response
        satisfied its schema.
        """
        timeout = self._settings.model_timeout_seconds
        max_attempts = max(1, self._settings.model_max_attempts)
        attempt = 0

        while True:
            attempt += 1
            call_started = self._clock.now()
            try:
                response = await self._client.complete(
                    model=model,
                    messages=messages,
                    schema=json_schema,
                    schema_name=str(slot),
                    timeout=timeout,
                    max_output_tokens=self._settings.model_max_output_tokens,
                )
            except ModelTransientError as exc:
                if attempt >= max_attempts or not self._can_retry(attempt, deadline, timeout):
                    await self._fail(
                        slot,
                        model=model,
                        exc=exc,
                        attempts=attempt,
                        transient=True,
                        budget_scope=budget_scope,
                        run_id=run_id,
                        correlation_id=correlation_id,
                    )
                    raise
                delay = backoff_delay(
                    attempt,
                    self._settings.model_retry_schedule,
                    jitter=self._settings.model_retry_jitter,
                )
                log.warning(
                    "model call failed transiently, retrying",
                    extra={
                        "task_slot": str(slot),
                        "attempt": attempt,
                        "delay_s": round(delay, 2),
                        "error_class": type(exc).__name__,
                    },
                )
                await asyncio.sleep(delay)
                continue
            except ModelError as exc:
                # M8. No retry, one alert, and the configured value named in
                # the log, so a typo is obvious within one run. ModelAuthError
                # and ModelConfigError are subclasses, so this one clause is
                # every non-transient class.
                await self._fail(
                    slot,
                    model=model,
                    exc=exc,
                    attempts=attempt,
                    transient=False,
                    budget_scope=budget_scope,
                    run_id=run_id,
                    correlation_id=correlation_id,
                )
                raise

            latency_ms = int((self._clock.now() - call_started).total_seconds() * 1000)
            return response, attempt, latency_ms

    # ------------------------------------------------------------ helpers

    def _messages(self, system: str | None, prompt: str) -> list[ModelMessage]:
        messages = []
        if system:
            messages.append(ModelMessage(role="system", content=system))
        messages.append(ModelMessage(role="user", content=prompt))
        return messages

    def _can_retry(self, attempt: int, deadline: float | None, timeout: float) -> bool:
        """Would another attempt finish inside the step budget?

        ADR 0006 parameters 8 and 9 leave this arithmetic uncomfortably close:
        a 60 second timeout twice over plus the waits between them exceeds the
        120 second budget. Rather than quietly breaching it, a retry that
        cannot fit is not started and the transient failure surfaces, where
        the planner's own retry schedule picks it up.
        """
        if deadline is None:
            return True
        schedule = self._settings.model_retry_schedule or [0]
        base = schedule[min(attempt, len(schedule)) - 1]
        remaining = deadline - asyncio.get_running_loop().time()
        return remaining > base + timeout

    def _priced(self, response: ModelResponse) -> ModelUsage:
        """ADR 0008. The provider's number wins; the table is the fallback.

        Unknown is never recorded as zero. A genuinely free model reports zero
        and stays distinguishable, which MG-AC-4 asserts directly.
        """
        usage = response.usage
        if usage.cost_usd is not None:
            return usage
        fallback = price(response.model, tokens_in=usage.tokens_in, tokens_out=usage.tokens_out)
        if fallback is None:
            return ModelUsage(
                tokens_in=usage.tokens_in,
                tokens_out=usage.tokens_out,
                cost_usd=None,
                cost_source=CostSource.UNKNOWN,
            )
        return ModelUsage(
            tokens_in=usage.tokens_in,
            tokens_out=usage.tokens_out,
            cost_usd=fallback,
            cost_source=CostSource.TABLE,
        )

    async def _record(self, record: ModelCallRecord) -> None:
        """The ledger write, in its own transaction. See the module docstring."""
        now = self._clock.now()
        try:
            async with self._db.transaction() as conn:
                await insert_model_call(conn, record, now=now)
        except Exception:
            # A ledger that cannot be written is a serious condition, and the
            # money has already left the account either way. Losing the call
            # on top of losing the record would be worse.
            log.exception(
                "could not record model spend",
                extra={"task_slot": str(record.task_slot), "model": record.model},
            )

    async def _fail(
        self,
        slot: TaskSlot,
        *,
        model: str,
        exc: Exception,
        attempts: int,
        transient: bool,
        budget_scope: str,
        run_id: uuid.UUID | None,
        correlation_id: str | None,
    ) -> None:
        error_class = type(exc).__name__
        log.error(
            "model call failed",
            extra={
                "task_slot": str(slot),
                "model": model,
                "attempts": attempts,
                "transient": transient,
                "error_class": error_class,
            },
        )
        self._telemetry.emit(
            Event.MODEL_CALL_FAILED,
            {
                "task_slot": str(slot),
                "model": model,
                "error_class": error_class,
                "attempts": attempts,
                "transient": transient,
            },
        )
        await self._record(
            ModelCallRecord(
                budget_scope=budget_scope,
                task_slot=slot,
                model=model,
                outcome=CallOutcome.ERROR,
                attempts=attempts,
                error_class=error_class,
                run_id=run_id,
                correlation_id=correlation_id,
            )
        )
        if not transient and self._alerter is not None:
            # A bad key or a model identifier the account cannot reach is an
            # operator problem, and nothing else in the system will mention it.
            await self._alerter.raise_alert(
                AlertType.MODEL_CALL_FAILED,
                "Wiser: a model call failed permanently",
                f"Task slot {slot} on model {model} failed with {error_class}. "
                "Check WISER_OPENROUTER_API_KEY and the configured model identifiers.",
            )

    async def _check_daily_threshold(self) -> None:
        """M7. One email per day per threshold, not one per call."""
        if self._alerter is None:
            return
        now = self._clock.now()
        threshold = self._settings.daily_spend_alert_usd
        spent = await self.spend_today(now)
        if spent < threshold:
            return
        day = now.astimezone(self._settings.tz).date().isoformat()
        async with self._db.acquire() as conn:
            already = await get_state(conn, DAILY_SPEND_ALERTED_DAY)
        if already == day:
            return
        await self._alerter.raise_alert(
            AlertType.DAILY_SPEND,
            "Wiser: daily model spend threshold crossed",
            f"Spend on {day} reached {spent} USD against a {threshold} USD threshold. "
            "This is a warning, not a stop: the per-course ceiling is the control.",
        )
        self._telemetry.emit(
            Event.SPEND_THRESHOLD_ALERTED,
            {"day": day, "spend_usd": float(spent), "threshold_usd": float(threshold)},
        )
        async with self._db.transaction() as conn:
            await set_state(conn, DAILY_SPEND_ALERTED_DAY, day, now=now)

    def _local_day_bounds(self, now: datetime) -> tuple[datetime, datetime]:
        """Local midnight to local midnight.

        Built from the calendar date rather than by adding 24 hours, so a day
        that is 23 or 25 hours long across a DST transition is still one day.
        """
        local = now.astimezone(self._settings.tz)
        start = local.replace(hour=0, minute=0, second=0, microsecond=0)
        end = datetime.combine(local.date() + timedelta(days=1), start.timetz()).replace(
            tzinfo=self._settings.tz
        )
        return start, end

    async def close(self) -> None:
        await self._client.close()


def _first_error(exc: ValidationError) -> str:
    """One readable line, short enough to send back to a model."""
    errors = exc.errors()
    if not errors:
        return "unknown validation error"
    first = errors[0]
    location = ".".join(str(part) for part in first.get("loc", ()))
    return f"{location}: {first.get('msg', 'invalid')}"[:300]
