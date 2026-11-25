"""Octen adapter: contract cases (SF-AC-10, ADR 0024 decision 1).

Recorded response shapes from Octen's documentation, replayed through
``httpx.MockTransport``.
"""

from __future__ import annotations

import json

import httpx
import pytest

from wiser.research.base import SearchAuthError, SearchError, SearchTransientError
from wiser.research.octen import OctenAdapter

RESULTS = {
    "code": 0,
    "msg": "success",
    "request_id": "r-1",
    "data": {
        "query": "postgres advisory locks",
        "results": [
            {
                "title": "Advisory locks in practice",
                "url": "https://o1.example.org/locks",
                "highlight": "",
                "time_published": "2026-10-01T00:00:00Z",
            },
            {"title": "More on locks", "url": "https://o2.example.org/more"},
            {"title": "no url"},
        ],
    },
    "meta": {"usage": {}, "result_type": "standard", "latency": 62},
}


def adapter(handler, **kwargs) -> OctenAdapter:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OctenAdapter("octen-key", base_url="https://octen.test", client=client, **kwargs)


async def test_the_request_and_the_hits():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["key"] = request.headers.get("x-api-key")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=RESULTS)

    hits = await adapter(handler).search("postgres advisory locks", limit=8)
    assert seen["path"] == "/search" and seen["key"] == "octen-key"
    assert seen["body"]["count"] == 8, "Octen's default of 5 is never relied on"
    assert seen["body"]["result_type"] == "standard"
    assert seen["body"]["highlight"] == {"enable": False}
    assert seen["body"]["full_content"] == {"enable": False}
    assert [h.url for h in hits] == ["https://o1.example.org/locks", "https://o2.example.org/more"]
    assert all(h.score is None and h.text is None and h.provider == "octen" for h in hits)
    assert hits[0].published_at is not None


async def test_an_empty_result_is_an_empty_list():
    body = RESULTS | {"data": {"query": "x", "results": []}}
    assert await adapter(lambda r: httpx.Response(200, json=body)).search("x") == []


@pytest.mark.parametrize(("status", "error"), [(401, SearchAuthError), (403, SearchAuthError)])
async def test_a_bad_key_or_no_balance_is_an_auth_error(status, error):
    with pytest.raises(error):
        await adapter(lambda r: httpx.Response(status, json={"code": status})).search("x")


async def test_a_rate_limit_waits_once_when_retry_after_fits():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"code": 429})
        return httpx.Response(200, json=RESULTS)

    hits = await adapter(handler).search("x")
    assert len(calls) == 2 and len(hits) == 2


async def test_a_busy_code_beyond_the_timeout_is_transient():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Retry-After": "60"}, json={"code": 42901})

    with pytest.raises(SearchTransientError):
        await adapter(handler, timeout=15.0).search("x")


async def test_a_server_error_is_transient_and_a_bad_request_is_not():
    with pytest.raises(SearchTransientError):
        await adapter(lambda r: httpx.Response(503)).search("x")
    with pytest.raises(SearchError) as raised:
        await adapter(lambda r: httpx.Response(400, json={"code": 400})).search("x")
    assert not isinstance(raised.value, SearchTransientError)


async def test_contents_is_the_shared_direct_fetch():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text="<html><title>Locks</title><body><p>Advisory locks.</p></body></html>",
        )

    found = await adapter(handler).contents(["https://o1.example.org/locks"])
    page = found["https://o1.example.org/locks"]
    assert page.title == "Locks" and "Advisory locks." in page.text
