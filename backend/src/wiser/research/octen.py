"""The Octen search adapter, the fallback provider (ADR 0024 decision 1).

The only module in the system that knows what an Octen response looks like.
Hand-rolled on httpx, no SDK, in the same idiom as the Exa adapter.

Three vendor facts shape this file (Octen's documentation, read 2026-11-25):

* ``POST /search`` returns ranked results with no relevance score, so every
  hit is returned with ``score`` and ``text`` empty. The researcher skips the
  score bands for an Octen result set and sends each hit to the model
  judgement, and retrieves its page through the shared direct fetch.
* ``count`` defaults to 5, so it is always sent explicitly.
* 401 is a bad key and 403 an empty balance, both auth errors that retrying
  cannot fix. 429 and the busy-period code 42901 are rate limits; ``Retry-After``
  is honoured only when it fits inside this adapter's own timeout. An empty
  result is ``code: 0`` with no results, which is an empty list, not an error.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import httpx

from wiser.models import PageContent, SearchHit
from wiser.research.base import SearchAuthError, SearchError, SearchTransientError
from wiser.research.fetch import fetch_page

_BUSY_CODE = 42901


class OctenAdapter:
    name = "octen"

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://api.octen.ai",
        timeout: float = 15.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("an Octen API key is required")
        self._key = api_key
        self._base = base_url.rstrip("/")
        self._timeout = timeout
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout, follow_redirects=True)

    async def search(self, query: str, *, limit: int = 8) -> list[SearchHit]:
        payload = {
            "query": query,
            "count": limit,
            "result_type": "standard",
            "highlight": {"enable": False},
            "full_content": {"enable": False},
        }
        body = await self._post_with_one_wait(payload)
        data = body.get("data") if isinstance(body, dict) else None
        results = data.get("results") if isinstance(data, dict) else None
        if results is None:
            return []
        if not isinstance(results, list):
            raise SearchError("Octen returned a non-list results field")
        hits: list[SearchHit] = []
        for item in results:
            if not isinstance(item, dict) or not isinstance(item.get("url"), str):
                continue
            hits.append(
                SearchHit(
                    url=item["url"],
                    title=item.get("title") if isinstance(item.get("title"), str) else None,
                    published_at=_instant(item.get("time_published")),
                    provider="octen",
                )
            )
        return hits

    async def contents(self, urls: list[str]) -> dict[str, PageContent]:
        """Decision 2: Octen hits are fetched directly, never through Exa."""
        found: dict[str, PageContent] = {}
        for url in urls:
            page = await fetch_page(self._client, url, timeout=self._timeout)
            if page is not None:
                found[url] = page
        return found

    async def _post_with_one_wait(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return await self._post(payload)
        except _RetryAfter as wait:
            if wait.seconds <= self._timeout:
                await asyncio.sleep(wait.seconds)
                try:
                    return await self._post(payload)
                except _RetryAfter:
                    pass
            raise SearchTransientError("Octen is rate limiting") from None

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            response = await self._client.post(
                f"{self._base}/search",
                json=payload,
                headers={"x-api-key": self._key, "Content-Type": "application/json"},
                timeout=self._timeout,
            )
        except httpx.TimeoutException:
            raise SearchTransientError("Octen search timed out") from None
        except httpx.HTTPError as exc:
            raise SearchTransientError(f"Octen search failed: {type(exc).__name__}") from None
        try:
            body = response.json()
        except ValueError:
            body = {}
        code = body.get("code") if isinstance(body, dict) else None
        if response.status_code == 401:
            raise SearchAuthError("Octen rejected the API key (401)")
        if response.status_code == 403:
            raise SearchAuthError("Octen refused the request: no balance (403)")
        if response.status_code == 429 or code == _BUSY_CODE:
            raise _RetryAfter(_seconds(response.headers.get("Retry-After")))
        if response.status_code >= 500:
            raise SearchTransientError(f"Octen search returned {response.status_code}")
        if response.status_code >= 400:
            raise SearchError(f"Octen search returned {response.status_code}")
        if not isinstance(body, dict):
            raise SearchError("Octen returned a non-object body")
        return body

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()


class _RetryAfter(Exception):
    def __init__(self, seconds: float) -> None:
        super().__init__(seconds)
        self.seconds = seconds


def _seconds(value: str | None) -> float:
    try:
        return max(float(value), 0.0) if value is not None else float("inf")
    except ValueError:
        return float("inf")


def _instant(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
