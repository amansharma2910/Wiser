"""The search adapter interface.

M1 requires that no Exa type crosses this boundary, so the Phase 5 Octen
fallback is an added implementation rather than a change to any caller. That
is the same arrangement M13 uses for the channel vendor, and an import-linter
contract enforces it the same way.

Content retrieval is part of this interface rather than a separate port. S1
says extraction prefers the vendor's own contents endpoint and falls back to
fetching the page directly, and both of those are "get me the text behind this
URL" from the caller's point of view. Putting the fallback inside the adapter
keeps the researcher free of HTTP entirely.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from wiser.models import PageContent, SearchHit


class SearchError(Exception):
    """Any search failure."""


class SearchTransientError(SearchError):
    """Worth retrying: a timeout, a 5XX, a rate limit."""


class SearchAuthError(SearchError):
    """The credential is wrong or revoked. Retrying cannot help."""


@runtime_checkable
class SearchAdapter(Protocol):
    name: str

    async def search(self, query: str, *, limit: int = 8) -> list[SearchHit]:
        """Results for one query, best first. Raises a SearchError subclass."""
        ...

    async def contents(self, urls: list[str]) -> dict[str, PageContent]:
        """Text for the URLs that could be retrieved.

        A URL missing from the returned mapping could not be retrieved, and a
        URL present with empty text retrieved nothing usable. The two are
        distinct and the researcher rejects for different reasons, because
        MR-AC-1 is about both and a single "falsy" check would blur them.
        """
        ...

    async def close(self) -> None: ...
