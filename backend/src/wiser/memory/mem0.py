"""The hosted mem0 adapter (ADR 0013).

The only module in the system that knows what a mem0 response looks like.
Everything it returns is a wiser.memory.base type, and an import-linter
contract keeps it out of the processing core (ML-AC-10).

ADR 0013 makes mem0 a recall index over the ``learner_facts`` table, not the
record. That decides almost everything here:

* Every add sends ``infer: false`` (ML-AC-5). mem0 then stores the message
  verbatim and runs no extraction model, so every extraction call stays in
  the OpenRouter ledger. This is asserted on the outgoing request in the
  contract tests, because a fake would accept either value.
* Each memory carries its Postgres ``fact_id`` in metadata, so a search hit
  maps back to the record. A hit without one was not written by Wiser and is
  returned with ``fact_id=None`` for the caller to ignore.
* Any failure is a MemoryError subclass and is never fatal: recall falls back
  to a topic-keyed Postgres query (ML-AC-6) and a failed write or delete is
  retried from the table (ML-AC-7, ML-AC-11).

Hand-rolled on httpx, no SDK, following the exa and openrouter adapters: an
injectable client, an ``_owns_client`` flag, one private ``_call`` that maps
status codes to the taxonomy once, and recorded fixtures replayed through
``httpx.MockTransport`` for the contract tests (memory-layer QA case 10).

**What was verified against docs.mem0.ai (platform API reference), 2026-11-21.**

* Auth is ``Authorization: Token <key>``.
* Add is ``POST /v3/memories/add/`` with ``messages``, a top-level
  ``user_id``, ``metadata`` and ``infer``. With ``infer`` true (the default)
  the call is queued and returns ``{"event_id", "status": "PENDING"}``. With
  ``infer: false`` it is synchronous and also returns ``message`` and
  ``results``, each result carrying ``id``, ``data.memory`` and ``event``.
  The schema is documented but no complete example is shown, so the fixture
  is built from the schema.
* Search is ``POST /v3/memories/search/`` (v3 is the only documented
  version). ``filters`` is required and must contain an entity id; a
  top-level ``user_id`` is rejected with 400. ``top_k`` bounds the count.
  The response is ``{"results": [...]}``, each hit carrying ``id``,
  ``memory``, ``score`` and ``metadata``.
* Delete is ``DELETE /v1/memories/{memory_id}/``. An unknown id is a 404
  ("Memory not found!").

**What is assumed, stated plainly.**

* A queued add. ``infer: false`` is documented as synchronous, so a queued
  response is not expected. If one arrives it is raised as
  MemoryUnavailableError rather than polled through ``GET /v1/event/{id}/``,
  because that endpoint's ``results`` item schema is undocumented and would
  have to be guessed. The cost is that mem0 may complete the queued add and
  the retry then add the fact a second time; recall deduplicates by
  ``fact_id`` (ML-AC-7), and the poll should be added if a live call ever
  shows this shape.
* The course filter. Metadata equality inside ``AND`` and ``OR`` is
  documented; an ``OR`` nested inside an ``AND`` is implied by the filter
  grammar but has no example. ``_filters`` uses that nesting so one query
  returns the course's facts plus preferences from any course. If a live
  call rejects it, the fallback is two queries merged client-side.
* Quota exhaustion and rate limits. Neither is documented. 402 and 429 are
  treated as unavailable, as is a 403 whose error text names a quota, plan,
  credit or limit, since ADR 0013 expects adds to start failing when the free
  model period ends and that is an outage, not a revoked key.

Neither the API key nor fact text ever reaches a log line or an exception
message. mem0 can echo memory text in a response body, so error messages
carry the path and status code only.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from wiser.config import Settings
from wiser.memory.base import (
    MemoryAuthError,
    MemoryError,
    MemoryUnavailableError,
    RecalledMemory,
)

# Wiser has exactly one learner, so every memory is scoped to one fixed id.
# It must never change: memories added under another id are invisible to
# search and would silently drop out of recall.
LEARNER_USER_ID = "wiser-learner"
PREFERENCE_KIND = "preference"

# Words in an error body that mark an exhausted quota rather than a bad key.
# The body is inspected, never echoed.
# Whole words only: "plan" must not match "explanation".
_QUOTA_MARKERS = re.compile(r"\b(quota|credits?|limits?|plan|billing|payment)\b")


class Mem0Adapter:
    name = "mem0"

    def __init__(self, settings: Settings, *, client: httpx.AsyncClient | None = None) -> None:
        if not settings.mem0_api_key:
            # The caller decides what a missing key means (ML-AC-9: log
            # CRITICAL and run with topic-keyed recall). This adapter only
            # refuses to exist without one.
            raise ValueError("a mem0 API key is required")
        self._key = settings.mem0_api_key
        self._base = settings.mem0_base_url.rstrip("/")
        # ADR 0006 parameter 34 bounds every call, not only recall: a sync
        # or a forget that hangs holds a worker as surely as a slow search.
        self._timeout = settings.memory_recall_timeout_seconds
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=self._timeout)

    # ---------------------------------------------------------------- api

    async def add(
        self,
        *,
        fact_id: int,
        text: str,
        kind: str,
        course_id: int | None,
        topic_position: int | None,
    ) -> str:
        metadata: dict[str, Any] = {"fact_id": fact_id, "kind": kind}
        # None values are dropped rather than sent as null. The docs do not
        # say null metadata is accepted, and an absent key filters the same
        # way for every query this adapter makes.
        if course_id is not None:
            metadata["course_id"] = course_id
        if topic_position is not None:
            metadata["topic_position"] = topic_position
        payload = {
            "messages": [{"role": "user", "content": text}],
            "user_id": LEARNER_USER_ID,
            "metadata": metadata,
            "infer": False,  # ML-AC-5. Never change this.
        }
        body = await self._call("add", "POST", "v3/memories/add/", payload)

        results = body.get("results")
        if results is None and body.get("status") in ("PENDING", "RUNNING"):
            raise MemoryUnavailableError("add was queued instead of stored synchronously")
        if not isinstance(results, list) or not results:
            raise MemoryUnavailableError("add returned no results")
        first = results[0]
        memory_id = first.get("id") if isinstance(first, dict) else None
        if not isinstance(memory_id, str) or not memory_id:
            raise MemoryUnavailableError("add returned a result with no memory id")
        return memory_id

    async def search(
        self, *, query: str, limit: int, course_id: int | None
    ) -> list[RecalledMemory]:
        if limit <= 0:
            return []
        payload = {"query": query, "filters": _filters(course_id), "top_k": limit}
        body = await self._call("search", "POST", "v3/memories/search/", payload)

        results = body.get("results")
        if not isinstance(results, list):
            # QA case 10: a changed field fails loudly. An empty list here
            # would read as "nothing relevant" and hide a contract change.
            raise MemoryUnavailableError("search returned no results list")
        hits = [_as_memory(item) for item in results]
        # mem0 returns best first and honours top_k; the cap is applied again
        # because the port promises at most ``limit`` and a vendor default
        # must not widen the prompt.
        return hits[:limit]

    async def delete(self, *, memory_id: str) -> None:
        # ML-AC-11. A 404 means the memory is already gone, which is the
        # outcome /forget wants, so a retried delete is not a failure.
        await self._call("delete", "DELETE", f"v1/memories/{memory_id}/", None, missing_ok=True)

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ------------------------------------------------------------ plumbing

    async def _call(
        self,
        label: str,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
        *,
        missing_ok: bool = False,
    ) -> dict[str, Any]:
        url = f"{self._base}/{path}"
        headers = {
            "Authorization": f"Token {self._key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        try:
            response = await self._client.request(
                method, url, json=payload, headers=headers, timeout=self._timeout
            )
        except httpx.TimeoutException as exc:
            raise MemoryUnavailableError(f"{label} timed out after {self._timeout}s") from exc
        except httpx.HTTPError as exc:
            raise MemoryUnavailableError(f"{label} failed: {type(exc).__name__}") from exc

        status = response.status_code
        if status == 404 and missing_ok:
            return {}
        # Only where exhaustion plausibly appears: a 400 saying "limit" is a
        # malformed request, and classing it unavailable would retry it forever.
        if status in (402, 403) and _names_a_quota(response):
            raise MemoryUnavailableError(f"{label} returned {status}: quota exhausted")
        if status in (401, 403):
            raise MemoryAuthError(f"mem0 rejected the API key ({status})")
        if status in (402, 429) or 500 <= status < 600:
            raise MemoryUnavailableError(f"{label} returned {status}")
        if status >= 400:
            # A malformed request is not cured by retrying it, so this is the
            # base error rather than "unavailable".
            raise MemoryError(f"{label} returned {status}")

        if method == "DELETE":
            return {}
        try:
            body = response.json()
        except ValueError as exc:
            raise MemoryUnavailableError(f"{label} returned a non-JSON body") from exc
        if not isinstance(body, dict):
            raise MemoryUnavailableError(f"{label} returned a non-object body")
        return body


def _filters(course_id: int | None) -> dict[str, Any]:
    """The search scope.

    Without a course, every fact for the learner is in scope, preferences
    included. With one, the course's facts plus preference facts from any
    course, because a preference ("shorter explanations, please") outlives
    the course it was stated in. ``course_id`` is sent as the same int the
    add stored; a type mismatch would match nothing and fail silently.
    """
    if course_id is None:
        return {"user_id": LEARNER_USER_ID}
    return {
        "AND": [
            {"user_id": LEARNER_USER_ID},
            {
                "OR": [
                    {"metadata": {"course_id": course_id}},
                    {"metadata": {"kind": PREFERENCE_KIND}},
                ]
            },
        ]
    }


def _as_memory(item: Any) -> RecalledMemory:
    if not isinstance(item, dict):
        raise MemoryUnavailableError("search returned a non-object hit")
    text = item.get("memory")
    if not isinstance(text, str):
        raise MemoryUnavailableError("search returned a hit with no memory text")
    score = item.get("score")
    metadata = item.get("metadata")
    return RecalledMemory(
        fact_id=_as_fact_id(metadata.get("fact_id") if isinstance(metadata, dict) else None),
        text=text,
        score=float(score)
        if isinstance(score, int | float) and not isinstance(score, bool)
        else None,
    )


def _as_fact_id(value: Any) -> int | None:
    """The Postgres id, or None for a memory Wiser did not write.

    A digit string is accepted because mem0 does not document whether it
    preserves JSON number types in metadata.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _names_a_quota(response: httpx.Response) -> bool:
    try:
        body = response.json()
    except ValueError:
        return False
    if isinstance(body, dict):
        parts = [body.get("error"), body.get("detail"), body.get("message")]
        details = body.get("details")
        if isinstance(details, dict):
            parts.append(details.get("message"))
        text = " ".join(str(part) for part in parts if part).lower()
    else:
        return False
    return _QUOTA_MARKERS.search(text) is not None
