"""The memory adapter interface.

ADR 0013: learner facts live in Postgres as the record, and hosted mem0 is a
recall index over them, called with ``infer: false`` only so that mem0 runs no
model of its own and every extraction call stays in the OpenRouter ledger.
No mem0 type crosses this boundary (memory-layer M11), and an import-linter
contract keeps the vendor module out of the processing core.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


class MemoryError(Exception):
    """Any mem0 failure. Recall falls back to Postgres; a write is retried."""


class MemoryUnavailableError(MemoryError):
    """A timeout, a 5XX, a rate limit or an exhausted quota."""


class MemoryAuthError(MemoryError):
    """The key is wrong or revoked."""


@dataclass(frozen=True)
class RecalledMemory:
    """One search hit. ``fact_id`` is the Postgres id Wiser stored in the
    memory's metadata; a memory without one was not written by Wiser and is
    ignored for recall."""

    fact_id: int | None
    text: str
    score: float | None = None


@runtime_checkable
class MemoryAdapter(Protocol):
    name: str

    async def add(
        self,
        *,
        fact_id: int,
        text: str,
        kind: str,
        course_id: int | None,
        topic_position: int | None,
    ) -> str:
        """Store one fact verbatim and return mem0's id for it.

        Must send ``infer: false`` (ML-AC-5). Raises a MemoryError subclass.
        """
        ...

    async def search(
        self, *, query: str, limit: int, course_id: int | None
    ) -> list[RecalledMemory]:
        """Facts relevant to ``query``, best first, at most ``limit``."""
        ...

    async def delete(self, *, memory_id: str) -> None:
        """Delete one memory. Raises a MemoryError subclass on failure."""
        ...

    async def close(self) -> None: ...
