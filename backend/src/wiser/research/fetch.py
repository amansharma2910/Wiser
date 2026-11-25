"""The direct page fetch, shared by every search adapter (ADR 0024 decision 2).

Moved unchanged from the Exa adapter, where it was S1's fallback, so the Octen
adapter retrieves pages with exactly the same code. A plain GET and a crude
strip of the markup: the extract exists to ground a quiz, not to be rendered,
and a page this cannot read usefully ends up with empty text and is rejected
by the retrieval gate, which is the correct outcome.
"""

from __future__ import annotations

import re

import httpx

from wiser.models import PageContent

# Enough to tell a real article from a cookie banner. The per-item cap that
# bounds storage is applied later, by the researcher, from configuration.
MAX_FETCH_BYTES = 2_000_000
_SCRIPT_STYLE = re.compile(r"<(script|style)\b.*?</\1>", re.IGNORECASE | re.DOTALL)
_TAG = re.compile(r"<[^>]+>")
_WHITESPACE = re.compile(r"\s+")
_USER_AGENT = "Wiser/0.1 (+learning agent)"


async def fetch_page(client: httpx.AsyncClient, url: str, *, timeout: float) -> PageContent | None:
    try:
        response = await client.get(url, timeout=timeout, headers={"User-Agent": _USER_AGENT})
    except httpx.HTTPError:
        return None
    if response.status_code >= 400:
        return None
    content_type = response.headers.get("content-type", "")
    if "html" not in content_type and "text" not in content_type:
        return None
    raw = response.text[:MAX_FETCH_BYTES]
    text = _WHITESPACE.sub(" ", _TAG.sub(" ", _SCRIPT_STYLE.sub(" ", raw))).strip()
    title = None
    match = re.search(r"<title[^>]*>(.*?)</title>", raw, re.IGNORECASE | re.DOTALL)
    if match:
        title = _WHITESPACE.sub(" ", match.group(1)).strip()
    return PageContent(url=url, text=text, title=title)
