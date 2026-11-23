---
type: adr
id: 0020
status: accepted
supersedes: null
related_feature: material-verifier
created: 2026-11-24
---

# 0020. The material verifier: stored-extract grading, a separate not-recommended flag, and a shared researcher

## Context

docs/plans/implementation_plan_material-verifier_1.md requires on-request
grading of a read-list source into one three-band verdict, a skip effect that
keeps the source but stops it being used, and up to two confirmed
alternatives found through the researcher's path.

The survey of 2026-11-24 found:

- `read_list_items.decision` allows only `accepted` and `rejected`, and there
  are no verdict columns.
- `topic_reading` returns accepted items joined on `topic_id`.
  `SAVE_READ_LIST_ITEM` leaves `course_id` and `topic_id` null and ignores a
  conflict on `(session_id, url_canonical)`, so an inserted alternative would
  be invisible to lessons.
- A question's `source_item_id` is always the topic's first reading, and
  questions are written per session at the questions step. So "unasked
  questions from a source" exist only for the open session.
- The researcher is built only inside `build_planner`, and `research_topic`
  needs caller-held usage, seen URLs and domain counts, keyed on the planner
  session.
- `CourseRecord` does not expose the course's planner session id.
- There is no existing model call that plain-language verify requests could
  ride on.

## Options Considered

### A. Grade the stored extract, mark skip with a separate flag

### B. Fetch fresh at verification, and reuse `decision = rejected` for skip

- **Risk:** a fresh fetch costs a call and can fail where the stored extract
  would not. Reusing `rejected` merges two meanings: failed at ingest, and
  graded skip by request.

## Decision

**Option A**. The user chose the stored extract and a single verdict on
2026-11-24. The specifics below form part of the decision.

1. **Owner.** `wiser.verifier`, timer kind `verifier` (research retries,
   parameter 20) and continuation owner `verifier`.
2. **Requests.** `/verify` lists the read list, numbered, with stored
   verdicts. `/verify <n>` grades item n. A plain-language request reaches the
   `verify_intent` classifier through ADR 0017 decision 3's gate. A hit sets
   a verify-confirm pending request naming the item, valid for parameter 46.
   Only "yes" starts grading.
3. **Grading input.** The stored extract (ADR 0009), including a truncated
   one, which the report notes. With no usable extract, one fetch through the
   search adapter's `contents`. If that fails, no verdict is given.
4. **Verdict.** One call (task slot `verify_grade`) returns one band (worth
   reading, mixed, skip), a justification covering relevance and quality, and
   three to five core ideas (PRD decision 6). `read_list_items` gains
   `verdict`, `verdict_justification`, `core_ideas`, `verdict_model`,
   `verified_at` and `not_recommended`. `decision` keeps its ingest meaning.
   A stored verdict is returned again without a call.
5. **Skip effect.** `not_recommended` is set, and `topic_reading` excludes
   such items, so no later lesson, question or review draws on the source.
   In practice that is the plan's "drop its questions", because questions
   are written per session from the topic's reading. The open session is not
   altered (plan M12), and answers already given are kept.
6. **Alternatives.** The researcher is built once in `factories.py` and
   passed to both the planner and the verifier, an additive change. The
   verifier supplies its own seen set (the course's read-list URLs, rejected
   ones included) and domain counts (the course's accepted items, so
   parameter 21 holds). Each verification may use parameter 48: 1 search and
   at most 6 candidate fetches. Up to parameter 45 (2) candidates that pass
   the same checks are offered, under an alternatives-pick pending request.
7. **Confirmed alternatives** are inserted with `course_id` and `topic_id`
   set, under the course's planner session id, which `CourseRecord` now
   exposes. Seen-set filtering means no URL already in that session is
   offered, so the conflict rule cannot swallow a confirmed item.
8. **Plan update.** A read-list change writes a new approved syllabus version,
   superseding the previous approved one with the op from ADR 0019, and a
   course file entry by marker. The topic spine is unchanged.

## Consequences

**Positive**

- A skip is reversible in data, and the ingest decision is never rewritten.
- One path still adds material to the read list (PRD section 9.2).
- A repeat verification costs nothing.

**Negative**

- A source that changed since ingest is graded as it was.
- The `verify_intent` call adds cost to question-like messages that pass the
  prefilter.
- The researcher's construction moves, which touches planner wiring.

**Obligations this creates**

- Migration 0005: the verdict columns.
- A labelled eval set of sources, in the style of
  `backend/evals/grading_set.json`, for the 85 percent agreement benchmark.
