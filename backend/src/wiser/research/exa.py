"""The Exa search adapter (ADR 0009).

The only module in the system that knows what an Exa response looks like.
Everything it returns is a wiser.models type.

Hand-rolled on httpx, no SDK, following the same idiom as the channel, alert
and telemetry adapters: an injectable client, an ``_owns_client`` flag, one
private ``_call`` that maps status codes to the taxonomy once, and recorded
fixtures replayed through ``httpx.MockTransport`` for the contract tests.

Two vendor facts shape this file:

* ``/search`` can return page text inline when contents are requested, which
  usually makes a second round trip unnecessary.
* The relevance score is normalised but query dependent, which is the whole
  reason the bands in ADR 0009 are relative to the result set rather than
  absolute. Nothing in this file interprets the score; it is passed through.

S1's fallback lives here rather than in the researcher: if Exa returns nothing
usable for a URL, the page is fetched directly and stripped of markup before
the candidate is given up on.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

import httpx

from wiser.logging import get_logger
from wiser.models import PageContent, SearchHit
from wiser.research.base import SearchAuthError, SearchError, SearchTransientError

log = get_logger(__name__)

# Enough to tell a real article from a cookie banner. The per-item cap that
# bounds storage is applied later, by the researcher, from configuration.
_MAX_FETCH_BYTES = 2_000_000
_SCRIPT_STYLE = re.compile(r"<(script|style)\b.*?</\1>", re.IGNORECASE | re.DOTALL)
_TAG = re.compile(r"<[^>]+>")
_WHITESPACE = re.compile(r"\s+")


class ExaAdapter:
    name = "exa"

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://api.exa.ai",
        client: httpx.AsyncClient | None = None,
        timeout: float = 30.0,
    ) -> None:
        if not api_key:
            raise ValueError("an Exa API key is required")
        self._key = api_key
        self._base = base_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout, follow_redirects=True)
        self._timeout = timeout

    # ---------------------------------------------------------------- api

    async def search(self, query: str, *, limit: int = 8) -> list[SearchHit]:
        body = await self._call(
            "search",
            {
                "query": query,
                "numResults": limit,
                "type": "auto",
                "contents": {"text": {"maxCharacters": 20000}},
            },
        )
        results = body.get("results")
        if not isinstance(results, list):
            raise SearchError("search returned no results list")
        return [hit for hit in (_as_hit(item) for item in results) if hit is not None]

    async def contents(self, urls: list[str]) -> dict[str, PageContent]:
        if not urls:
            return {}
        found: dict[str, PageContent] = {}
        try:
            body = await self._call("contents", {"urls": urls, "text": True})
        except SearchError as exc:
            # The fallback below is the point of S1, so a contents failure is
            # logged and then given the direct path rather than ending the
            # candidate here.
            log.warning(
                "exa contents failed, falling back to direct retrieval",
                extra={"error_class": type(exc).__name__},
            )
            body = {}
        for item in body.get("results", []) or []:
            if not isinstance(item, dict):
                continue
            url = item.get("url")
            text = item.get("text")
            if not isinstance(url, str) or not isinstance(text, str):
                continue
            found[url] = PageContent(
                url=url,
                text=text,
                title=item.get("title"),
                published_at=_as_datetime(item.get("publishedDate")),
            )

        for url in urls:
            if url in found and found[url].text.strip():
                continue
            fetched = await self._fetch_directly(url)
            if fetched is not None:
                found[url] = fetched
        return found

    # ------------------------------------------------------------ plumbing

    async def _call(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        url = f"{self._base}/{path}"
        headers = {"x-api-key": self._key, "Content-Type": "application/json"}
        try:
            response = await self._client.post(
                url, json=payload, headers=headers, timeout=self._timeout
            )
        except httpx.TimeoutException as exc:
            raise SearchTransientError(f"{path} timed out") from exc
        except httpx.HTTPError as exc:
            raise SearchTransientError(f"{path} failed: {type(exc).__name__}") from exc

        if response.status_code in (401, 403):
            raise SearchAuthError(f"Exa rejected the API key ({response.status_code})")
        if response.status_code == 429 or 500 <= response.status_code < 600:
            raise SearchTransientError(f"{path} returned {response.status_code}")
        if response.status_code >= 400:
            raise SearchError(f"{path} returned {response.status_code}")
        try:
            body = response.json()
        except ValueError as exc:
            raise SearchError(f"{path} returned a non-JSON body") from exc
        if not isinstance(body, dict):
            raise SearchError(f"{path} returned a non-object body")
        return body

    async def _fetch_directly(self, url: str) -> PageContent | None:
        """S1's fallback. A plain GET and a crude strip of the markup.

        Crude is the right level here. The extract exists to ground a quiz,
        not to be rendered, and a readability dependency for that is not worth
        the surface. A page this cannot read usefully ends up with empty text
        and is rejected by the retrieval gate, which is the correct outcome.
        """
        try:
            response = await self._client.get(
                url, timeout=self._timeout, headers={"User-Agent": "Wiser/0.1 (+learning agent)"}
            )
        except httpx.HTTPError:
            return None
        if response.status_code >= 400:
            return None
        content_type = response.headers.get("content-type", "")
        if "html" not in content_type and "text" not in content_type:
            return None
        raw = response.text[:_MAX_FETCH_BYTES]
        text = _WHITESPACE.sub(" ", _TAG.sub(" ", _SCRIPT_STYLE.sub(" ", raw))).strip()
        title = None
        match = re.search(r"<title[^>]*>(.*?)</title>", raw, re.IGNORECASE | re.DOTALL)
        if match:
            title = _WHITESPACE.sub(" ", match.group(1)).strip()
        return PageContent(url=url, text=text, title=title)

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def _as_hit(item: Any) -> SearchHit | None:
    if not isinstance(item, dict):
        return None
    url = item.get("url")
    if not isinstance(url, str) or not url:
        # Contract test 17: a result with no URL is not a result. Defaulting
        # it to an empty string would put an unfetchable link in a read list.
        return None
    score = item.get("score")
    return SearchHit(
        url=url,
        title=item.get("title"),
        score=float(score) if isinstance(score, int | float) else None,
        text=item.get("text") if isinstance(item.get("text"), str) else None,
        published_at=_as_datetime(item.get("publishedDate")),
    )


def _as_datetime(value: Any) -> datetime | None:
    """S2. A publication date when the vendor gives one, and silence when not."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
