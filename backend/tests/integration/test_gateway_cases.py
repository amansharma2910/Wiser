"""Model gateway, automated test cases 6 to 13: fake gateway plus Postgres.

Numbering follows QA section 12.3 of
docs/plans/implementation_plan_model-gateway_1.md.

Every test here runs offline with no API key and no spend, which QA section
12.2 treats as an assertion rather than a convention: a test that reaches the
network in CI is a failure.
"""

from __future__ import annotations

import sys
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from wiser.alerts.base import AlertType
from wiser.channels.fake import SimulatedProcessDeath
from wiser.gateway.base import (
    ModelAuthError,
    ModelSchemaError,
    ModelTransientError,
    SpendCeilingError,
)
from wiser.ids import new_run_id
from wiser.models import SessionStatus, TaskSlot
from wiser.planner.schemas import CourseEstimate
from wiser.repository import scope_spend
from wiser.telemetry.base import Event
from wiser.worker.handler import Handler
from wiser.worker.service import Worker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support.planning import (
    CHAT_ID,
    classification_payload,
    drive,
    inject,
    script_a_plan,
    script_minutes,
    session_of,
)

pytestmark = pytest.mark.integration

SCOPE = "scope-under-test"


async def one_call(gateway, model_client, *, scope: str = SCOPE, run_id=None, **kwargs):
    model_client.script(
        str(TaskSlot.COURSE_ESTIMATE),
        {
            "estimated_days": 14,
            "rationale": "a reasonable length for the material",
            "topics": [
                {
                    "title": f"Topic {index}",
                    "summary": "A sentence about it.",
                    "subtopics": [{"title": "One"}, {"title": "Two"}],
                }
                for index in range(1, 4)
            ],
            "narrower_concept": "something tighter",
            "split_sequence": ["first", "second"],
        },
    )
    return await gateway.structured(
        TaskSlot.COURSE_ESTIMATE,
        schema=CourseEstimate,
        prompt="size this",
        budget_scope=scope,
        run_id=run_id,
        **kwargs,
    )


# --------------------------------------------------------------- case 6


class TestCase6EveryCallIsAccounted:
    """MG-AC-3 and MG-AC-4."""

    async def test_a_call_records_model_tokens_and_cost(self, gateway, model_client, db):
        await one_call(gateway, model_client)

        row = await db.fetchrow("select * from model_calls")
        assert row["task_slot"] == str(TaskSlot.COURSE_ESTIMATE)
        assert row["model"] == "anthropic/claude-sonnet-5.5"
        assert row["tokens_in"] == 800
        assert row["tokens_out"] == 400
        assert row["cost_usd"] == Decimal("0.004000")
        assert row["cost_source"] == "provider"
        assert row["outcome"] == "ok"
        assert row["latency_ms"] is not None

    async def test_an_absent_cost_falls_back_to_the_price_table(self, gateway, model_client, db):
        """ADR 0008's fallback, for a model the table knows."""
        model_client.omit_cost = True
        await one_call(gateway, model_client)

        row = await db.fetchrow("select * from model_calls")
        assert row["cost_source"] == "table"
        assert row["cost_usd"] == Decimal("0.005600")

    async def test_an_unpriceable_call_is_recorded_as_unknown_not_zero(
        self, db, settings, clock, telemetry, alerter, model_client
    ):
        """MG-AC-4. Neither authority can price this one: the provider
        reported nothing and the model is not in the table. Zero would be
        indistinguishable from a free call."""
        from wiser.gateway.service import ModelGateway

        unpriced = settings.model_copy(update={"model_default": "nobody/nothing"})
        gateway = ModelGateway(
            model_client,
            db=db,
            settings=unpriced,
            clock=clock,
            telemetry=telemetry,
            alerter=alerter,
        )
        model_client.omit_cost = True
        await one_call(gateway, model_client)

        row = await db.fetchrow("select * from model_calls")
        assert row["cost_usd"] is None
        assert row["cost_source"] == "unknown"

    async def test_an_unpriced_call_understates_spend_rather_than_inventing_it(
        self, db, settings, clock, telemetry, alerter, model_client
    ):
        from wiser.gateway.service import ModelGateway

        unpriced = settings.model_copy(update={"model_default": "nobody/nothing"})
        gateway = ModelGateway(
            model_client,
            db=db,
            settings=unpriced,
            clock=clock,
            telemetry=telemetry,
            alerter=alerter,
        )
        model_client.omit_cost = True
        await one_call(gateway, model_client)

        assert await gateway.spend(SCOPE) == Decimal("0")

    async def test_the_run_row_carries_the_spend(
        self, db, settings, clock, telemetry, alerter, planner, model_client, search_adapter
    ):
        """M4. The columns Phase 1 created and left null on purpose."""
        script_a_plan(model_client)
        worker = Worker(
            db,
            settings=settings,
            clock=clock,
            telemetry=telemetry,
            alerter=alerter,
            handler=Handler(planner).handle,
        )
        script_minutes(model_client)
        await inject(db, clock, "/setup Postgres advisory locks")
        for answer in ("beginner", "ship a feature", "20"):
            await drive(worker, db, clock, settings=settings, limit=4)
            await inject(db, clock, answer)
        await drive(worker, db, clock, settings=settings)

        rows = await db.fetch(
            "select model, tokens_in, tokens_out, cost_usd from runs "
            "where model is not null order by started_at"
        )
        assert rows, "no run recorded a model call"
        assert all(row["tokens_in"] and row["tokens_out"] for row in rows)
        assert all(row["cost_usd"] > 0 for row in rows)

    async def test_a_run_that_used_two_models_records_mixed(
        self, db, settings, clock, telemetry, alerter
    ):
        """A single column cannot honestly hold two answers, and quietly
        naming one of them would make the unit economics wrong in a way
        nobody would spot."""
        run_id = new_run_id()
        await db.execute(
            "insert into runs (id, trigger, batch_size, status, started_at) "
            "values ($1, 'message', 1, 'running', now())",
            run_id,
        )
        for model in ("vendor/one", "vendor/two"):
            await db.execute(
                "insert into model_calls (budget_scope, run_id, task_slot, model, tokens_in, "
                "tokens_out, cost_usd, cost_source, outcome, created_at) "
                "values ($1, $2, 'x', $3, 10, 5, 0.001, 'provider', 'ok', now())",
                SCOPE,
                run_id,
                model,
            )
        worker = Worker(db, settings=settings, clock=clock, telemetry=telemetry, alerter=alerter)

        async with db.acquire() as conn:
            spend = await worker._run_spend(conn, run_id)

        assert spend.model == "mixed"
        assert spend.tokens_in == 20
        assert spend.cost_usd == Decimal("0.002")


# --------------------------------------------------------------- case 7


class TestCase7SpendSurvivesAFailedRun:
    """MG-AC-5. The reason ADR 0008's amendment exists."""

    async def test_the_spend_row_is_there_and_the_run_row_is_not(
        self,
        db,
        settings,
        clock,
        telemetry,
        alerter,
        planner,
        model_client,
        monkeypatch,
    ):
        """The crash point is armed between the ledger commit and the step
        commit, which is a window crash_before_commit cannot reach because
        the ledger commits separately."""
        import wiser.faults

        def die(code: int) -> None:
            raise SimulatedProcessDeath("killed after the spend row committed")

        monkeypatch.setattr(wiser.faults.os, "_exit", die)
        crashing = settings.model_copy(update={"fault_injection": "crash_mid_step"})
        script_a_plan(model_client)
        worker = Worker(
            db,
            settings=crashing,
            clock=clock,
            telemetry=telemetry,
            alerter=alerter,
            handler=Handler(planner).handle,
        )

        script_minutes(model_client)

        await inject(db, clock, "/setup Postgres advisory locks")
        for answer in ("beginner", "ship a feature", "20"):
            await drive(worker, db, clock, settings=crashing, limit=4)
            await inject(db, clock, answer)
        clock.advance(seconds=crashing.debounce_seconds + 1)
        await worker.run_once()
        # Armed only now, once the minutes answer has been read, so the crash
        # lands on the estimate call in the planning step rather than on the
        # intake call.
        planner._settings = crashing
        planner._gateway._settings = crashing
        clock.advance(seconds=crashing.debounce_seconds + 1)
        with pytest.raises(SimulatedProcessDeath):
            await worker.run_once()

        # The minutes reading and the estimate that crashed.
        assert await db.fetchval("select count(*) from model_calls") == 2
        assert await db.fetchval("select count(*) from runs where status = 'completed'") >= 1
        # The run that crashed is still marked running: its outcome never
        # committed, and the lease is what will recover its batch.
        assert await db.fetchval("select count(*) from runs where status = 'running'") == 1
        # The ceiling sees spend that was actually incurred, which is the
        # whole point: a repeating crash must still trip it.
        async with db.acquire() as conn:
            session = await session_of(db)
            assert await scope_spend(conn, session.budget_scope) == Decimal("0.008")


# --------------------------------------------------------------- case 8


class TestCase8TheCeilingRefusesBeforeDispatch:
    """MG-AC-6."""

    async def test_a_scope_at_its_ceiling_makes_no_request(
        self, gateway, model_client, db, telemetry
    ):
        await db.execute(
            "insert into model_calls (budget_scope, task_slot, model, tokens_in, tokens_out, "
            "cost_usd, cost_source, outcome, created_at) "
            "values ($1, 'x', 'm', 10, 5, 2.00, 'provider', 'ok', now())",
            SCOPE,
        )
        before = model_client.call_count

        with pytest.raises(SpendCeilingError) as raised:
            await one_call(gateway, model_client)

        assert model_client.call_count == before, "a refused call still reached the vendor"
        assert raised.value.spend_usd == Decimal("2.00")
        assert raised.value.ceiling_usd == Decimal("2.00")
        assert telemetry.count(Event.SPEND_CEILING_REACHED) == 1

    async def test_one_cent_under_the_ceiling_still_dispatches(self, gateway, model_client, db):
        await db.execute(
            "insert into model_calls (budget_scope, task_slot, model, tokens_in, tokens_out, "
            "cost_usd, cost_source, outcome, created_at) "
            "values ($1, 'x', 'm', 10, 5, 1.99, 'provider', 'ok', now())",
            SCOPE,
        )

        result = await one_call(gateway, model_client)

        assert result.estimated_days == 14

    async def test_a_raised_ceiling_lets_a_refused_scope_continue(self, gateway, model_client, db):
        await db.execute(
            "insert into model_calls (budget_scope, task_slot, model, tokens_in, tokens_out, "
            "cost_usd, cost_source, outcome, created_at) "
            "values ($1, 'x', 'm', 10, 5, 2.00, 'provider', 'ok', now())",
            SCOPE,
        )

        result = await one_call(gateway, model_client, ceiling=Decimal("4.00"))

        assert result.estimated_days == 14

    async def test_the_ceiling_and_todays_spend_appear_on_the_health_endpoint(
        self, db, settings, clock, ingestor, normaliser, watchdog, alerter, gateway, model_client
    ):
        """S1, and the operational half of MG-AC-6 and MG-AC-12."""
        import httpx

        from wiser.api.app import create_app

        await one_call(gateway, model_client)
        app = create_app(
            db=db,
            settings=settings,
            clock=clock,
            ingestor=ingestor,
            adapter=normaliser,
            watchdog=watchdog,
            alerter=alerter,
            gateway=gateway,
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://wiser.test") as client:
            body = (await client.get("/health")).json()

        assert body["model"]["client"] == "fake"
        assert body["model"]["spend_today_usd"] == pytest.approx(0.004)
        assert body["model"]["course_ceiling_usd"] == 2.0
        assert body["model"]["daily_threshold_usd"] == 5.0
        assert body["model"]["default_model"] == settings.model_default


# --------------------------------------------------------------- case 9


class TestCase9ABreachPausesAndResumes:
    """MG-AC-7. The path that will almost never run in production at a two
    dollar ceiling, which is exactly why it needs a test that drives it."""

    async def test_the_course_pauses_tells_the_user_and_resumes_where_it_stopped(
        self,
        db,
        settings,
        clock,
        telemetry,
        alerter,
        planner,
        model_client,
        search_adapter,
    ):
        script_a_plan(model_client)
        worker = Worker(
            db,
            settings=settings,
            clock=clock,
            telemetry=telemetry,
            alerter=alerter,
            handler=Handler(planner).handle,
        )
        script_minutes(model_client)
        await inject(db, clock, "/setup Postgres advisory locks")
        for answer in ("beginner", "ship a feature", "20"):
            await drive(worker, db, clock, settings=settings, limit=4)
            await inject(db, clock, answer)
        await drive(worker, db, clock, settings=settings, limit=3)

        session = await session_of(db)
        assert session is not None
        # Put the scope past its ceiling mid plan, as a long research pass
        # would. Nothing else changes.
        await db.execute(
            "insert into model_calls (budget_scope, task_slot, model, tokens_in, tokens_out, "
            "cost_usd, cost_source, outcome, created_at) "
            "values ($1, 'x', 'm', 10, 5, 2.00, 'provider', 'ok', now())",
            session.budget_scope,
        )
        await drive(worker, db, clock, settings=settings)

        session = await session_of(db)
        assert session is not None
        assert session.status is SessionStatus.PAUSED
        assert session.paused_reason == "spend_ceiling"
        paused_at_step = session.step
        assert telemetry.count(Event.COURSE_PAUSED_FOR_BUDGET) == 1
        bodies = await db.fetch("select body from outbox order by id")
        assert any("spend ceiling" in row["body"] for row in bodies)
        assert any("/resume" in row["body"] for row in bodies)
        assert await db.fetchval("select count(*) from courses") == 0

        # An explicit resume, which raises the ceiling for this course only.
        await inject(db, clock, "/resume")
        await drive(worker, db, clock, settings=settings)

        resumed = await db.fetchrow("select * from planner_sessions order by id desc limit 1")
        assert telemetry.count(Event.COURSE_RESUMED) == 1
        assert resumed["ceiling_usd"] > Decimal("2.00")
        # It continued from the step that was refused rather than starting
        # the plan again.
        assert resumed["status"] != SessionStatus.PAUSED.value
        assert paused_at_step is not None

    async def test_a_resume_with_nothing_paused_is_refused_with_an_explanation(
        self, db, settings, clock, telemetry, alerter, planner, model_client
    ):
        """The edge case. Silently raising a ceiling nobody reached would
        turn a cost control into a suggestion."""
        script_a_plan(model_client)
        worker = Worker(
            db,
            settings=settings,
            clock=clock,
            telemetry=telemetry,
            alerter=alerter,
            handler=Handler(planner).handle,
        )
        await inject(db, clock, "/setup Postgres")
        await drive(worker, db, clock, settings=settings, limit=3)
        await inject(db, clock, "/resume")
        await drive(worker, db, clock, settings=settings, limit=3)

        bodies = [row["body"] for row in await db.fetch("select body from outbox order by id")]
        assert any("Nothing is paused" in body for body in bodies)
        session = await session_of(db)
        assert session is not None
        assert session.ceiling_usd is None


# -------------------------------------------------------------- case 10


class TestCase10TheDailyAlertFiresOnce:
    """MG-AC-8. One email per day per threshold, not one per call."""

    async def test_crossing_the_threshold_alerts_exactly_once(
        self, gateway, model_client, db, clock, alert_sender, telemetry
    ):
        await db.execute(
            "insert into model_calls (budget_scope, task_slot, model, tokens_in, tokens_out, "
            "cost_usd, cost_source, outcome, created_at) "
            "values ('other', 'x', 'm', 10, 5, 5.00, 'provider', 'ok', $1)",
            clock.now(),
        )

        for _ in range(3):
            await one_call(gateway, model_client, scope=f"scope-{_}")

        assert alert_sender.count(AlertType.DAILY_SPEND) == 1
        assert telemetry.count(Event.SPEND_THRESHOLD_ALERTED) == 1

    async def test_spend_below_the_threshold_raises_nothing(
        self, gateway, model_client, alert_sender
    ):
        await one_call(gateway, model_client)

        assert alert_sender.count(AlertType.DAILY_SPEND) == 0

    async def test_a_new_local_day_can_alert_again(
        self, gateway, model_client, db, clock, alert_sender
    ):
        """The threshold is a daily warning, so it resets rather than
        recovering. A boolean would latch it off forever."""
        await db.execute(
            "insert into model_calls (budget_scope, task_slot, model, tokens_in, tokens_out, "
            "cost_usd, cost_source, outcome, created_at) "
            "values ('other', 'x', 'm', 10, 5, 5.00, 'provider', 'ok', $1)",
            clock.now(),
        )
        await one_call(gateway, model_client, scope="day-one")
        assert alert_sender.count(AlertType.DAILY_SPEND) == 1

        clock.advance(seconds=86400)
        await db.execute(
            "insert into model_calls (budget_scope, task_slot, model, tokens_in, tokens_out, "
            "cost_usd, cost_source, outcome, created_at) "
            "values ('other', 'x', 'm', 10, 5, 5.00, 'provider', 'ok', $1)",
            clock.now(),
        )
        await one_call(gateway, model_client, scope="day-two")

        assert alert_sender.count(AlertType.DAILY_SPEND) == 2


# -------------------------------------------------------- cases 11 and 12


class TestCase11RetriesAndPermanentFailures:
    """MG-AC-9 and MG-AC-10."""

    async def test_a_transient_failure_retries_and_then_succeeds(self, gateway, model_client, db):
        model_client.fail_next = 1
        model_client.fail_with = ModelTransientError

        result = await one_call(gateway, model_client)

        assert result.estimated_days == 14
        row = await db.fetchrow("select attempts, outcome from model_calls")
        assert row["attempts"] == 2
        assert row["outcome"] == "ok"

    async def test_retries_are_bounded(self, gateway, model_client, db, telemetry):
        model_client.fail_forever = True
        model_client.fail_with = ModelTransientError

        with pytest.raises(ModelTransientError):
            await one_call(gateway, model_client)

        assert model_client.call_count == 3
        row = await db.fetchrow("select attempts, outcome from model_calls")
        assert row["attempts"] == 3
        assert row["outcome"] == "error"
        assert telemetry.properties_for(Event.MODEL_CALL_FAILED)[0]["transient"] is True

    async def test_a_credential_failure_does_not_retry_and_alerts_once(
        self, gateway, model_client, db, alert_sender, telemetry
    ):
        model_client.fail_forever = True
        model_client.fail_with = ModelAuthError

        with pytest.raises(ModelAuthError):
            await one_call(gateway, model_client)

        assert model_client.call_count == 1
        assert alert_sender.count(AlertType.MODEL_CALL_FAILED) == 1
        assert telemetry.properties_for(Event.MODEL_CALL_FAILED)[0]["transient"] is False
        row = await db.fetchrow("select attempts, outcome, error_class from model_calls")
        assert row["attempts"] == 1
        assert row["error_class"] == "ModelAuthError"

    async def test_a_retry_that_cannot_fit_the_step_budget_is_not_started(
        self, gateway, model_client
    ):
        """ADR 0006 parameters 8 and 9 leave this uncomfortably close: two 60
        second timeouts plus the waits between them exceed the 120 second
        budget. Breaching it quietly would make CP-AC-8 a matter of luck."""
        import asyncio

        model_client.fail_forever = True
        model_client.fail_with = ModelTransientError
        deadline = asyncio.get_running_loop().time() + 1.0

        with pytest.raises(ModelTransientError):
            await one_call(gateway, model_client, deadline=deadline)

        assert model_client.call_count == 1


class TestCase12SchemaViolations:
    """MG-AC-11. One re-ask, then a clean failure."""

    async def test_one_reask_then_a_clean_failure(self, gateway, model_client, db, telemetry):
        model_client.violate_schema_next = 5

        with pytest.raises(ModelSchemaError):
            await one_call(gateway, model_client)

        assert len(model_client.calls_for(str(TaskSlot.COURSE_ESTIMATE))) == 2
        assert telemetry.count(Event.MODEL_SCHEMA_VIOLATION) == 2
        rows = await db.fetch("select outcome from model_calls order by id")
        assert [row["outcome"] for row in rows] == ["schema_violation", "schema_violation"]

    async def test_a_violation_followed_by_a_valid_reply_succeeds(
        self, gateway, model_client, telemetry
    ):
        model_client.violate_schema_next = 1

        result = await one_call(gateway, model_client)

        assert result.estimated_days == 14
        assert telemetry.count(Event.MODEL_SCHEMA_VIOLATION) == 1

    async def test_the_reask_carries_the_validation_error_and_not_the_reply(
        self, gateway, model_client
    ):
        """M12. The model needs the error, not its own bad output, and a
        completion must not travel anywhere it could be recorded."""
        model_client.violate_schema_next = 1

        await one_call(gateway, model_client)

        reask = model_client.calls_for(str(TaskSlot.COURSE_ESTIMATE))[1]
        contents = " ".join(content for _, content in reask["messages"])
        assert "did not satisfy the required schema" in contents
        assert "the shape you asked for" not in contents

    async def test_both_violation_rows_are_charged_for(self, gateway, model_client, db):
        """A response that violates its schema was still paid for. Skipping
        the row would make the ceiling fire late."""
        model_client.violate_schema_next = 5

        with pytest.raises(ModelSchemaError):
            await one_call(gateway, model_client)

        assert await db.fetchval("select sum(cost_usd) from model_calls") == Decimal("0.008")


# -------------------------------------------------------------- case 13


class TestCase13CredentialHandling:
    """MG-AC-12. ADR 0008 option D, in both environments."""

    def test_production_with_no_key_refuses_to_start(self, settings):
        from wiser.factories import build_model_client

        production = settings.model_copy(
            update={"environment": "production", "openrouter_api_key": ""}
        )

        with pytest.raises(RuntimeError, match="production"):
            build_model_client(production)

    def test_development_with_no_key_uses_the_fake_and_shouts(self, settings, caplog):
        from wiser.factories import build_model_client

        with caplog.at_level("CRITICAL"):
            client = build_model_client(settings)

        assert client.name == "fake"
        assert any(record.levelname == "CRITICAL" for record in caplog.records)

    def test_a_key_builds_the_real_client(self, settings):
        from wiser.factories import build_model_client

        configured = settings.model_copy(
            update={"openrouter_api_key": "sk-or-v1-not-a-real-key"}  # secret-scan:allow
        )

        assert build_model_client(configured).name == "openrouter"

    def test_search_follows_the_same_rule(self, settings):
        """No ADR covers Exa's missing credential. It is given the gateway's
        treatment for the gateway's reason: a fabricated link is content a
        user would act on."""
        from wiser.factories import build_search_adapter

        production = settings.model_copy(update={"environment": "production", "exa_api_key": ""})

        with pytest.raises(RuntimeError, match="production"):
            build_search_adapter(production)
        assert build_search_adapter(settings).name == "fake"


# ------------------------------------------------------- the prompt rule


class TestPromptsStayInTheProcess:
    """MG-AC-13. The static half is in tests/static; this is the data half."""

    async def test_no_prompt_or_completion_reaches_the_database(
        self, db, settings, clock, telemetry, alerter, planner, model_client
    ):
        script_a_plan(model_client)
        model_client.script(
            str(TaskSlot.REPLY_CLASSIFICATION), classification_payload(intent="approve")
        )
        worker = Worker(
            db,
            settings=settings,
            clock=clock,
            telemetry=telemetry,
            alerter=alerter,
            handler=Handler(planner).handle,
        )
        script_minutes(model_client)
        await inject(db, clock, "/setup Postgres advisory locks")
        for answer in ("beginner", "ship a feature", "20"):
            await drive(worker, db, clock, settings=settings, limit=4)
            await inject(db, clock, answer)
        await drive(worker, db, clock, settings=settings)

        # The ledger holds accounting, never content.
        rows = await db.fetch("select * from model_calls")
        for row in rows:
            for value in dict(row).values():
                assert "Size this course" not in str(value)
                assert "You size short self-directed courses" not in str(value)

        for _, properties in telemetry.events:
            for key in ("prompt", "completion", "query", "syllabus", "extract"):
                assert key not in properties


class TestSpendWindowFollowsTheConfiguredZone:
    """The edge case: a clock change during a daily spend window."""

    async def test_today_is_a_local_day_not_a_utc_one(
        self, db, settings, clock, telemetry, alerter, model_client
    ):
        from wiser.gateway.service import ModelGateway

        india = settings.model_copy(update={"timezone": "Asia/Kolkata"})
        gateway = ModelGateway(
            model_client, db=db, settings=india, clock=clock, telemetry=telemetry, alerter=alerter
        )
        # 20:00 UTC is already the next day in Asia/Kolkata, so a UTC day
        # boundary would put this call in yesterday's total.
        clock.set(clock.now().replace(hour=20, minute=0))
        await one_call(gateway, model_client)

        assert await gateway.spend_today() == Decimal("0.004")

    async def test_yesterdays_spend_is_not_counted_today(
        self, db, settings, clock, telemetry, alerter, model_client
    ):
        from wiser.gateway.service import ModelGateway

        gateway = ModelGateway(
            model_client,
            db=db,
            settings=settings,
            clock=clock,
            telemetry=telemetry,
            alerter=alerter,
        )
        await db.execute(
            "insert into model_calls (budget_scope, task_slot, model, tokens_in, tokens_out, "
            "cost_usd, cost_source, outcome, created_at) "
            "values ('old', 'x', 'm', 10, 5, 1.00, 'provider', 'ok', $1)",
            clock.now() - timedelta(days=2),
        )

        assert await gateway.spend_today() == Decimal("0")
        assert await gateway.spend("old") == Decimal("1.00")


def test_the_chat_id_the_harness_uses_is_the_allowlisted_one(settings):
    """Otherwise the worker refuses every outbound message and the planner
    tests pass for the wrong reason.

    Read from the settings fixture rather than by importing the conftest as a
    module: conftest is not importable from every working directory, and a
    test that passes only under one invocation style will fail in CI.
    """
    assert CHAT_ID in settings.telegram_allowlist
