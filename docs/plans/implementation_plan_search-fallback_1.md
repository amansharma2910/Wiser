---
type: implementation_plan
feature: search-fallback
version: 1
status: approved
unplanned: false
linear_issue: null
created: 2026-11-25
updated: 2026-11-25
---

# Implementation Plan: Search Fallback

**Version 1.** Phase 5 of Wiser, per PRD section 9.3 and roadmap milestone M5.
The third of three Phase 5 plans, after
docs/plans/implementation_plan_voice-answers_1.md and
docs/plans/implementation_plan_dashboard_1.md. It is the "added
implementation rather than a change to any caller" that material-researcher
M1 and ADR 0009 reserved for Octen.

## 1. Problem Statement

Exa is the only search provider. When it errors or returns nothing, the
researcher reformulates once, then retries on a timer (ADR 0009), and after
the retries are exhausted presents a thin read list with the unsourced topics
named. The material verifier's alternatives search has the same single point
of failure (ADR 0020). ADR 0009 accepted this explicitly because "there is no
second search provider until Phase 5". PRD sections 6.1 and 8.1 require
search to fall back to Octen when Exa fails.

## 2. Business Objective and End Goal

**Objective:** protect the product's first real interaction, a syllabus with
a verified read list, from a single vendor outage, and keep verifier
alternatives available under the same conditions.

**End goal:** when Exa fails or returns nothing for a query, the same query
is answered by Octen within the same pass, and its results go through exactly
the same verification as Exa's.

## 3. Users and UX

No visible change for the learner. A syllabus built partly or wholly from
Octen results looks the same as one built from Exa. The operator sees which
provider served each read list item in the stored record and in telemetry.

## 4. Functional Requirements

### Must

| ID | Requirement |
| :---- | :---- |
| M1 | **Octen adapter.** A hand-rolled `httpx` implementation of the existing `SearchAdapter` protocol (`research/base.py`) for `POST /search` on Octen's API with the `x-api-key` header, `count` set explicitly to `search_results_per_query` (Octen's default is 5), standard result type, highlights and full content off, so no hit carries page text that would bypass retrieval. Errors map to the existing taxonomy: 401 and 403 (no balance) are auth errors, 429 and the busy-period code 42901 are transient and honour `Retry-After`, and a response with no results is an empty list, not an error. Its `contents` is the shared direct page fetch, used for Octen hits (M3). It has a fake in `src/`, and recorded fixtures replayed through `httpx.MockTransport`. No Octen type crosses the boundary, enforced by an import-linter contract like the Exa one. |
| M2 | **Fallback in the researcher's search step.** The researcher holds a primary and an optional fallback adapter. In its one search step (`_search`), it calls Exa first; if Exa raises a `SearchError` or returns no hits, and the search caps allow another call, it issues the same query to Octen and returns Octen's hits. This places the fallback where the budget count and the `search_issued` event already live, instead of a composing adapter that could see neither. It is a small change to the researcher, a recorded deviation from material-researcher M1's "no change to any caller" wording; no other caller changes. |
| M3 | **Search only.** The fallback covers `search`. Exa hits keep their retrieval path (Exa's contents endpoint, then a direct page fetch). Octen hits go straight to the same direct page fetch, so they do not wait on an Exa endpoint that is probably failing too. The fetch code and verification are unchanged. |
| M4 | **Before the timer retry.** The fallback runs inside the call, before the researcher's reformulation and before any ADR 0009 timer retry. Those still run, unchanged, when both providers fail or return nothing. |
| M5 | **One provider per result set.** A result set comes from one provider only. Exa and Octen hits are never merged into one set, because the relevance bands are relative to the result set (ADR 0009) and the two providers' scores are not on a common scale. |
| M6 | **Provenance.** `SearchHit` gains a provider field set by each adapter (a shared model change, not a vendor type). Each read list item stores it in a new `provider` column, not null, with existing rows backfilled to `exa`. `search_issued` is emitted once per provider call, carrying the provider and whether the call was a fallback. |
| M7 | **Verification without a score.** Octen returns no relevance score, so the ADR 0009 score-relative bands cannot apply. Every Octen hit whose content is retrieved goes to the existing model relevance judgement, within the per-course judgement cap (`research_judgements_per_course`), raised from 10 to 30 and shared by both providers (ADR 0006 parameter 18, user's pick). A hit left unjudged because the cap is reached is rejected, as a failed judgement is today. Fetch, empty-content and domain cap rules are unchanged. A result set is never banded across providers (M5). |
| M8 | **Budget.** Every provider call counts as one search against the per-course cap (`research_searches_per_course`), so the cap stays a hard cost bound. The per-topic setting keeps its current meaning, at most two query wordings per topic, so a fallback call never blocks the reformulation. The cap is checked before the fallback call as before the first. During an Exa outage a query costs two searches, so a course can reach its cap sooner; that is the accepted trade-off. |
| M9 | **Exa auth failure.** A `SearchAuthError` from Exa falls back to Octen for that call and raises one operator alert through the ADR 0003 path, deduplicated, because a wrong key will not fix itself. |
| M10 | **Optional dependency.** With no Octen key, the researcher has no fallback and behaves as today, except for the raised shared judgement cap (M7), which applies to Exa's middle band too. The verifier's reserved fallback call is never used. A warning is logged once at startup. |
| M11 | **Verifier inherits it.** The verifier finds alternatives through the researcher's `research_topic`, so it falls back too. Its allowance becomes 1 search plus 1 call reserved for the fallback provider (ADR 0006 parameter 48, user's pick), so with no Octen key it behaves as today. |
| M12 | **Fakes.** Tests script Exa failure, Exa empty, Octen failure, Octen empty and a cap reached between the two calls with the fakes, and assert the call order, the provenance, the judgement path for Octen hits, and the budget counts, with no network calls. |

### Should

| ID | Requirement |
| :---- | :---- |
| S1 | A CLI command that runs one query against Octen alone and prints the hits with their model judgements, for checking judgement behaviour on real Octen results before release. |
| S2 | A per-provider counter on the health view: searches served by Exa, by Octen, and failed, over the last 24 hours. |

### Could

| ID | Requirement |
| :---- | :---- |
| C1 | A short circuit that skips Exa for a configured period after repeated failures, so an outage does not cost a failed call per query. |

### Won't (this phase)

Octen for content extraction. Merging or reranking results across providers.
Choosing a provider per query by quality. Octen as the primary provider.

## 5. Non-Functional Requirements

- **Latency:** a fallback adds at most one Octen call per query inside the
  existing research step budget. Octen has its own configured timeout.
- **Cost:** bounded by the existing search and judgement caps (M7, M8).
  Octen search is about 1 USD per 1,000 calls at the time of writing, with
  5 USD of free credit at signup. In normal operation, Exa succeeding, Octen
  costs nothing.
- **Async:** async `httpx` only (ADR 0002). No vendor SDK.
- **Untrusted content:** Octen results are data, never instructions, as for
  Exa (PRD section 7.1).
- **Secrets:** the Octen key in the environment only.

## 6. Inputs and Outputs

**Inputs:** a search query and limit, from the researcher or the verifier.

**Outputs:** a list of `SearchHit` from one provider, a provider field on
each stored read list item, budget counter increments, telemetry, and at most
one alert per Exa auth failure.

## 7. Success Criteria

1. With Exa scripted to fail, a course is planned with a verified read list
   from Octen, and each item records Octen as its provider (PRD section 8.1).
2. With Exa scripted to return nothing, the same query goes to Octen before
   any reformulation or timer retry.
3. With both failing, behaviour matches today's ADR 0009 path exactly.
4. No result set mixes providers.
5. Search caps hold with fallback calls counted.
6. With no Octen key, behaviour matches today's except for the raised
   judgement cap, and the verifier never makes a second search.
7. Verifier alternatives fall back with no change to verifier code.
8. Every accepted Octen hit has passed a model judgement.

## 8. Failure Handling and Fallbacks

| Failure | Behaviour |
| :---- | :---- |
| Exa error or empty | Same query to Octen (M2). |
| Octen error or empty after Exa failed | The call returns empty or raises as Exa would have, and the ADR 0009 reformulation and timer retry take over. |
| Exa auth failure | Octen for the call, one alert (M9). |
| Octen auth failure | Logged and alerted once; the fallback is treated as unavailable until fixed. Exa behaviour unchanged. |
| Search cap reached before the fallback | No fallback call. The existing budget-exhausted path applies. |
| Octen balance exhausted (403) | Treated as an auth error: alerted once, fallback unavailable until fixed. |
| Judgement cap reached with Octen hits unjudged | Those hits are rejected; the topic may end thinner and is named as unsourced if nothing was accepted, as today. |

## 9. Non-Goals

Carried forward from PRD section 1: multiple users, more than one course at a
time, payments, long-running subjects, a native mobile app, and any component
from TheAgentic library. Also out of scope: Octen extraction, cross-provider
ranking, and changing the relevance band rule.

## 10. Open Questions

None open. Resolved on 2026-11-25:

1. **Trigger and scope.** Search only, run immediately when Exa errors or
   returns nothing, before the ADR 0009 reformulation and timer retry; page
   fetch and verification unchanged (user).
2. **Octen API.** `POST /search` with `x-api-key`, per Octen's documentation,
   which also publishes a field-by-field Exa migration guide (M1).
3. **Scores.** Octen has none; every Octen hit goes to the model judgement
   within the shared cap, raised to 30 in architecture-mode (user, M7).
4. **Budget accounting.** Each provider call counts (user, M8).
5. **Where the fallback lives.** The researcher's search step, where the
   budget count and telemetry already are (M2).
6. **`contents` on the Octen adapter.** The shared direct fetch, used for
   Octen hits (M1, M3, revised in architecture-mode).
7. **Provenance storage.** A `provider` column on the read list item,
   existing rows backfilled to `exa` (M6).

## 11. Chosen Approach

Decided in architecture-mode on 2026-11-25. ADR 0024, with ADR 0006 Part 6.

- **Adapter.** `wiser.research.octen` on `httpx`, `count` set explicitly,
  highlights and full content off, no score, and an import fence. The direct
  page fetch moves out of the Exa adapter into a shared module.
- **Fallback.** In the researcher's `_search`: Exa, then Octen on error or
  no hits if the course cap allows, each call counted and emitted with its
  provider. Both failing leaves the existing reformulation and timer retry.
- **Banding.** Octen result sets skip banding and every hit is judged by the
  model, within a shared cap raised to 30 per course.
- **Verifier.** 1 search plus 1 call reserved for Octen per verification.
- **Provenance and alerts.** A `provider` column on `read_list_items`
  backfilled to `exa`, the provider in the verifier's candidate payload, and
  a deduplicated `SEARCH_AUTH` alert from the researcher.
- **Migration 0006** carries the provider column.

## 12. QA

Defined in qa-mode on 2026-11-25. Test strategy as in Phase 2: the fake
search adapters (one scripted as Exa, one as Octen), the fake gateway,
Postgres, and recorded fixtures through `httpx.MockTransport`. Shared Phase 5
criteria (P5-AC) live in docs/plans/implementation_plan_voice-answers_1.md
and apply here. The release rule carries over (user, 2026-11-25). The edge
case of the course cap running out between the Exa call and the fallback was
not promoted, so it is advisory; the cap itself is a spend criterion and
blocks.

**Test aids.** An outage is simulated manually by pointing
`WISER_EXA_BASE_URL` at an address that refuses connections, which the Exa
adapter reports as a transient error. `wiser octen-search "<query>"` (plan
S1) prints Octen's hits with their judgements.

### 12.1 Acceptance Criteria

| ID | Criterion | Pass condition |
| :---- | :---- | :---- |
| SF-AC-1 | Octen answers when Exa errors | With Exa raising a transient or auth error, the same query goes to Octen in the same step, before any reformulation or timer retry, and accepted items record provider `octen` |
| SF-AC-2 | Octen answers when Exa is empty | With Exa returning no hits, the same query goes to Octen before the reformulation |
| SF-AC-3 | Both failing changes nothing else | With both providers failing or empty, the reformulation and the ADR 0009 timer retry run exactly as today, and the primary's error is the one that propagates |
| SF-AC-4 | Every call is counted and visible | Each provider call increments the course search count by one, emits one `search_issued` carrying `provider` and `fallback`, and writes one INFO log line with the provider, fallback flag and outcome and never the query |
| SF-AC-5 | The course caps hold | Across a whole planning pass with Exa failing every call, provider calls never exceed `research_searches_per_course`, retrievals never exceed `research_retrievals_per_course`, and judgements never exceed the shared cap of 30 |
| SF-AC-6 | No fallback when the cap is spent | With one search left, a failed Exa call spends it and no Octen call is made; the existing budget-exhausted path applies. Advisory (edge case not promoted) |
| SF-AC-7 | Reformulation survives a fallback | After an Exa failure and an empty Octen answer, the topic still gets its one reformulated query |
| SF-AC-8 | No Octen hit is accepted unjudged | Octen result sets skip banding. Every Octen hit is fetched by the direct fetch, never by Exa's contents endpoint, and accepted only after a model judgement. Hits left when the shared judgement cap of 30 is spent are rejected |
| SF-AC-9 | Octen-sourced items ground quizzes | Questions for a topic sourced from Octen are written from the stored extract, as for Exa items |
| SF-AC-10 | The adapter speaks Octen correctly | The request sets `count` to `search_results_per_query`, standard results, highlights and full content off. Hits carry no `score` and no `text`. 401 and 403 raise auth errors, 429 and 42901 raise transient errors honouring `Retry-After` within parameter 58, and an empty result is an empty list |
| SF-AC-11 | Provenance is recorded everywhere | Every read list item has `provider`; Phase 4 rows read `exa` after migration 0006; the verifier's candidate payload carries the provider, and a pending request without one is stored as `exa` |
| SF-AC-12 | The verifier falls back, and only to Octen | In each verification attempt, an Exa failure uses the reserved call on Octen. With no Octen key, each attempt makes at most one search and never reformulates with the reserved call; the existing timer retries make further attempts as today |
| SF-AC-13 | Auth problems alert once | An Exa auth error raises one deduplicated `SEARCH_AUTH` alert and still falls back. An Octen 401 or 403 raises one alert keyed to Octen and disables the fallback until restart |
| SF-AC-14 | No key, as today | With no Octen key, startup logs one warning and planning behaves as today apart from the raised judgement cap |
| SF-AC-15 | A real outage still plans a course | With Exa unreachable, a real two-week course is planned with at least 70 percent of its topics sourced from Octen, every accepted link verified, and any unsourced topic named as such. Manual, test 45 |
| SF-AC-16 | `wiser octen-search` explains itself | It prints hits and judgements for one query. Advisory |
| SF-AC-17 | Calls are counted per provider | **Added 2026-11-25 (S2).** Every provider call writes one `search_calls` row without the query. `/health` and the dashboard strip show the last 24 hours' calls served by Exa, served by Octen, failed and empty; older rows are not counted. A failed ledger write never fails research. Advisory |
| SF-AC-18 | An Exa outage stops costing a call per query | **Added 2026-11-25 (C1).** After parameter 60's consecutive Exa errors, queries go to Octen alone for parameter 61's period, marked `short_circuit`, with one `search_circuit_opened`. Octen's error propagates while Exa is skipped. Empty Exa answers never open it, it never opens without Octen, and after the period Exa is tried once more. Advisory |

### 12.2 Evaluation Criteria

- **Blocking:** SF-AC-1 to SF-AC-5, SF-AC-7 to SF-AC-15, and P5-AC-1 to
  P5-AC-5. **Advisory:** SF-AC-6 and SF-AC-16.
- SF-AC-8 and SF-AC-9 carry the PRD section 5.2 rule that nothing reaches
  the read list unverified and quizzes come from fetched content. A failure
  in either is a design defect, not a test to adjust.
- IDs are appended, never renumbered. Flakiness is failure.

### 12.3 Automated Test Cases

**Unit, fast, no I/O**

1. The fallback decision table: Exa ok, empty, transient, auth; Octen ok, empty, error; cap remaining or spent (SF-AC-1 to SF-AC-3, SF-AC-6)
2. Octen result sets bypassing banding, and the judgement cap boundary at 30 (SF-AC-8)

**Integration, fakes plus Postgres**

3. A planning pass with Exa failing every call: counts, telemetry, provenance and the cap (SF-AC-1, SF-AC-4, SF-AC-5, SF-AC-11)
4. Exa empty then Octen; Exa error then Octen empty then the reformulation (SF-AC-2, SF-AC-7)
5. Both failing, through to the timer retry (SF-AC-3)
6. Retrieval for Octen hits uses the direct fetch only; an unjudged hit at the cap is rejected (SF-AC-8)
7. A lesson's questions for an Octen-sourced topic cite its stored extract (SF-AC-9)
8. Verifier alternatives with Exa failing, with and without an Octen key; a pending request without a provider (SF-AC-11, SF-AC-12)
9. Repeated Exa and Octen auth errors and the alert count (SF-AC-13)
10. No Octen key (SF-AC-14)

**Contract**

11. Recorded Octen search responses (results, empty), and 401, 403, 429 with `Retry-After`, and 42901 envelopes (SF-AC-10)
12. The shared direct fetch, moved from the Exa adapter, against its existing fixtures unchanged

**Static**

13. The Octen import contract and secret scan entry (P5-AC-3)

**Added 2026-11-25** (numbered on), in `test_surfaces_extras_cases.py`

14. An Exa error and an Octen answer counted in `search_calls`, with an older row outside the window, read through `/health` and the dashboard strip (SF-AC-17)
15. Repeated Exa errors opening the short circuit, Octen's error while open, the period ending, empty answers, and no fallback (SF-AC-18)

### 12.4 Edge Cases to Handle

| Edge case | Required behaviour |
| :---- | :---- |
| Exa returns hits that all fail retrieval | Not a fallback trigger: the call returned hits. The existing path rejects them |
| Octen returns the same URL Exa returned earlier in the course | Deduplicated by the existing seen set |
| Octen returns pages over the domain cap | The existing domain cap applies |
| Octen's `Retry-After` exceeds parameter 58 | Treated as a transient failure for this call; no wait beyond the timeout |
| Octen balance runs out mid-course | 403, one alert, fallback disabled until restart (SF-AC-13) |
| Exa recovers mid-pass | The next query goes to Exa first again, unless the short circuit (C1, built 2026-11-25) is open; then Exa is tried again when its period ends (SF-AC-18) |
