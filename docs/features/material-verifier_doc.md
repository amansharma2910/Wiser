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
| Must (M1 to M15) | 15 | 15. M15's `backend/evals/source_set.json` is drafted (10 sources) but not yet confirmed by a person |
| Should (S1, S2) | 2 | 2: `/verify <n> again` regrades; `wiser verify-source --item N` grades one reading with nothing stored or sent |
| Could (C1) | 1 | 0 |
| Acceptance criteria MV-AC-1 to 16 | 16 | 14 automated since the second pass, including a mixed verdict, crash exactly-once and regrade. MV-AC-13's gate is `wiser verify-eval` and MV-AC-14's report is `wiser verify-intent-eval`, both tested against the fake gateway; their real runs need the drafted sets confirmed by a person (manual test 35) |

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
  per-course limits. Since Phase 5, when an Octen fallback is configured,
  one more search is held in reserve for Octen alone (ADR 0024 decision 7),
  so a verification can fall back but never reformulates with that call. Candidates are held in the pending request until
  picked. A confirmed one is inserted with `course_id` and `topic_id` under
  the course's planner session, followed by a new approved syllabus version
  and a course file entry.
- **Research retries** (ADR 0020 decision 1). A search failure while
  finding alternatives sets a `verifier` timer (purpose
  `alternatives_retry`) on the research retry schedule, parameter 20 (60,
  300, then 900 seconds), and the learner is told once that Wiser will try
  again. The verdict and skip effect are already committed, so a retry only
  looks for alternatives. It is dropped if the course is no longer active,
  the item is no longer a skip, or a pending request already stands. When
  the schedule is used up, the skip stands with no alternative offered.
- **Spend.** Every call checks the run ceiling first; at it, verification
  answers "unavailable now" and the course is never paused.

## Operator Commands

- `wiser verify-source --item N`: grade one reading against the real
  gateway, with nothing stored or sent.
- `wiser verify-eval [--draft]`: the MV-AC-13 gate over
  `backend/evals/source_set.json`, at least 8 of 10. Exits 3 on an
  unconfirmed set without `--draft`.
- `wiser verify-intent-eval [--draft]`: MV-AC-14, advisory, over
  `backend/evals/verify_intent_set.json`, listing false positives and misses.

## Key Files and Entry Points

| File | Holds |
| :---- | :---- |
| `backend/src/wiser/verifier/service.py` | `Verifier`: `claims_pending`, `has_read_list`, commands, the intent and grade steps, alternatives and picks |
| `backend/src/wiser/worker/handler.py` | `verify_gate` and the routing order that reaches the verifier |
| `backend/src/wiser/repository.py` | `SAVE_VERDICT`, `ADD_ALTERNATIVE`, `SAVE_APPROVED_SYLLABUS_VERSION`, `course_read_list` |

## Interfaces and Contracts

- **Command** `/verify [n] [again]` during a live course. **Continuations**
  owned `verifier`: `intent` and `grade`. **Timer kind** `verifier`, payload
  `purpose` (`alternatives_retry`), `course_id`, `item_id`, `item_index` and
  `attempt`.
- **Columns** on `read_list_items`: `verdict`, `verdict_justification`,
  `core_ideas`, `verdict_model`, `verified_at`, `not_recommended`.
- **Settings**: `WISER_VERIFIER_ALTERNATIVES` (2),
  `WISER_VERIFIER_CONFIRM_MINUTES` (10), `WISER_VERIFIER_MAX_SEARCHES` (1),
  `WISER_VERIFIER_MAX_FETCHES` (6), `WISER_VERIFIER_FALLBACK_SEARCHES` (1,
  Phase 5).
- **Telemetry**: `verify_requested`, `verify_confirmation_offered`,
  `source_verified`, `source_unreadable`, `alternatives_offered`,
  `alternatives_resolved`, and the course planner's
  `research_retry_scheduled` with an extra `owner: verifier` property for a
  retry. The material-verifier tracking plan does not yet list that event.

## Deviations From the Plan

- The pasted-link path is deterministic rather than classified: it is
  cheaper and cannot misread.

## Known Limits

- Alternatives offered by a retry are a message Wiser starts, so they are
  held in quiet hours. If they are released after the 10 minute pick window
  (parameter 46), the first reply lapses the offer.

## Pointers

Start at `Verifier.handle`, then `_grade` and `_offer`. The cases in
`backend/tests/integration/test_verifier_cases.py` cover the command path,
skip and pick, plain language, the pending-request clashes and the research
retries (`TestResearchRetry`, including a crash inside a retry run); manual tests
33, 34 and 36 repeat them with the real vendors.
