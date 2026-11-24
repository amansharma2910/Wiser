# Material Verifier

Plan: docs/plans/implementation_plan_material-verifier_1.md (v1, approved).
ADRs 0017 and 0020, ADR 0006 Part 5 (parameters 45, 46, 48). Built
2026-11-24 on `feat/accountability`, unshipped, and not yet run against the
real vendors.

## What It Does

The learner asks Wiser to check a reading on the read list: `/verify` lists
it numbered, `/verify 2` grades item 2, and a plain message such as "is the
second link any good?" is recognised and confirmed with a "yes" before
anything is graded. The report is one verdict (worth reading, mixed or
skip), a justification covering relevance and quality, and three to five
core ideas. A skip keeps the source on the list, marked not recommended, and
stops it reaching later lessons, questions and reviews. Up to two
alternatives that pass the researcher's checks are offered; the learner
picks "1", "2", "both" or "none", and confirmed ones join the topic.

## Status Against the Plan

| Group | Count | Implemented |
| :---- | :---- | :---- |
| Must (M1 to M15) | 15 | 14. M15, the labelled `source_set.json`, is not written yet |
| Should (S1, S2) | 2 | 1: `/verify <n> again` regrades. There is no CLI that verifies without sending |
| Could (C1) | 1 | 0 |
| Acceptance criteria MV-AC-1 to 16 | 16 | 11 automated. Not automated: MV-AC-10 (a mixed verdict), MV-AC-12 (crash exactly-once), MV-AC-13 (the 8 of 10 gate: no labelled set and no eval command yet, so manual test 35 cannot run), MV-AC-14 (advisory), and MV-AC-16 (regrade, advisory) |

## Implementation Detail

- **Requests.** `/verify` and `/verify <n>` are deterministic. A pasted link
  is matched against the read list with no model call: on the list, it asks
  to confirm that item; off it, it says only read-list items can be
  verified. Other messages that pass the router's verify gate go to the
  `verify_intent` classifier in a step of their own. A hit sets a
  `verify_confirm` pending request; anything else is handed back to the
  session engine once.
- **Pending requests** live in `courses.pending_request`, one at a time.
  Setting one clears an end-course request, and `/endcourse` clears one, so
  the newest stands. A reply matching the request's exact grammar within 10
  minutes is taken; anything else clears it and routes on.
- **Grading** uses the stored extract as stored, noting truncation. With no
  usable extract, one fetch through the search adapter; a failed fetch gives
  no verdict. One `verify_grade` call returns the verdict, which is stored
  on the read-list item; a repeat request returns it with no call.
- **Skip.** `not_recommended` is set and `decision` keeps its ingest meaning.
  `topic_reading` excludes not-recommended items, so the topic's later
  lessons and questions draw on the alternatives, or on the lesson alone.
- **Alternatives** come from the planner's own researcher, with the course's
  seen URLs and domain counts, and parameter 48 enforced by starting the
  researcher's usage counters one search and six fetches short of their
  per-course limits. Candidates are held in the pending request until
  picked. A confirmed one is inserted with `course_id` and `topic_id` under
  the course's planner session, followed by a new approved syllabus version
  and a course file entry.
- **Spend.** Every call checks the run ceiling first; at it, verification
  answers "unavailable now" and the course is never paused.

## Key Files and Entry Points

| File | Holds |
| :---- | :---- |
| `backend/src/wiser/verifier/service.py` | `Verifier`: `claims_pending`, `has_read_list`, commands, the intent and grade steps, alternatives and picks |
| `backend/src/wiser/worker/handler.py` | `verify_gate` and the routing order that reaches the verifier |
| `backend/src/wiser/repository.py` | `SAVE_VERDICT`, `ADD_ALTERNATIVE`, `SAVE_APPROVED_SYLLABUS_VERSION`, `course_read_list` |

## Interfaces and Contracts

- **Command** `/verify [n] [again]` during a live course. **Continuations**
  owned `verifier`: `intent` and `grade`. The `verifier` timer kind is routed
  but nothing sets one yet.
- **Columns** on `read_list_items`: `verdict`, `verdict_justification`,
  `core_ideas`, `verdict_model`, `verified_at`, `not_recommended`.
- **Settings**: `WISER_VERIFIER_ALTERNATIVES` (2),
  `WISER_VERIFIER_CONFIRM_MINUTES` (10), `WISER_VERIFIER_MAX_SEARCHES` (1),
  `WISER_VERIFIER_MAX_FETCHES` (6).
- **Telemetry**: `verify_requested`, `verify_confirmation_offered`,
  `source_verified`, `source_unreadable`, `alternatives_offered`,
  `alternatives_resolved`.

## Deviations From the Plan

- The pasted-link path is deterministic rather than classified: it is
  cheaper and cannot misread.
- Research retries on the `verifier` timer kind (ADR 0020 decision 1) are
  not built: a search failure during alternatives is logged and the skip
  stands with no alternative offered.

## Pointers

Start at `Verifier.handle`, then `_grade` and `_offer`. The cases in
`backend/tests/integration/test_verifier_cases.py` cover the command path,
skip and pick, plain language and the pending-request clashes; manual tests
33, 34 and 36 repeat them with the real vendors.
