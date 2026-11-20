"""Contract tests for the two Phase 2 vendors.

Model gateway cases 14 to 17 and material researcher cases 14 to 17, from the
QA sections of their plans. These exist for the reason QA section 12.2 of the
gateway plan gives: "A test that passes because the fake gateway behaves
differently from OpenRouter is a failed test." Everything else in the Phase 2
suite runs against a fake. These run the production adapters against recorded
response bodies, through ``httpx.MockTransport``, and a failure here blocks
release even when every other test passes.

**Provenance, stated plainly.** The fixtures are built from each vendor's
documented response shape, which is the same basis the Phase 1 Bot API
fixtures used. They have not yet been captured from a live call, because no
OpenRouter or Exa credential exists yet. Re-recording them from the first real
call is part of the live verification both plans require, and until that has
happened these tests bound the shape rather than confirm it.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from wiser.gateway.base import (
    ModelAuthError,
    ModelConfigError,
    ModelError,
    ModelTransientError,
)
from wiser.gateway.openrouter import OpenRouterClient
from wiser.models import CostSource, ModelMessage
from wiser.planner.schemas import CourseEstimate
from wiser.research.base import SearchAuthError, SearchError, SearchTransientError
from wiser.research.exa import ExaAdapter

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
OPENROUTER_KEY = "sk-or-v1-CONTRACT-TEST-KEY-NOT-A-REAL-CREDENTIAL"  # secret-scan:allow
EXA_KEY = "CONTRACT-TEST-EXA-KEY-NOT-A-REAL-CREDENTIAL"  # secret-scan:allow


def fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text())


def openrouter(payload: dict[str, Any], *, status: int = 200) -> OpenRouterClient:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=payload)

    client = OpenRouterClient(
        OPENROUTER_KEY, client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    client.requests = seen  # type: ignore[attr-defined]
    return client


def exa(payload: dict[str, Any], *, status: int = 200) -> ExaAdapter:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=payload)

    adapter = ExaAdapter(EXA_KEY, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    adapter.requests = seen  # type: ignore[attr-defined]
    return adapter


MESSAGES = [ModelMessage(role="user", content="size this course")]


# ----------------------------------------------- gateway cases 14 and 15


class TestGatewayCase14ASuccessfulCompletion:
    """The usage object yields tokens and cost, which the whole accounting
    path rests on."""

    async def test_a_completion_parses(self):
        client = openrouter(fixture("openrouter_chat_completion.json"))

        response = await client.complete(model="anthropic/claude-sonnet-5.5", messages=MESSAGES)

        assert response.text.startswith("Advisory locks are application level locks")
        assert response.model == "anthropic/claude-sonnet-5.5"

    async def test_the_usage_object_yields_tokens_and_cost(self):
        client = openrouter(fixture("openrouter_chat_completion.json"))

        response = await client.complete(model="anthropic/claude-sonnet-5.5", messages=MESSAGES)

        assert response.usage.tokens_in == 812
        assert response.usage.tokens_out == 416
        assert response.usage.cost_usd == Decimal("0.0057824")
        assert response.usage.cost_source is CostSource.PROVIDER

    async def test_a_response_with_no_cost_is_unknown_rather_than_zero(self):
        client = openrouter(fixture("openrouter_no_cost.json"))

        response = await client.complete(model="anthropic/claude-sonnet-5.5", messages=MESSAGES)

        assert response.usage.cost_usd is None
        assert response.usage.cost_source is CostSource.UNKNOWN
        assert response.usage.tokens_in == 100

    async def test_the_request_asks_for_usage_accounting(self):
        """ADR 0008 makes the provider's number authoritative, so the field
        is requested rather than hoped for."""
        client = openrouter(fixture("openrouter_chat_completion.json"))

        await client.complete(model="anthropic/claude-sonnet-5.5", messages=MESSAGES)

        body = json.loads(client.requests[0].content)
        assert body["usage"] == {"include": True}
        assert body["model"] == "anthropic/claude-sonnet-5.5"

    async def test_the_credential_travels_in_the_authorization_header(self):
        client = openrouter(fixture("openrouter_chat_completion.json"))

        await client.complete(model="anthropic/claude-sonnet-5.5", messages=MESSAGES)

        assert client.requests[0].headers["authorization"] == f"Bearer {OPENROUTER_KEY}"


class TestGatewayCase15StructuredOutput:
    """A strict json_schema response parses into the validated object the
    planner persists."""

    async def test_a_structured_response_validates_against_its_schema(self):
        from wiser.gateway.base import strict_schema

        client = openrouter(fixture("openrouter_structured_response.json"))

        response = await client.complete(
            model="anthropic/claude-sonnet-5.5",
            messages=MESSAGES,
            schema=strict_schema(CourseEstimate),
            schema_name="course_estimate",
        )
        estimate = CourseEstimate.model_validate_json(response.text)

        assert estimate.estimated_days == 14
        assert len(estimate.topics) == 3
        assert estimate.topics[1].title == "Advisory locks"
        assert estimate.narrower_concept
        assert len(estimate.split_sequence) == 2

    async def test_the_request_carries_a_strict_schema(self):
        from wiser.gateway.base import strict_schema

        client = openrouter(fixture("openrouter_structured_response.json"))

        await client.complete(
            model="anthropic/claude-sonnet-5.5",
            messages=MESSAGES,
            schema=strict_schema(CourseEstimate),
            schema_name="course_estimate",
        )

        body = json.loads(client.requests[0].content)
        assert body["response_format"]["type"] == "json_schema"
        assert body["response_format"]["json_schema"]["strict"] is True
        assert body["response_format"]["json_schema"]["name"] == "course_estimate"

    async def test_structured_responses_are_costed_like_any_other(self):
        client = openrouter(fixture("openrouter_structured_response.json"))

        response = await client.complete(model="anthropic/claude-sonnet-5.5", messages=MESSAGES)

        assert response.usage.cost_usd == Decimal("0.009168")


# ----------------------------------------------- gateway cases 16 and 17


class TestGatewayCase16ErrorEnvelopes:
    """An error maps to the right class rather than being swallowed."""

    async def test_an_unauthorized_body_maps_to_the_auth_class(self):
        client = openrouter(fixture("openrouter_error_unauthorized.json"), status=401)

        with pytest.raises(ModelAuthError):
            await client.complete(model="anthropic/claude-sonnet-5.5", messages=MESSAGES)

    async def test_a_two_hundred_error_envelope_maps_to_the_config_class(self):
        """OpenRouter can answer 200 with an error body, for example when a
        model identifier is wrong. Treating that as success would hand the
        planner an empty syllabus."""
        client = openrouter(fixture("openrouter_error_envelope.json"))

        with pytest.raises(ModelConfigError, match="not a valid model ID"):
            await client.complete(model="anthropic/claude-sonnet-99", messages=MESSAGES)

    async def test_a_rate_limit_is_transient(self):
        client = openrouter({"error": {"message": "rate limited", "code": 429}})

        with pytest.raises(ModelTransientError):
            await client.complete(model="anthropic/claude-sonnet-5.5", messages=MESSAGES)


class TestGatewayCase17MissingFieldsFailLoudly:
    """The Phase 1 rule restated: a silent default is worse than a crash."""

    async def test_a_response_with_no_choices_raises(self):
        client = openrouter({"id": "gen-1", "model": "m", "usage": {"cost": 0.01}})

        with pytest.raises(ModelError, match="no choices"):
            await client.complete(model="m", messages=MESSAGES)

    async def test_a_message_with_no_content_raises(self):
        client = openrouter({"choices": [{"message": {"role": "assistant"}}], "model": "m"})

        with pytest.raises(ModelError, match="no message content"):
            await client.complete(model="m", messages=MESSAGES)

    async def test_a_non_json_body_raises(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<html>502 Bad Gateway</html>")

        client = OpenRouterClient(
            OPENROUTER_KEY, client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
        )

        with pytest.raises(ModelError, match="non-JSON"):
            await client.complete(model="m", messages=MESSAGES)

    async def test_a_usage_object_with_a_nonsense_cost_does_not_crash_the_run(self):
        """A cost that cannot be read is an unknown cost, not a failed call.
        The money has already been spent either way."""
        payload = fixture("openrouter_chat_completion.json")
        payload["usage"]["cost"] = "not a number"
        client = openrouter(payload)

        response = await client.complete(model="m", messages=MESSAGES)

        assert response.usage.cost_usd is None
        assert response.usage.cost_source is CostSource.UNKNOWN


# -------------------------------------------- researcher cases 14 and 15


class TestResearchCase14SearchResponses:
    """A search response parses into neutral results, including the score."""

    async def test_results_parse_with_their_scores(self):
        adapter = exa(fixture("exa_search_response.json"))

        hits = await adapter.search("postgres advisory locks")

        assert len(hits) == 3
        assert hits[0].url == "https://www.postgresql.org/docs/current/explicit-locking.html"
        assert hits[0].score == pytest.approx(0.8742)
        assert hits[1].score == pytest.approx(0.7311)
        assert hits[2].score == pytest.approx(0.2104)

    async def test_the_scores_land_in_three_different_bands(self):
        """The fixture is shaped this way on purpose: it is the distribution
        ADR 0009's rule was designed for, taken from a plausible real query."""
        from wiser.models import Band
        from wiser.research.bands import BandRule, band_result_set

        adapter = exa(fixture("exa_search_response.json"))
        hits = await adapter.search("postgres advisory locks")

        banded = band_result_set([hit.score for hit in hits], BandRule(0.10, 0.30, 0.30))
        assert [b.band for b in banded] == [Band.ACCEPT, Band.ESCALATE, Band.REJECT]

    async def test_inline_text_and_a_publication_date_are_kept(self):
        """S2. The planner can prefer current material, and Phase 4 has
        something to grade against."""
        adapter = exa(fixture("exa_search_response.json"))

        hits = await adapter.search("postgres advisory locks")

        assert hits[0].text.startswith("PostgreSQL provides various lock modes")
        assert hits[0].published_at is not None
        assert hits[0].published_at.year == 2026
        assert hits[2].published_at is None

    async def test_the_credential_travels_in_the_api_key_header(self):
        adapter = exa(fixture("exa_search_response.json"))

        await adapter.search("anything")

        assert adapter.requests[0].headers["x-api-key"] == EXA_KEY

    async def test_a_result_with_no_url_is_dropped_rather_than_defaulted(self):
        """An empty string would put an unfetchable link in a read list."""
        adapter = exa({"results": [{"title": "no url here", "score": 0.9}]})

        assert await adapter.search("anything") == []


class TestResearchCase15Contents:
    """Empty text is distinguishable from no text field, because the two are
    different rejections."""

    async def test_contents_yield_usable_text(self):
        adapter = exa(fixture("exa_contents_response.json"))

        found = await adapter.contents(
            ["https://www.postgresql.org/docs/current/explicit-locking.html"]
        )

        page = found["https://www.postgresql.org/docs/current/explicit-locking.html"]
        assert "Advisory locks are useful" in page.text
        assert page.title.startswith("PostgreSQL: Documentation")

    async def test_an_empty_text_field_is_returned_as_empty_not_missing(self):
        """The researcher rejects both, with different reasons, and a single
        falsy check here would blur them."""
        adapter = exa(fixture("exa_contents_response.json"))

        found = await adapter.contents(["https://paywalled.example.com/article"])

        assert "https://paywalled.example.com/article" in found
        assert found["https://paywalled.example.com/article"].text == ""

    async def test_an_unknown_url_is_absent_from_the_mapping(self):
        adapter = exa(fixture("exa_contents_response.json"))

        found = await adapter.contents(["https://nowhere.example.com/x"])

        assert "https://nowhere.example.com/x" not in found


# -------------------------------------------- researcher cases 16 and 17


class TestResearchCase16ErrorEnvelopes:
    async def test_an_unauthorized_response_maps_to_the_auth_class(self):
        adapter = exa(fixture("exa_error_unauthorized.json"), status=401)

        with pytest.raises(SearchAuthError):
            await adapter.search("anything")

    @pytest.mark.parametrize("status", [429, 500, 503])
    async def test_transient_statuses_map_to_the_transient_class(self, status):
        adapter = exa({"error": "try later"}, status=status)

        with pytest.raises(SearchTransientError):
            await adapter.search("anything")

    async def test_a_timeout_is_transient(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow", request=request)

        adapter = ExaAdapter(
            EXA_KEY, client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
        )

        with pytest.raises(SearchTransientError):
            await adapter.search("anything")

    async def test_a_four_hundred_is_not_retried(self):
        adapter = exa({"error": "bad request"}, status=400)

        with pytest.raises(SearchError) as raised:
            await adapter.search("anything")
        assert not isinstance(raised.value, SearchTransientError)


class TestResearchCase17MissingFieldsFailLoudly:
    async def test_a_response_with_no_results_list_raises(self):
        adapter = exa({"requestId": "x"})

        with pytest.raises(SearchError, match="no results list"):
            await adapter.search("anything")

    async def test_a_non_json_body_raises(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="not json")

        adapter = ExaAdapter(
            EXA_KEY, client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
        )

        with pytest.raises(SearchError, match="non-JSON"):
            await adapter.search("anything")

    async def test_a_result_with_no_score_is_data_rather_than_an_error(self):
        """The band rule treats a missing score as a rejection, so the
        adapter does not need to invent one."""
        adapter = exa({"results": [{"url": "https://a.example.com/a", "title": "A"}]})

        hits = await adapter.search("anything")

        assert hits[0].score is None

    async def test_an_unparseable_date_is_dropped_rather_than_guessed(self):
        adapter = exa(
            {"results": [{"url": "https://a.example.com/a", "publishedDate": "last Tuesday"}]}
        )

        hits = await adapter.search("anything")

        assert hits[0].published_at is None


class TestTheFakesMirrorTheRealAdaptersCloselyEnough:
    """QA section 12.2 of both plans: a test that passes because the fake
    behaves differently from the vendor is a failed test. These assert the
    two agree on the shapes the rest of the suite depends on."""

    async def test_both_search_adapters_return_the_same_neutral_type(self):
        from wiser.models import SearchHit
        from wiser.research.fake import FakeSearchAdapter

        real = exa(fixture("exa_search_response.json"))
        fake = FakeSearchAdapter()
        fake.set_default_results([SearchHit(url="https://a.example.com/a", score=0.9)])

        assert all(isinstance(hit, SearchHit) for hit in await real.search("x"))
        assert all(isinstance(hit, SearchHit) for hit in await fake.search("x"))

    async def test_both_model_clients_return_the_same_neutral_type(self):
        from wiser.gateway.fake import FakeModelClient
        from wiser.models import ModelResponse

        real = openrouter(fixture("openrouter_chat_completion.json"))
        fake = FakeModelClient()

        real_response = await real.complete(model="m", messages=MESSAGES)
        fake_response = await fake.complete(model="m", messages=MESSAGES)

        assert isinstance(real_response, ModelResponse)
        assert isinstance(fake_response, ModelResponse)
        assert fake_response.usage.cost_source is real_response.usage.cost_source
