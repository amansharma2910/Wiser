# Memory Layer

Plan: docs/plans/implementation_plan_memory-layer_1.md (v1, approved). ADR
0013 with its amendment, ADR 0006 parameters 33 and 34. Built 2026-11-21,
unshipped; the mem0 adapter has not yet been called against the live API.

## What It Does

What Wiser learns about the learner shapes later sessions. Misconceptions
come from the grader's output, explanations that worked are recorded when a
topic's review is answered correct after a miss, and stated preferences
("please use more worked examples") are recorded from chat. Lessons and
question writing recall up to eight relevant facts. The course file gains a
narrative entry per session and a log of what was reported to the learner.

## Status Against the Plan

| Group | Count | Implemented |
| :---- | :---- | :---- |
| Must (M1 to M12, with S1 promoted) | 13 | 13 |
| Should (S2, S3) | 2 | 2: `/memory` and `/forget`, preferences carried across courses |
| Acceptance criteria ML-AC-1 to 14 | 14 | 12 automated. ML-AC-13 is the restore drill (manual test 25); ML-AC-1's retry after `crash_after_markdown` is proven by the marker writer's purity in unit tests rather than a crash test |

## Implementation Detail

- **The record and the index (ADR 0013).** `learner_facts` in Postgres holds
  every fact with its kind, course and topic. mem0 holds a searchable copy,
  added with `infer: false` only, so mem0 runs no model. Sync and delete
  state are columns on the fact row.
- **Writing.** A fact is written in the same commit as the grade or message
  that produced it, with key-shaped strings redacted (M10), and a
  `memory_sync` session timer is armed two seconds out.
- **Syncing.** `LearnerMemory.sync_due` drains unsynced facts and pending
  deletes in batches. A failure schedules the fact's retry with backoff and
  re-arms the drain; nothing is lost to an outage (ML-AC-7). The
  `crash_after_memory_sync` fault point covers the window between a mem0 add
  and its synced mark.
- **Recall.** mem0 search bounded by a 3 second timeout, mapped back to the
  record by the fact id in each memory's metadata. On any failure, a
  topic-keyed Postgres query. Misconceptions are recalled only within their
  own course; preferences carry across courses.
- **Course file entries.** `session/entries.py` upserts blocks bracketed by
  hidden markers, through the planner's atomic write, file first and then the
  commit. A session entry per session under "Sessions", a dated line per
  session close, course closing, pause and resume under "Reported to the
  learner". A damaged marker is refused and fails the step.

## Key Files and Entry Points

| File | What it holds |
| :---- | :---- |
| `backend/src/wiser/session/memory.py` | `LearnerMemory`: `recall`, `sync_due` |
| `backend/src/wiser/session/entries.py` | `upsert`, `check_markers` |
| `backend/src/wiser/memory/base.py` | The `MemoryAdapter` port and its errors |
| `backend/src/wiser/memory/mem0.py` | The hosted mem0 adapter on httpx |
| `backend/src/wiser/memory/fake.py` | Scripted outages, quota and failed deletes |

## Interfaces and Contracts

```python
class MemoryAdapter(Protocol):
    async def add(*, fact_id, text, kind, course_id, topic_position) -> str
    async def search(*, query, limit, course_id) -> list[RecalledMemory]
    async def delete(*, memory_id) -> None
```

The adapter authenticates with `Authorization: Token <key>`, adds through
`POST /v3/memories/add/` with `infer: false`, searches through
`POST /v3/memories/search/` with filters, and deletes through
`DELETE /v1/memories/{id}/` (a 404 counts as deleted). The import contract
ML-AC-10 keeps `memory.mem0` out of the processing core. Domain ops
`SAVE_FACT`, `MARK_FACT_SYNCED`, `MARK_FACT_SYNC_FAILED`, `FORGET_FACT` and
`MARK_FACT_DELETED`. Telemetry: the five events in
docs/metrics/memory-layer_tracking_plan.md.

## Deviations From the Plan

1. **Preferences are recognised by a narrow phrase pattern** in
   `session/state.py`, which ADR 0013 decision 2 allows (recognised in
   routing). Phrasing outside it is not recorded; widen the pattern from what
   manual testing shows.

## Pointers for Developers

- Tests: `TestLearnerMemory` and `TestPreferencesAcrossCourses` in
  `backend/tests/integration/test_learning_edges_cases.py`, and
  `backend/tests/contract/test_mem0_contract.py`.

## Open Obligations

- **Confirm the mem0 API against a live account**: the nested AND/OR search
  filter, quota responses, and whether `infer: false` adds need the account's
  own model key after the free period (the ADR 0013 amendment says supply
  one). The adapter's module docstring lists what was verified on 2026-11-21
  and what was assumed.
- The restore drill (ML-AC-13, manual test 25).
