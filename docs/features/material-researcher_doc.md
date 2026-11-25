# Feature: Material Researcher

Phase 2 of Wiser. Implemented 2026-11-20 against
docs/plans/implementation_plan_material-researcher_1.md (v1, approved), with
ADR 0009 and the Phase 2 amendment to ADR 0006.

## What It Does

Given a concept and one topic, it searches, retrieves the pages it might
accept, judges them, and returns a read list in which every item carries a
URL, a title, the retrieved text, a decision, a reason and which judge made
it. Topics where nothing passed are reported as empty rather than filled with
something unchecked.

The stored text is the part that is easy to overlook and is the reason this
feature sits in Phase 2 rather than Phase 3. PRD section 5.2 requires quiz
questions to be written from the fetched content of a reading rather than from
a model's memory, so a URL alone is not a deliverable: a URL plus the text
that justified accepting it is.

## Status Against the Plan

| Group | Count | Implemented |
| :---- | :---- | :---- |
| Must (M1 to M11) | 11 | 11 |
| Should (S1 to S4) | 4 | 4 |
| Could (C1, C2) | 2 | 0. Format diversity and within-course caching are both optimisations and neither is reachable at two items per topic |
| Acceptance criteria (MR-AC-1 to MR-AC-11) | 11 | 10 automated. MR-AC-11's live half and success criterion 9 need an Exa key, which does not exist yet |
| Automated test cases (1 to 18) | 18 | 18, realised as 86 tests across unit, integration, contract and static |

## Implementation Detail

### The gates, in cost order

1. **Deduplication and the domain cap.** Free, so first.
2. **The band rule.** Also free: the score arrived with the search result.
   An Octen result set, from the Phase 5 fallback, has no score and skips
   the bands: every hit goes to the model judgement (ADR 0024,
   docs/features/search-fallback_doc.md).
3. **Retrieval.** One round trip, and only for candidates that could still be
   accepted.
4. **The model judgement.** Paid, and only at the margin.

This ordering is the policy. ADR 0009 chose score-first with a model at the
margin because the score is free, and MR-AC-4 asserts the consequence by call
count rather than by cost, because a cost assertion would pass against a fake
that charges nothing.

### The band rule, and one reading recorded rather than left implicit

ADR 0006 parameter 19: accept at or above the best score in the same query
minus 0.10, reject below best minus 0.30 or below an absolute floor of 0.30,
escalate between. The bands are relative because Exa's score is query
dependent, so a constant means one thing for a narrow query and something
else for a broad one.

Taken literally, a set whose best score is 0.32 would accept that best item,
because 0.32 clears the floor. MR-AC-3 says the opposite: "a bad result set
yields an empty topic, not its least bad member", and explains that items
"below the 0.30 floor or within noise of it" are not accepted.
`research/bands.py` implements the acceptance criterion: **when the best score
in a set does not clear the floor by at least the accept margin, the whole set
is noise and every candidate is rejected outright, with nothing escalated to a
paid judgement.** Spending a model call to rank noise is the opposite of what
a cheap-by-design policy is for. The module docstring records this reading at
the point it is implemented.

### Retrieval is a hard gate, and so is a failed judgement

A high score with no content is a rejection, never an acceptance, because
PRD 5.2 requires retrieval and not merely a good score. Three outcomes are
kept distinct, because they say different things about why a topic is thin:
`no_content` (the page could not be fetched), `empty_content` (it was fetched
and there was nothing in it), and `judgement_failed` (a check could not be
completed). A single falsy check would blur the first two, and accepting on a
failed judgement would quietly break the guarantee the whole feature exists
to provide.

### What is stored, and where

Everything goes in Postgres, alongside the read list item: the extract, the
retrieval timestamp, the decision, the reason, which judge decided, the raw
score and the score relative to its set. ADR 0009's decisive argument is that
the existing daily backup and the executed restore drill already cover
Postgres, so the content Phase 3 depends on inherits a tested recovery path
rather than needing a new one.

Rejections are stored too, not just accepts. The `decision` column exists for
that, and the reason trail is what makes a thin read list diagnosable. The one
exception is a duplicate, which is not stored because the row already exists
under whichever topic claimed it first.

### The four budgets

They are counted separately because they fail differently: searches bound the
vendor bill, retrievals bound time, and escalated judgements bound model
spend. The per-topic search cap of two exists so the first few topics cannot
consume the course pool, and it is also what makes "exactly one reformulation"
in MR-AC-9 a structural fact rather than a counter.

Inline text costs no retrieval budget. Exa returns page text with the search
result when contents are requested, so there is usually no second round trip
to bound, and counting one would exhaust the budget for work never done.

## Key Files and Entry Points

| File | Holds |
| :---- | :---- |
| `backend/src/wiser/research/base.py` | The `SearchAdapter` protocol and the error taxonomy |
| `backend/src/wiser/research/bands.py` | The band rule, URL canonicalisation, the domain rule, the extract cap. Pure |
| `backend/src/wiser/research/service.py` | `Researcher`: the gates, the budgets, the telemetry |
| `backend/src/wiser/research/exa.py` | The only module that knows what an Exa response looks like; S1's direct-fetch fallback calls the shared `fetch.py` |
| `backend/src/wiser/research/fetch.py` | `fetch_page`, the direct fetch shared with the Octen adapter since Phase 5 |
| `backend/src/wiser/research/octen.py` | The Octen fallback adapter (Phase 5, ADR 0024) |
| `backend/src/wiser/research/fake.py` | `FakeSearchAdapter` with scripted result sets |
| `backend/src/wiser/research/schemas.py` | `RelevanceJudgement` and `ReformulatedQuery`, both deliberately tiny |

Operator entry point: `wiser research --concept X --topic T` runs one pass and
prints the read list with every decision, reason and relative score, which is
how the bands are tuned without going through Telegram.

## Interfaces and Contracts

### SearchAdapter (`research/base.py`)

```python
async def search(query, *, limit=8) -> list[SearchHit]
async def contents(urls) -> dict[str, PageContent]
async def close() -> None
```

Content retrieval is part of this interface rather than a separate port,
because S1's fallback (prefer the vendor's contents endpoint, then fetch the
page directly) is "get me the text behind this URL" from the caller's point of
view. A URL absent from the returned mapping could not be retrieved; a URL
present with empty text retrieved nothing usable. The two are different
rejections and the mapping keeps them apart.

### Researcher (`research/service.py`)

```python
async def research_topic(
    *, course_id, budget_scope, topic_index, topic_title, concept, level,
    goal, usage, seen, domain_counts, ceiling=None, deadline=None,
    run_id=None, correlation_id=None,
) -> TopicResearch
```

`usage`, `seen` and `domain_counts` are updated in place, because they are
per-course state the caller persists and carries into the next topic. A
transient search failure propagates: the planner is what schedules the retry,
on the timer schedule in ADR 0006 parameter 20.

## Traceability Matrix

| ID | Where |
| :---- | :---- |
| M1 | `research/base.py` plus the "M1: the processing core never imports the search vendor" contract |
| M2 | `build_query`, templated from concept, topic, level and goal |
| M3 | `_consider`: the band rule, the retrieval gate, the single escalation |
| M4 | `read_list_items` columns, written through `SAVE_READ_LIST_ITEM` |
| M5 | The four caps in `Settings`, counted in `ResearchUsage` |
| M6 | `canonical_url`, `domain_of`, the unique index on `(session_id, url_canonical)` |
| M7 | `SearchError` propagates to `Planner._step_failed`, which schedules the timer |
| M8 | `research/fake.py` |
| M9 | `budget_scope` passed to every gateway call the researcher makes |
| M10 | Seven events in `telemetry/base.py` |
| M11 | The extract is never sent to the user; the syllabus carries links only |
| S1 | `ExaAdapter.contents` then `_fetch_directly` |
| S2 | `published_at` and `paywalled` on `ReadListItem` and the row |
| S3 | `tests/contract/test_vendor_contract_cases.py` |
| S4 | `wiser research` |

| ID | Verified by |
| :---- | :---- |
| MR-AC-1 | Integration: a 0.95 scoring unretrievable link and an empty-content link, neither reaching the read list |
| MR-AC-2 | Unit: 0.82 accepted against a best of 0.9, 0.52 accepted against a best of 0.6, the same raw score falling both ways |
| MR-AC-3 | Unit and integration: a set whose best is 0.32 accepts nothing and escalates nothing |
| MR-AC-4 | Integration: one clear accept, one clear reject and one borderline produce exactly one judgement call |
| MR-AC-5 | Integration: a judgement that errors, and one that says no, both reject |
| MR-AC-6 | Integration: the same URL across two topics, three results from one domain, and a cap that empties a topic |
| MR-AC-7 | Integration: each of the four budgets driven to exhaustion in turn |
| MR-AC-8 | Integration here plus the planner's retry timer test |
| MR-AC-9 | Integration: exactly one reformulation, and exactly two searches |
| MR-AC-10 | Integration: content, timestamp, decision, reason and judge on every accepted row, round-tripped through Postgres |
| MR-AC-11 | The whole suite runs with no Exa key. The live half is pending |

## Deviations From the Plan

### 1. The floor is read as floor plus margin

Described above under the band rule. The plan's parameter and its acceptance
criterion disagree on a set whose best score sits just over the floor, and the
acceptance criterion was taken as the intent. This is the single most
consequential judgement call in the feature and it is recorded here, in the
module docstring and in the unit test that pins it.

### 2. Two accepted items per topic, from a constant

ADR 0006 has no parameter for how many items a topic aims for. The plan asks
for "at least one verified item per topic, under a per-course cap".
`ITEMS_PER_TOPIC = 2` in `research/service.py` is the smallest number that
gives a reader a choice. The per-course caps are what actually bound a pass,
so this is a target rather than a budget, and it is a named constant rather
than configuration because nothing yet suggests it needs tuning per run.

### 3. Canonicalisation strips tracking parameters rather than the whole query

Unit test case 3 asks for "trailing-slash and query-string variants that are
the same page" to deduplicate. Stripping every query parameter would do that
and would also collapse `?id=1` and `?id=2`, which are different pages.
Only known tracking parameters are dropped and the rest are sorted, so
parameter order cannot create a second key.

### 4. The direct-fetch fallback is crude on purpose

`fetch_page` (in `research/fetch.py` since Phase 5, called by `_fetch_directly`)
strips script and style blocks, removes tags and collapses
whitespace. A readability dependency would do better, and the extract exists
to ground a quiz rather than to be rendered. A page this cannot read usefully
ends up with empty text and is rejected by the retrieval gate, which is the
correct outcome rather than a silent degradation.

## Known Weaknesses, Recorded Rather Than Solved

- **A cookie banner or a paywall stub is non-empty**, so it passes the
  retrieval gate and only the band rule and the model judgement stand behind
  it. The QA section records this as a known weakness for this phase.
- **A subdomain counts as its own domain.** The cap is two items, and a public
  suffix list is a dependency out of proportion to that.
- **A link that resolves now and dies later** is out of scope. The stored
  extract means Phase 3 and Phase 4 still work; re-verification is Phase 4.

## Open Obligations

1. **Calibrate the four band values.** They are reasoned, not measured, and
   section 12.5 of the plan names the procedure: manual test 12 step 10
   captures the full result set with scores for three concepts, applies the
   bands by hand, and compares against human judgement. Until that has been
   done the bands are provisional and this document says so.
2. **One live pass.** Success criterion 9 needs an Exa key.
3. **Re-record the contract fixtures from a real response.** They are built
   from the documented shape, as Phase 1's were.
