---
type: tracking_plan
feature: memory-layer
status: draft
review_due: null
linear_issue: null
created: 2026-11-21
updated: 2026-11-21
---

# Tracking Plan: Memory Layer

## 1. Objective Anchor

The plan's stated objective is that sessions get better as the course goes on,
because what the agent learned about the learner is used in later sessions.
That serves business goal 2 indirectly: a misconception remembered and
addressed is understanding that rises.

This plan cannot isolate memory's contribution from the review loop's. A
misconception resolved on review could have been resolved by the review
alone. The north star is therefore a measure of whether remembered problems
get fixed, not proof that memory fixed them, and the review should read it
that way.

Two things were rejected as vanity. **Facts stored** grows with every wrong
answer, so it rises as the learner struggles. **Recall calls made** counts
plumbing.

## 2. North Star

**Misconception resolution rate**: of topics with at least one recorded
misconception, the share whose most recent review was answered correct.

Target: **at least 60 percent**, provisional until one course has run.

## 3. Leading Indicators

| Indicator | Traces to | Target | Why it leads |
| :---- | :---- | :---- | :---- |
| Recall hit rate | M8 | At least 90% of lesson and question-writing calls on a topic with facts receive at least one fact | Facts that are stored but never recalled cannot help |
| Semantic recall share | ADR 0013 | Tracked | The share of recalls served by mem0 rather than the Postgres fallback. Near zero means mem0 is not earning its place, which is the evidence for ADR 0013's option C |
| Sync lag | ML-AC-7 | Median under 60 seconds | Long lag means recall is running on the fallback more than it should |

## 4. Guardrails

| Guardrail | Value | Source |
| :---- | :---- | :---- |
| mem0 adds without `infer: false` | **Zero** | ML-AC-5. One means model spend outside the ledger |
| Facts lost to a mem0 outage | **Zero** | ML-AC-7 |
| Sessions delayed or failed by mem0 | **Zero** | ML-AC-6 |
| Course file writes refused for a damaged marker | **Zero**, and every one investigated | ML-AC-2 |
| Duplicate blocks for one marker | **Zero** | ML-AC-1 |

## 5. Event Taxonomy

Five events. **No property carries fact text.**

| Event | Properties | Fires at |
| :---- | :---- | :---- |
| `fact_written` | `course_id`, `kind` (`misconception`, `worked_explanation` or `preference`), `topic_position` | In the commit that writes the fact row |
| `fact_synced` | `kind`, `lag_s` | When mem0 confirms the add and the synced mark commits |
| `facts_recalled` | `course_id`, `purpose` (`lesson`, `questions` or `feedback`), `count`, `source` (`mem0` or `postgres`), `latency_ms`, `cross_course` | After each recall. `cross_course` counts preferences recalled from an earlier course (S3, committed 2026-11-21) |
| `memory_unavailable` | `operation` (`add`, `search` or `delete`), `error_class` | When a mem0 call fails or times out |
| `fact_forgotten` | `kind`, `mem0_deleted` | On `/forget` (S2, committed 2026-11-21) |

## 6. Unit Economics

| Measure | Definition | Target | Ceiling |
| :---- | :---- | :---- | :---- |
| Extraction cost per fact | Model spend attributable to producing a fact | **Zero** for misconceptions and worked explanations, which come from the grader's existing output | Counts toward the run ceiling |
| mem0 adds per course | Count of `fact_synced` | About 30 to 60 | mem0's free plan allows 10,000 adds a month |
| mem0 retrievals per course | Count of `facts_recalled` with source `mem0` | About 70 | mem0's free plan allows 1,000 retrievals a month for the first 30 days, then 10,000 with the account's own key |
| Embedding spend on the account's own key | Spend reported by the key's provider, if mem0 requires a key after the free period | Tracked. Expected to be small, but unmeasured | A spend limit set at the provider. This spend is outside the OpenRouter ledger, a deviation recorded in the ADR 0013 amendment of 2026-11-21 |

The retrieval row is the one to watch. At about five recalls per session a
course stays well inside the limit, but repeated test runs during development
do not.

## 7. Review Checkpoint

Shared with the session engine: **seven days after the first course's
approved end date, or 45 days after ship, whichever is first.**

The review answers:

1. What was the misconception resolution rate?
2. What share of recalls came from mem0, and what did the account's own key
   cost if one was needed? The user chose on 2026-11-21 to supply a key
   rather than drop mem0. If the semantic share was low, does that choice
   still hold, or is ADR 0013's option C, Postgres recall only, now better?
3. Did any guardrail fire?

## 8. Instrumentation Gate

The same PostHog gate as every earlier plan. Facts, kinds, sync state and the
topics they belong to are in Postgres.
