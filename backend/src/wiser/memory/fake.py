"""A scripted mem0 for tests: outages, quota exhaustion and failed deletes."""

from __future__ import annotations

from typing import Any

from wiser.memory.base import MemoryUnavailableError, RecalledMemory


class FakeMemoryAdapter:
    name = "fake"

    def __init__(self) -> None:
        self.memories: dict[str, dict[str, Any]] = {}
        self.calls: list[dict[str, Any]] = []
        self.fail_with: type[Exception] | None = None
        self.fail_forever: bool = False
        self.fail_next: int = 0
        self.closed = False
        self._next_id = 1

    def _maybe_fail(self) -> None:
        if self.fail_forever or self.fail_next > 0:
            if not self.fail_forever:
                self.fail_next -= 1
            raise (self.fail_with or MemoryUnavailableError)("simulated mem0 failure")

    async def add(
        self,
        *,
        fact_id: int,
        text: str,
        kind: str,
        course_id: int | None,
        topic_position: int | None,
    ) -> str:
        self.calls.append({"op": "add", "fact_id": fact_id, "infer": False})
        self._maybe_fail()
        memory_id = f"mem-{self._next_id}"
        self._next_id += 1
        self.memories[memory_id] = {
            "fact_id": fact_id,
            "text": text,
            "kind": kind,
            "course_id": course_id,
            "topic_position": topic_position,
        }
        return memory_id

    async def search(
        self, *, query: str, limit: int, course_id: int | None
    ) -> list[RecalledMemory]:
        self.calls.append({"op": "search", "limit": limit})
        self._maybe_fail()
        hits = [
            RecalledMemory(fact_id=memory["fact_id"], text=memory["text"], score=0.9)
            for memory in self.memories.values()
            if memory["kind"] == "preference" or course_id in (None, memory["course_id"])
        ]
        return hits[:limit]

    async def delete(self, *, memory_id: str) -> None:
        self.calls.append({"op": "delete", "memory_id": memory_id})
        self._maybe_fail()
        self.memories.pop(memory_id, None)

    async def close(self) -> None:
        self.closed = True
