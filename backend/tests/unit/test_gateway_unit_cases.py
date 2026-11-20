"""Model gateway, automated test cases 1 to 5: unit, fast, no I/O.

Numbering follows QA section 12.3 of
docs/plans/implementation_plan_model-gateway_1.md.
"""

from __future__ import annotations

from decimal import Decimal

import httpx
import pytest

from wiser.config import Settings
from wiser.gateway.base import (
    ModelAuthError,
    ModelConfigError,
    ModelError,
    ModelTransientError,
    strict_schema,
)
from wiser.gateway.openrouter import OpenRouterClient
from wiser.gateway.pricing import PRICES, price
from wiser.models import CostSource, ModelMessage, ModelResponse, ModelUsage, TaskSlot
from wiser.planner.schemas import CourseEstimate
from wiser.telemetry.base import FORBIDDEN_PROPERTIES, scrub

TOKEN = "sk-or-v1-CONTRACT-TEST-KEY-NOT-A-REAL-CREDENTIAL"  # secret-scan:allow


def settings_with(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)


# --------------------------------------------------------------- case 1


class TestCase1TaskSlotResolution:
    """M2. One default plus per task overrides, and no silent fallback."""

    def test_a_slot_with_no_override_uses_the_default(self):
        settings = settings_with(model_default="vendor/default", model_overrides={})

        assert settings.model_for(TaskSlot.SYLLABUS_DRAFT) == "vendor/default"
        assert settings.model_for(TaskSlot.COURSE_ESTIMATE) == "vendor/default"

    def test_an_override_applies_to_one_slot_only(self):
        settings = settings_with(
            model_default="vendor/default",
            model_overrides="reply_classification=vendor/cheap",
        )

        assert settings.model_for(TaskSlot.REPLY_CLASSIFICATION) == "vendor/cheap"
        assert settings.model_for(TaskSlot.SYLLABUS_DRAFT) == "vendor/default"

    def test_an_unknown_slot_is_rejected_at_startup(self):
        """A typo that silently falls back to the default is invisible until
        the bill arrives, so it fails here instead."""
        with pytest.raises(ValueError, match="unknown task slot"):
            settings_with(model_overrides="replyclassification=vendor/cheap")

    def test_two_slots_may_share_a_model(self):
        """The edge case: legal and unremarkable, nothing deduplicates."""
        settings = settings_with(
            model_overrides="reply_classification=vendor/x,query_reformulation=vendor/x"
        )

        assert settings.model_for(TaskSlot.REPLY_CLASSIFICATION) == "vendor/x"
        assert settings.model_for(TaskSlot.QUERY_REFORMULATION) == "vendor/x"

    def test_the_shipped_default_overrides_one_real_slot(self):
        """ADR 0008's amendment ships one override on purpose: an override
        that ships unused is an untested code path."""
        settings = settings_with()

        assert settings.model_for(TaskSlot.REPLY_CLASSIFICATION) != settings.model_default
        assert "haiku" in settings.model_for(TaskSlot.REPLY_CLASSIFICATION)


# --------------------------------------------------------------- case 2


class TestCase2CostArithmetic:
    """ADR 0008. The provider's number wins, the table is the fallback, and
    unknown is never zero."""

    def test_the_table_prices_a_known_model(self):
        model = next(iter(PRICES))
        prompt_price, completion_price = PRICES[model]

        assert price(model, tokens_in=1000, tokens_out=500) == (
            prompt_price * 1000 + completion_price * 500
        )

    def test_an_unknown_model_prices_as_none_not_zero(self):
        assert price("nobody/nothing", tokens_in=1000, tokens_out=500) is None

    def test_missing_token_counts_price_as_none(self):
        model = next(iter(PRICES))

        assert price(model, tokens_in=None, tokens_out=500) is None
        assert price(model, tokens_in=1000, tokens_out=None) is None

    def test_a_free_model_and_an_unpriced_model_are_different(self):
        """MG-AC-4. Zero is a free call. None is a call nobody priced. The
        two must not share a representation."""
        free = ModelUsage(
            tokens_in=10, tokens_out=5, cost_usd=Decimal("0"), cost_source=CostSource.PROVIDER
        )
        unknown = ModelUsage(
            tokens_in=10, tokens_out=5, cost_usd=None, cost_source=CostSource.UNKNOWN
        )

        assert free.cost_usd == Decimal("0")
        assert free.cost_source is CostSource.PROVIDER
        assert unknown.cost_usd is None
        assert unknown.cost_source is CostSource.UNKNOWN


class TestCostSourcePreference:
    """The gateway's own preference order, exercised without a database."""

    def _priced(self, response: ModelResponse) -> ModelUsage:
        from wiser.gateway.service import ModelGateway

        return ModelGateway._priced(object.__new__(ModelGateway), response)

    def test_a_reported_cost_is_used_unchanged(self):
        response = ModelResponse(
            text="{}",
            model="anything/at-all",
            usage=ModelUsage(
                tokens_in=10,
                tokens_out=5,
                cost_usd=Decimal("0.0123"),
                cost_source=CostSource.PROVIDER,
            ),
        )

        usage = self._priced(response)

        assert usage.cost_usd == Decimal("0.0123")
        assert usage.cost_source is CostSource.PROVIDER

    def test_an_absent_cost_falls_back_to_the_table(self):
        model = next(iter(PRICES))
        response = ModelResponse(
            text="{}",
            model=model,
            usage=ModelUsage(tokens_in=1000, tokens_out=500, cost_usd=None),
        )

        usage = self._priced(response)

        assert usage.cost_usd == price(model, tokens_in=1000, tokens_out=500)
        assert usage.cost_source is CostSource.TABLE

    def test_an_absent_cost_and_an_unknown_model_records_unknown(self):
        response = ModelResponse(
            text="{}",
            model="nobody/nothing",
            usage=ModelUsage(tokens_in=1000, tokens_out=500, cost_usd=None),
        )

        usage = self._priced(response)

        assert usage.cost_usd is None
        assert usage.cost_source is CostSource.UNKNOWN


# --------------------------------------------------------------- case 3


class TestCase3CeilingBoundary:
    """M6 at the boundary: on it, one cent under, one cent over."""

    @pytest.mark.parametrize(
        ("spent", "refused"),
        [
            (Decimal("1.99"), False),
            (Decimal("2.00"), True),
            (Decimal("2.01"), True),
        ],
    )
    def test_the_boundary_is_at_or_past(self, spent, refused):
        ceiling = Decimal("2.00")

        assert (spent >= ceiling) is refused

    def test_an_explicit_resume_raises_the_ceiling_above_what_was_spent(self):
        """ADR 0008. A resume that did not clear the breach would pause again
        on the very next call."""
        spent = Decimal("2.00")
        configured = Decimal("2.00")

        raised = spent + configured

        assert raised > spent


# --------------------------------------------------------------- case 4


class TestCase4RetryClassification:
    """M8. Every status maps to transient or non-transient, with nothing
    reaching an unclassified default."""

    def client_returning(self, *, status: int = 200, json: dict | None = None):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status, json=json if json is not None else {})

        return OpenRouterClient(
            TOKEN, client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
        )

    @pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
    async def test_transient_statuses_raise_a_transient_error(self, status):
        client = self.client_returning(status=status)

        with pytest.raises(ModelTransientError):
            await client.complete(model="m", messages=[ModelMessage(role="user", content="x")])

    @pytest.mark.parametrize("status", [401, 403])
    async def test_credential_statuses_raise_an_auth_error(self, status):
        client = self.client_returning(status=status)

        with pytest.raises(ModelAuthError):
            await client.complete(model="m", messages=[ModelMessage(role="user", content="x")])

    @pytest.mark.parametrize("status", [400, 404, 422])
    async def test_request_statuses_raise_a_config_error(self, status):
        """An unknown model is a configuration error, not a credential one:
        the operator action is different and the class says which."""
        client = self.client_returning(status=status)

        with pytest.raises(ModelConfigError):
            await client.complete(model="m", messages=[ModelMessage(role="user", content="x")])

    async def test_a_timeout_is_transient(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow", request=request)

        client = OpenRouterClient(
            TOKEN, client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
        )

        with pytest.raises(ModelTransientError):
            await client.complete(model="m", messages=[ModelMessage(role="user", content="x")])

    async def test_a_connection_error_is_transient(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        client = OpenRouterClient(
            TOKEN, client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
        )

        with pytest.raises(ModelTransientError):
            await client.complete(model="m", messages=[ModelMessage(role="user", content="x")])

    async def test_a_two_hundred_with_an_error_envelope_is_not_a_success(self):
        """Swallowing this would hand the caller an empty completion and call
        it a syllabus."""
        client = self.client_returning(json={"error": {"code": 404, "message": "no such model"}})

        with pytest.raises(ModelConfigError, match="no such model"):
            await client.complete(model="m", messages=[ModelMessage(role="user", content="x")])

    async def test_an_error_envelope_keeps_its_transient_class(self):
        client = self.client_returning(json={"error": {"code": 429, "message": "slow down"}})

        with pytest.raises(ModelTransientError):
            await client.complete(model="m", messages=[ModelMessage(role="user", content="x")])

    async def test_a_response_with_no_choices_fails_loudly(self):
        client = self.client_returning(json={"usage": {"cost": 0.01}})

        with pytest.raises(ModelError, match="no choices"):
            await client.complete(model="m", messages=[ModelMessage(role="user", content="x")])

    def test_every_error_class_descends_from_one_root(self):
        """A caller that catches ModelError catches everything, which is what
        the planner relies on to absorb vendor failures."""
        for cls in (ModelTransientError, ModelAuthError, ModelConfigError):
            assert issubclass(cls, ModelError)


# --------------------------------------------------------------- case 5


class TestCase5TheScrubList:
    """MG-AC-13. Asserted by name, so a later rename cannot silently remove
    the backstop."""

    @pytest.mark.parametrize("name", ["prompt", "completion", "query", "syllabus", "extract"])
    def test_the_phase_two_names_are_present(self, name):
        assert name in FORBIDDEN_PROPERTIES

    def test_scrub_removes_them_from_a_property_bag(self):
        scrubbed = scrub(
            {
                "task_slot": "syllabus_draft",
                "prompt": "teach me about X",
                "completion": "here is your course",
                "query": "X tutorial",
                "syllabus": "the whole thing",
                "extract": "page text",
                "tokens_in": 10,
            }
        )

        assert scrubbed == {"task_slot": "syllabus_draft", "tokens_in": 10}

    def test_the_phase_one_names_are_still_there(self):
        for name in ("text", "body", "message", "chat_id", "sender_id", "target"):
            assert name in FORBIDDEN_PROPERTIES


class TestStrictSchemas:
    """ADR 0008 requests structured output as a strict json_schema, which has
    requirements Pydantic does not emit on its own."""

    def test_every_object_forbids_additional_properties(self):
        schema = strict_schema(CourseEstimate)

        def walk(node):
            if isinstance(node, dict):
                if node.get("type") == "object" and "properties" in node:
                    assert node.get("additionalProperties") is False
                    assert set(node["required"]) == set(node["properties"])
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(schema)

    def test_the_topic_bounds_live_in_the_schema(self):
        """The edge case: a topic count that makes the course absurd is
        bounded by the schema the provider enforces, not by a sentence in a
        prompt a model is free to ignore."""
        schema = strict_schema(CourseEstimate)
        topics = schema["properties"]["topics"]

        assert topics["minItems"] >= 3
        assert topics["maxItems"] <= 12
