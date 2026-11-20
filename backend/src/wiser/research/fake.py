"""The fake search adapter (M8).

Scripted result sets, so every automated test runs with no Exa key and no
spend. M8 names the cases it has to cover and each one is reachable from here:
empty result sets, borderline scores, unretrievable links, empty content,
duplicates and transient errors.

Like the fake channel adapter and the fake model client, this lives in src/
rather than tests/, because the development composition root uses it when no
key is configured.
"""

from __future__ import annotations

from typing import Any

from wiser.models import PageContent, SearchHit
from wiser.research.base import SearchTransientError


class FakeSearchAdapter:
    name = "fake"

    def __init__(self) -> None:
        self.queries: list[str] = []
        self.contents_calls: list[list[str]] = []
        self._results: list[list[SearchHit]] = []
        self._default_results: list[SearchHit] = []
        self._contents: dict[str, PageContent] = {}
        # A URL here retrieves nothing at all, which is not the same as
        # retrieving empty text and must stay distinguishable.
        self.unretrievable: set[str] = set()

        self.fail_next: int = 0
        self.fail_forever: bool = False
        self.fail_with: type[Exception] = SearchTransientError
        self.closed: bool = False

    # -------------------------------------------------------- scripting

    def script_results(self, hits: list[SearchHit]) -> None:
        """Queue one result set. Consumed in query order."""
        self._results.append(hits)

    def set_default_results(self, hits: list[SearchHit]) -> None:
        """What an unscripted query returns, so a long pass needs no script."""
        self._default_results = hits

    def script_content(self, url: str, text: str, **kwargs: Any) -> None:
        self._contents[url] = PageContent(url=url, text=text, **kwargs)

    @property
    def search_calls(self) -> int:
        return len(self.queries)

    # ----------------------------------------------------------- adapter

    async def search(self, query: str, *, limit: int = 8) -> list[SearchHit]:
        self.queries.append(query)
        if self.fail_forever or self.fail_next > 0:
            if not self.fail_forever:
                self.fail_next -= 1
            raise self.fail_with(f"simulated {self.fail_with.__name__}")
        if self._results:
            return list(self._results.pop(0))[:limit]
        return list(self._default_results)[:limit]

    async def contents(self, urls: list[str]) -> dict[str, PageContent]:
        self.contents_calls.append(list(urls))
        found: dict[str, PageContent] = {}
        for url in urls:
            if url in self.unretrievable:
                continue
            if url in self._contents:
                found[url] = self._contents[url]
            else:
                found[url] = PageContent(url=url, text=f"Retrieved text for {url}. " * 20)
        return found

    async def close(self) -> None:
        self.closed = True

    def reset(self) -> None:
        self.queries.clear()
        self.contents_calls.clear()
        self.fail_next = 0
        self.fail_forever = False
