---
type: adr
id: 0024
status: accepted
supersedes: null
related_feature: search-fallback
created: 2026-11-25
---

# 0024. Octen as a search fallback inside the researcher's search step

## Context

docs/plans/implementation_plan_search-fallback_1.md requires Octen to answer
the same query when Exa errors or returns nothing, before any reformulation
or timer retry, with every provider call counted against the search caps and
every Octen hit judged by the model, because Octen returns no relevance
score.

Octen's documentation (read 2026-11-25): `POST https://api.octen.ai/search`,
`x-api-key` or bearer auth, `count` 1 to 100 with a default of 5, results with
`title`, `url`, `highlight`, `full_content` and `time_published`, no score
field. 401 is a bad key, 403 an empty balance, 429 and code 42901 are rate
limits with `Retry-After`. An empty result is `code: 0` with no results.

The survey of 2026-11-25 found:

- `_search` emits `search_issued`, increments `usage.searches` and calls the
  adapter, with no cap check and no error handling. A `SearchError` leaves
  `research_topic`, and the planner and verifier retry it on a timer.
- The per-topic limit is a config comparison inside the reformulation, not a
  counter.
- An all-unscored result set is rejected by the bands before retrieval, and a
  hit with non-empty `text` skips retrieval.
- Retrieval uses the one injected adapter. `ExaAdapter.contents` already
  falls back to a direct fetch per URL when Exa fails.
- The verifier preloads usage so that only one search remains and allows two
  judgements. A failed Exa call would leave nothing for a fallback.
- The researcher has no alerter, and nothing alerts on a search auth
  failure.
- The judgement cap is 10 per course (ADR 0006 parameter 18).

## Options Considered

### Where the fallback lives (decided at plan approval)

- **A. In the researcher's search step**, where the count and the telemetry
  already are.
- **B. A composing adapter.** Keeps callers untouched but cannot see the
  budget or emit per-call telemetry.

### The judgement bound for scoreless hits

- **A. A separate Octen allowance per topic.**
- **B. Raise the shared per-course cap.** Simple, and also lets Exa's middle
  band escalate more in normal operation.
- **C. Keep 10 and accept thinner read lists** during an outage.

### The verifier

- **A. Allow two provider calls per verification.**
- **B. No fallback for alternatives.**

## Decision

**Fallback in the researcher, a raised shared cap of 30, and two verifier
provider calls**, chosen by the user on 2026-11-25. The specifics below form
part of the decision.

1. **Adapter.** `OctenAdapter` in `wiser.research.octen`, hand-rolled on
   `httpx`, implements `SearchAdapter`. It sends `count` equal to
   `search_results_per_query`, `result_type` `standard`, highlights off and
   full content off, and returns `SearchHit`s with `score` and `text` empty,
   so every page is fetched by the retrieval step. 401 and 403 raise
   `SearchAuthError`, 429 and 42901 raise `SearchTransientError` (honouring
   `Retry-After` within its timeout), and an empty result is an empty list.
   Its `contents` is the shared direct fetch (decision 2).
   An import-linter contract fences it like the Exa module.
2. **Direct fetch shared.** `_fetch_directly` moves out of the Exa adapter
   into a small module both adapters use, unchanged in behaviour.
3. **Fallback step.** The researcher holds `primary` and an optional
   `fallback` adapter. `_search` calls the primary. On `SearchError` or no
   hits, it checks the course search cap and, if a search remains, calls the
   fallback with the same query. Each call emits `search_issued` with
   `provider` and `fallback`, writes one INFO log line, `search provider call`,
   with the provider, the fallback flag and the outcome (never the query), so the path is visible
   without PostHog, and increments `usage.searches`. If both fail,
   the primary's error propagates, so the existing reformulation and timer
   retry run as before. Retrieval uses the adapter that found the hit: Exa
   hits keep Exa's contents endpoint with its direct-fetch fallback, and
   Octen hits go straight to the same direct fetch. This avoids waiting on
   Exa's contents endpoint, which is probably failing too, for every Octen
   hit, and keeps the fetch code identical.
4. **The per-topic limit is unchanged.** It still limits query wordings to
   two per topic. Provider calls count against the course cap only, so
   reformulation is never blocked by a fallback call.
5. **Banding.** `SearchHit` gains `provider`. Exa result sets are banded as
   today. An Octen result set skips banding and every hit enters at the
   escalate band, after dedup, the domain cap and retrieval, then goes to the
   model judgement. A result set never mixes providers.
6. **Judgement cap.** ADR 0006 parameter 18's escalated judgements rise from
   **10 to 30 per course**, shared by both providers. The planning ceiling of
   2 USD still bounds total spend.
7. **Verifier.** ADR 0006 parameter 48 becomes **1 search plus 1 call
   reserved for the fallback provider**, and at most 6 candidate fetches per
   verification. The reserved call can only be spent on Octen, so with no
   Octen key the verifier behaves exactly as today and cannot use it for a
   reformulation. Judgements stay at 2.
8. **Provenance.** `read_list_items` gains `provider`, not null, default
   `exa`, existing rows backfilled (migration 0006). The verifier's candidate
   payload carries the provider, and a pending request without one reads as
   `exa`.
9. **Alerts.** The researcher receives the alerter. An Exa `SearchAuthError`
   raises one deduplicated alert of a new `AlertType.SEARCH_AUTH` and still
   falls back for the call. An Octen auth or balance error raises the same
   alert type keyed to Octen and disables the fallback until restart.
10. **Optional dependency.** With no Octen key the researcher has no fallback
    and behaves as today except for the raised judgement cap (decision 6),
    which applies to Exa's middle band too. One warning at startup.

## Consequences

**Positive**

- Callers outside the researcher are unchanged. The planner and verifier
  gain the fallback through `research_topic`.
- The caps stay hard cost bounds, and every provider call is visible in
  telemetry.
- Scoreless hits are never accepted by default.

**Negative**

- The researcher, not an adapter, now knows there are two providers. This
  departs from material-researcher M1's "added implementation rather than a
  change to any caller" wording.
- The raised cap lets Exa's middle band escalate up to three times as often
  in normal operation, so normal planning cost can rise within the 2 USD
  ceiling.
- Octen hits are fetched without Exa's contents endpoint, so pages the direct
  fetch cannot read (heavy scripts, some paywalls) are rejected where Exa
  might have extracted them.

## Amendment, 2026-11-25: search-fallback S2 and C1

Built at the user's request that every Phase 5 item be implemented.

1. **Counter (S2).** Every provider call writes one `search_calls` row
   (migration 0007): provider, fallback flag, outcome, hit count and latency,
   never the query. Like the model ledger it commits in its own transaction;
   unlike it, a failed write is logged and dropped, because research must not
   fail for want of a counter. The health view and the dashboard strip show
   the last 24 hours: calls served by Exa, served by Octen (an answer, with
   hits or none), failed (an error from either), and how many were empty.
2. **Short circuit (C1).** After parameter 60's count of consecutive Exa
   errors, queries go straight to Octen for parameter 61's period. Empty
   answers never count, and any Exa answer resets the count. While Exa is
   skipped, Octen's error propagates, so the planner's and verifier's timer
   retries run as before. After the period one query tries Exa again, and a
   failure reopens the circuit at once. Without Octen, Exa is never skipped.
   The state is in memory (one process, ADR 0002); a restart tries Exa.
   `search_issued` and `search_completed` gain `short_circuit`, and opening
   emits `search_circuit_opened`. This replaces decision 3's "no sticky
   failover" for the duration of an outage.
