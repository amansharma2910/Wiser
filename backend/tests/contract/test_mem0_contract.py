"""Contract tests for the hosted mem0 adapter (memory-layer QA case 10).

Everything else in the Phase 3 suite runs against FakeMemoryAdapter, which
accepts any request. These run the production adapter against recorded
response bodies through ``httpx.MockTransport``, so a request the real API
would reject, or a response field that moved, fails here.

ML-AC-5 is the case that matters most. It keeps the 100 percent
accounted-call target true (ADR 0013), and it can only be checked on the
outgoing request: a fake mem0 would accept ``infer`` either way.

**Provenance, stated plainly.** The fixtures are built from the response
schemas in mem0's platform API reference, read on 2026-11-21. The add schema
for ``infer: false`` has no complete example in the docs, and no quota error
is documented at all, so those two fixtures bound the shape rather than
confirm it. Re-recording them from the first live call is part of the
account check ADR 0013's amendment requires.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from wiser.config import Settings
from wiser.memory.base import (
    MemoryAdapter,
    MemoryAuthError,
    MemoryError,
    MemoryUnavailableError,
)
from wiser.memory.mem0 import LEARNER_USER_ID, Mem0Adapter

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
MEM0_KEY = "m0-CONTRACT-TEST-MEM0-KEY-NOT-A-REAL-CREDENTIAL"  # secret-scan:allow
FACT_TEXT = "Confuses advisory locks with row locks"
MEMORY_ID = "8f1c2a9e-3b4d-4e5f-9a6b-7c8d9e0f1a2b"


def fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text())


def settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {"mem0_api_key": MEM0_KEY}
    values.update(overrides)
    return Settings(_env_file=None, **values)


def mem0(
    payload: Any = None,
    *,
    status: int = 200,
    handler: Callable[[httpx.Request], httpx.Response] | None = None,
    **overrides: Any,
) -> tuple[Mem0Adapter, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if handler is not None:
            return handler(request)
        if isinstance(payload, str | bytes):
            return httpx.Response(status, content=payload)
        return httpx.Response(status, json=payload)

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    return Mem0Adapter(settings(**overrides), client=client), seen


async def add_one(adapter: Mem0Adapter, **overrides: Any) -> str:
    values: dict[str, Any] = {
        "fact_id": 41,
        "text": FACT_TEXT,
        "kind": "misconception",
        "course_id": 3,
        "topic_position": 2,
    }
    values.update(overrides)
    return await adapter.add(**values)


def body_of(request: httpx.Request) -> dict[str, Any]:
    return json.loads(request.content)


# ------------------------------------------------------------- the port


def test_the_adapter_satisfies_the_port():
    adapter, _ = mem0({})
    assert isinstance(adapter, MemoryAdapter)
    assert adapter.name == "mem0"


def test_an_empty_key_is_refused_at_construction():
    with pytest.raises(ValueError):
        Mem0Adapter(settings(mem0_api_key=""))


# ----------------------------------------------------------------- add


class TestAdd:
    async def test_every_add_sends_infer_false(self):
        """ML-AC-5, asserted on the transport for facts of every kind."""
        adapter, seen = mem0(fixture("mem0_add_response.json"))

        await add_one(adapter)
        await add_one(adapter, fact_id=7, kind="preference", course_id=None, topic_position=None)
        await add_one(adapter, fact_id=9, kind="worked_explanation")

        assert len(seen) == 3
        for request in seen:
            assert body_of(request)["infer"] is False

    async def test_the_fact_is_sent_verbatim_as_one_user_message(self):
        adapter, seen = mem0(fixture("mem0_add_response.json"))

        await add_one(adapter)

        request = seen[0]
        assert request.method == "POST"
        assert request.url == "https://api.mem0.ai/v3/memories/add/"
        body = body_of(request)
        assert body["messages"] == [{"role": "user", "content": FACT_TEXT}]
        assert body["user_id"] == LEARNER_USER_ID
        assert body["metadata"] == {
            "fact_id": 41,
            "kind": "misconception",
            "course_id": 3,
            "topic_position": 2,
        }

    async def test_absent_course_and_topic_are_left_out_of_metadata(self):
        adapter, seen = mem0(fixture("mem0_add_response.json"))

        await add_one(adapter, kind="preference", course_id=None, topic_position=None)

        assert body_of(seen[0])["metadata"] == {"fact_id": 41, "kind": "preference"}

    async def test_the_add_returns_mem0s_memory_id(self):
        adapter, _ = mem0(fixture("mem0_add_response.json"))

        assert await add_one(adapter) == MEMORY_ID

    async def test_a_queued_add_is_unavailable_rather_than_a_guessed_id(self):
        adapter, _ = mem0(fixture("mem0_add_queued.json"))

        with pytest.raises(MemoryUnavailableError, match="queued"):
            await add_one(adapter)

    @pytest.mark.parametrize(
        "payload",
        [{"results": []}, {"results": [{"data": {"memory": "x"}}]}, {"message": "ok"}],
        ids=["empty-results", "result-without-id", "no-results"],
    )
    async def test_an_add_without_a_memory_id_fails_loudly(self, payload):
        adapter, _ = mem0(payload)

        with pytest.raises(MemoryUnavailableError):
            await add_one(adapter)


# -------------------------------------------------------------- search


class TestSearch:
    async def test_hits_parse_best_first_with_fact_ids(self):
        adapter, _ = mem0(fixture("mem0_search_response.json"))

        hits = await adapter.search(query="locks", limit=8, course_id=3)

        assert [hit.fact_id for hit in hits] == [41, 7, None]
        assert hits[0].text == FACT_TEXT
        assert hits[0].score == pytest.approx(0.82)

    async def test_a_hit_without_fact_id_metadata_has_fact_id_none(self):
        adapter, _ = mem0(fixture("mem0_search_response.json"))

        hits = await adapter.search(query="locks", limit=8, course_id=None)

        assert hits[2].fact_id is None
        assert hits[2].text == "Lives in Bangalore"

    async def test_results_are_capped_at_the_limit(self):
        adapter, seen = mem0(fixture("mem0_search_response.json"))

        hits = await adapter.search(query="locks", limit=2, course_id=3)

        assert len(hits) == 2
        assert body_of(seen[0])["top_k"] == 2

    async def test_a_course_search_also_admits_preferences_from_any_course(self):
        adapter, seen = mem0(fixture("mem0_search_response.json"))

        await adapter.search(query="locks", limit=8, course_id=3)

        request = seen[0]
        assert request.url == "https://api.mem0.ai/v3/memories/search/"
        body = body_of(request)
        assert body["query"] == "locks"
        assert "user_id" not in body  # a top-level entity id is rejected with 400
        assert body["filters"] == {
            "AND": [
                {"user_id": LEARNER_USER_ID},
                {"OR": [{"metadata": {"course_id": 3}}, {"metadata": {"kind": "preference"}}]},
            ]
        }

    async def test_a_search_without_a_course_is_scoped_to_the_learner_only(self):
        adapter, seen = mem0(fixture("mem0_search_response.json"))

        await adapter.search(query="locks", limit=8, course_id=None)

        assert body_of(seen[0])["filters"] == {"user_id": LEARNER_USER_ID}

    async def test_a_digit_string_fact_id_is_accepted(self):
        payload = {"results": [{"id": "a", "memory": "m", "metadata": {"fact_id": "12"}}]}
        adapter, _ = mem0(payload)

        hits = await adapter.search(query="q", limit=8, course_id=None)

        assert hits[0].fact_id == 12
        assert hits[0].score is None

    @pytest.mark.parametrize(
        "payload",
        [{"memories": []}, {"results": ["text"]}, {"results": [{"id": "a", "text": "moved"}]}],
        ids=["results-renamed", "non-object-hit", "memory-field-renamed"],
    )
    async def test_a_changed_field_fails_loudly(self, payload):
        """QA case 10. An empty recall here would hide a contract change."""
        adapter, _ = mem0(payload)

        with pytest.raises(MemoryUnavailableError):
            await adapter.search(query="q", limit=8, course_id=None)


# -------------------------------------------------------------- delete


class TestDelete:
    async def test_delete_targets_the_memory_id(self):
        adapter, seen = mem0(fixture("mem0_delete_response.json"))

        await adapter.delete(memory_id=MEMORY_ID)

        assert seen[0].method == "DELETE"
        assert seen[0].url == f"https://api.mem0.ai/v1/memories/{MEMORY_ID}/"

    async def test_a_404_counts_as_already_deleted(self):
        """ML-AC-11. A retried /forget whose first delete landed succeeds."""
        adapter, _ = mem0(fixture("mem0_error_not_found.json"), status=404)

        await adapter.delete(memory_id=MEMORY_ID)

    async def test_a_failed_delete_raises_so_it_is_retried(self):
        adapter, _ = mem0({"error": "boom"}, status=503)

        with pytest.raises(MemoryUnavailableError):
            await adapter.delete(memory_id=MEMORY_ID)


# ------------------------------------------------------------ the wire


class TestTransport:
    async def test_the_credential_travels_as_a_token_authorization_header(self):
        adapter, seen = mem0(fixture("mem0_add_response.json"))

        await add_one(adapter)

        assert seen[0].headers["authorization"] == f"Token {MEM0_KEY}"

    async def test_the_configured_base_url_is_used(self):
        adapter, seen = mem0(fixture("mem0_add_response.json"), mem0_base_url="https://m0.test/")

        await add_one(adapter)

        assert seen[0].url == "https://m0.test/v3/memories/add/"

    async def test_every_call_is_bounded_by_the_recall_timeout(self):
        """ADR 0006 parameter 34 bounds every call (ML-AC-6)."""

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "DELETE":
                return httpx.Response(200, json=fixture("mem0_delete_response.json"))
            if request.url.path.endswith("/add/"):
                return httpx.Response(200, json=fixture("mem0_add_response.json"))
            return httpx.Response(200, json=fixture("mem0_search_response.json"))

        adapter, seen = mem0(handler=handler, memory_recall_timeout_seconds=1.5)

        await add_one(adapter)
        await adapter.search(query="q", limit=8, course_id=None)
        await adapter.delete(memory_id=MEMORY_ID)

        for request in seen:
            assert request.extensions["timeout"]["read"] == 1.5


# --------------------------------------------------------------- errors


def _raise_timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("timed out", request=request)


def _raise_connect(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


ERROR_CASES = [
    pytest.param({"handler": _raise_timeout}, MemoryUnavailableError, id="timeout"),
    pytest.param({"handler": _raise_connect}, MemoryUnavailableError, id="connect-error"),
    pytest.param(
        {"payload": {"error": "Internal Server Error"}, "status": 500},
        MemoryUnavailableError,
        id="500",
    ),
    pytest.param(
        {"payload": {"error": "Bad Gateway"}, "status": 502}, MemoryUnavailableError, id="502"
    ),
    pytest.param(
        {"payload": {"detail": "Request was throttled."}, "status": 429},
        MemoryUnavailableError,
        id="429",
    ),
    pytest.param(
        {"payload": fixture("mem0_error_quota.json"), "status": 402},
        MemoryUnavailableError,
        id="quota-402",
    ),
    pytest.param(
        {"payload": fixture("mem0_error_quota.json"), "status": 403},
        MemoryUnavailableError,
        id="quota-403",
    ),
    pytest.param(
        {"payload": fixture("mem0_error_unauthorized.json"), "status": 401},
        MemoryAuthError,
        id="401",
    ),
    pytest.param(
        {
            "payload": {"detail": "You do not have permission to perform this action."},
            "status": 403,
        },
        MemoryAuthError,
        id="403",
    ),
    pytest.param({"payload": "<html>gateway</html>"}, MemoryUnavailableError, id="non-json"),
    pytest.param({"payload": ["not", "an", "object"]}, MemoryUnavailableError, id="non-object"),
]


class TestErrorMapping:
    @pytest.mark.parametrize(("transport", "expected"), ERROR_CASES)
    async def test_add_maps_failures_onto_the_port(self, transport, expected):
        adapter, _ = mem0(**transport)

        with pytest.raises(expected):
            await add_one(adapter)

    @pytest.mark.parametrize(("transport", "expected"), ERROR_CASES)
    async def test_search_maps_failures_onto_the_port(self, transport, expected):
        adapter, _ = mem0(**transport)

        with pytest.raises(expected):
            await adapter.search(query=FACT_TEXT, limit=8, course_id=3)

    async def test_a_bad_request_is_the_base_error_not_unavailable(self):
        """A malformed request is not cured by a retry, so it is not
        reported as an outage."""
        adapter, _ = mem0(fixture("mem0_error_bad_request.json"), status=400)

        with pytest.raises(MemoryError) as raised:
            await add_one(adapter)

        assert not isinstance(raised.value, MemoryUnavailableError | MemoryAuthError)

    async def test_a_bad_request_mentioning_a_limit_is_not_a_quota(self):
        """A 400 is never retried as an outage, whatever its text says."""
        payload = {"error": "Invalid input", "details": {"message": "top_k exceeds the limit"}}
        adapter, _ = mem0(payload, status=400)

        with pytest.raises(MemoryError) as raised:
            await adapter.search(query="q", limit=8, course_id=None)

        assert not isinstance(raised.value, MemoryUnavailableError)

    async def test_a_bad_request_mentioning_an_explanation_is_not_a_quota(self):
        """Quota detection matches whole words: "plan" is not "explanation"."""
        payload = {"error": "Invalid input", "details": {"message": "see the explanation"}}
        adapter, _ = mem0(payload, status=400)

        with pytest.raises(MemoryError) as raised:
            await add_one(adapter)

        assert not isinstance(raised.value, MemoryUnavailableError)


class TestNothingSensitiveLeaks:
    """Neither the key nor the fact text reaches an exception message, on
    any failure path, even when mem0 echoes the request back."""

    @pytest.mark.parametrize(("transport", "expected"), ERROR_CASES)
    async def test_no_key_or_fact_text_in_add_errors(self, transport, expected):
        adapter, _ = mem0(**transport)

        with pytest.raises(expected) as raised:
            await add_one(adapter)

        _assert_clean(raised.value)

    async def test_an_echoed_body_is_not_repeated(self):
        echo = {"error": f"rejected {FACT_TEXT} for key {MEM0_KEY}"}
        for status in (400, 401, 422, 500):
            adapter, _ = mem0(echo, status=status)
            with pytest.raises(MemoryError) as raised:
                await add_one(adapter)
            _assert_clean(raised.value)

            adapter, _ = mem0(echo, status=status)
            with pytest.raises(MemoryError) as raised:
                await adapter.search(query=FACT_TEXT, limit=8, course_id=3)
            _assert_clean(raised.value)


def _assert_clean(exc: BaseException) -> None:
    message = f"{exc} {exc!r}"
    assert MEM0_KEY not in message
    assert FACT_TEXT not in message
    assert "advisory" not in message.lower()
