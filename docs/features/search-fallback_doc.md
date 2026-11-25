# Search Fallback

Plan: docs/plans/implementation_plan_search-fallback_1.md (v1, approved).
ADR 0024, ADR 0006 Part 6 (parameter 58; parameters 18 and 48 changed).
Built 2026-11-25 on `feat/surfaces`, unshipped, and not yet run against Octen.

## What It Does

When Exa errors or returns nothing for a query, the same query goes to Octen
in the same step, before any reformulation or timer retry. Octen's results go
through the same verification as Exa's, except that Octen gives no relevance
score, so every Octen hit is judged by the model. Each read list item records
which provider found it. The verifier's search for alternatives falls back
too. With no Octen key, nothing changes apart from the raised judgement cap.

## Status Against the Plan

| Group | Count | Implemented |
| :---- | :---- | :---- |
| Must (M1 to M12) | 12 | 12 |
| Should (S1, S2) | 2 | 1: `wiser octen-search` (S1). **Not built:** S2, the per-provider counter on the health view |
| Could (C1) | 1 | 0 |
| Acceptance criteria SF-AC-1 to 16 | 16 | 14 automated. SF-AC-15 (a real outage) is manual test 45; SF-AC-16 (advisory) is the command, run by hand |

## Implementation Detail

**The fallback step** (`Researcher._search` in `wiser/research/service.py`).
`_provider_call` runs Exa; if it raised a `SearchError` or returned no hits,
and a search remains under the course cap, it runs Octen with the same query.
Every provider call increments `usage.searches`, emits `search_issued` and
`search_completed` with `provider` and `fallback`, and writes one INFO log
line, `search provider call`, with provider, fallback flag, outcome, hit count
and latency, never the query. Hits are tagged with their provider. If Octen
also fails or is empty after an Exa error, Exa's error propagates, so the
planner's and verifier's existing timer retries run unchanged; if both were
merely empty, the existing reformulation runs.

**Scoring.** An Octen result set skips `band_result_set`: every hit enters at
the escalate band and, after dedup, the domain cap and retrieval, goes to the
model judgement. The shared judgement cap is 30 per course (was 10). A hit
left unjudged at the cap is rejected with `judgement_cap`.

**Retrieval** uses the adapter that found the hit. Octen hits go to
`OctenAdapter.contents`, the shared direct fetch (`wiser/research/fetch.py`,
moved unchanged from the Exa adapter), never to Exa's contents endpoint.

**Caps.** Provider calls count against the course search cap only; the
per-topic setting still limits query wordings, so a fallback never blocks
the reformulation. `ResearchUsage.fallback_reserve` holds searches back for
the fallback: ordinary searches and reformulations stop that many short of
the cap. Only the verifier sets it (`verifier_fallback_searches` = 1, when a
fallback is configured), so a verification makes one Exa search and, if
needed, one Octen search, and never reformulates with the reserved call.

**Alerts.** A `SearchAuthError` from either provider raises one deduplicated
`SEARCH_AUTH` alert per provider. An Octen 401 or 403 (no balance) also turns
the fallback off until restart.

**Provenance.** `SearchHit.provider` and `ReadListItem.provider` flow to
`read_list_items.provider` through the planner's write and the verifier's
confirmed alternatives; a pending alternative saved before Phase 5 is stored
as `exa`.

## Operator Commands

| Command | What it does |
| :---- | :---- |
| `wiser octen-search "<query>" [--ceiling 0.25]` | One query against Octen alone; each hit fetched directly and given the planning pass's relevance judgement, on a throwaway spend scope (S1, manual test 45) |

## Key Files and Entry Points

| Path | What is there |
| :---- | :---- |
| `backend/src/wiser/research/service.py` | `_search`, `_provider_call`, `_auth_failure`, the Octen banding branch, `judge_extract` |
| `backend/src/wiser/research/octen.py` | `OctenAdapter` (`POST /search`, `count` explicit, highlights and full content off) |
| `backend/src/wiser/research/fetch.py` | `fetch_page`, the shared direct fetch |
| `backend/src/wiser/verifier/service.py` | The reserve in `_offer` |
| `backend/src/wiser/factories.py` | `build_fallback_search` |

## Interfaces and Contracts

- `Researcher(adapter, *, ..., fallback=None, alerter=None)`; `has_fallback`.
- `SearchHit.provider`, `ReadListItem.provider` (default `exa`);
  `ResearchUsage.fallback_reserve`; `RejectReason.JUDGEMENT_CAP`.
- `read_list_items.provider`, `exa` or `octen`, backfilled `exa` by migration
  0006.
- Import contract "P5-AC-3: the processing core never imports the fallback
  search vendor".
- Settings: `WISER_OCTEN_API_KEY` (optional), `_BASE_URL`,
  `WISER_OCTEN_TIMEOUT_SECONDS`, `WISER_VERIFIER_FALLBACK_SEARCHES`,
  `WISER_RESEARCH_JUDGEMENTS_PER_COURSE=30`.

## Deviations From the Plan

None beyond those ADR 0024 recorded: the fallback lives in the researcher,
not a composing adapter, so the researcher changed (material-researcher M1's
"no change to any caller" wording no longer holds), and Octen hits are fetched
directly rather than through Exa's contents endpoint.

## Known Limits

- Octen's response shape is verified against its documentation and recorded
  fixtures only, until manual test 45 runs.
- The raised judgement cap lets Exa's middle band escalate more in normal
  operation; the search-fallback tracking plan guards the median.

## Pointers

Start at `Researcher._search`. Tests: `test_search_fallback_cases.py` (the
fake Exa and a fake Octen through the real planner), `test_octen_contract.py`.
