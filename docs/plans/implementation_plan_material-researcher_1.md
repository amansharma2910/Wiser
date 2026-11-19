---
type: implementation_plan
feature: material-researcher
version: 1
status: approved
unplanned: false
linear_issue: null
created: 2026-11-20
updated: 2026-11-20
---

# Implementation Plan: Material Researcher

**Version 1.** Phase 2 of Wiser, per PRD section 9.3 and roadmap milestone M2.
The second of three Phase 2 plans. It covers finding and verifying reading
material. It depends on docs/plans/implementation_plan_model-gateway_1.md and
is consumed by docs/plans/implementation_plan_course-planner_1.md.

## 1. Problem Statement

A syllabus whose read list came from a model's recollection of the web is a
syllabus full of dead links, renamed pages and titles that were never
published. PRD section 5.2 states the rule plainly: a link reaches the read
list only after it has been fetched successfully and its content checked for
relevance to the topic.

There is a second, less obvious requirement in the same section, and it is the
one that sets this feature's real shape: quiz questions on a reading are
written from the fetched content of that reading, not from the model's memory.
That makes this feature responsible for more than a list of URLs. Phase 3
cannot write a grounded quiz, and Phase 4 cannot grade a source, unless the
text that was verified is still available to them. A URL alone is not a
deliverable; a URL plus the text that justified accepting it is.

This feature was considered for deferral to Phase 3 during discovery and kept
in Phase 2 for exactly that reason: deferring it does not save the work, it
only moves the work to the phase where quizzes would otherwise have to break
PRD section 5.2.

## 2. Business Objective and End Goal

**Objective:** every link in a read list has been retrieved and judged relevant
before the user ever sees it, and the text behind it is stored for the phases
that will build on it.

**End goal for this phase:** given a concept and a set of planned topics, the
researcher returns a read list where every item carries a URL, a title, the
retrieved content, the verification decision and the reason for it. Topics for
which nothing passed verification are named rather than quietly left empty.

## 3. Users and UX

One user. The researcher has no direct surface: its output appears inside the
syllabus the course planner presents. Two things are visible to the user
through that syllabus:

- Each topic's reading, as a link with a title.
- A plain statement naming any topic for which no material could be verified,
  so a thin read list is never presented as a complete one.

A third surface is operational: a CLI command that runs a research pass for a
concept and prints the resulting read list, so queries, budgets and score bands
can be tuned without going through Telegram.

## 4. Functional Requirements

### Must

| ID | Requirement |
| :---- | :---- |
| M1 | A search adapter interface with an Exa implementation. No Exa type crosses the boundary, so the Phase 5 Octen fallback is an added implementation rather than a change to any caller. This mirrors the Phase 1 channel adapter boundary and is enforced by an import-linter contract. |
| M2 | Searches are topic-scoped. A query is built from the concept, the specific topic, the learner's stated level and their goal, so a beginner's topic does not return a research paper. |
| M3 | A candidate reaches the read list only if its content was retrieved and is non-empty, and it was judged relevant. Verification policy: Exa's own relevance score decides clear accepts and clear rejects; only a borderline score escalates to one model judgement through the gateway. Empty or unretrievable content is rejected outright regardless of score. |
| M4 | The retrieved extract is persisted with the read list item, together with the retrieval timestamp, the verification decision, the reason, and which judge made it (score or model). Phase 3 writes quizzes from this stored text and Phase 4 grades the same text, so neither refetches a page that may have changed. |
| M5 | A bounded per-course budget on searches, content retrievals and escalated model judgements. Budget exhaustion ends the pass cleanly and is reported, never retried into an open-ended spend. |
| M6 | Deduplication: the same URL never appears twice in one read list, and a configurable cap limits how many items may come from one domain, so a course does not become one site's blog. |
| M7 | Transient failure (search error, timeout, retrieval failure) does not fail the course. The pass schedules a bounded retry on a timer, through the existing timer store. Only when the retries are exhausted does the pass return what it has, naming the topics with no verified material. |
| M8 | A fake search adapter implementing the same interface with scripted results, covering empty result sets, borderline scores, unretrievable links, empty content, duplicates and transient errors, so every automated test runs offline with no Exa key and no spend. |
| M9 | All model spend during research attributes to the course budget scope from the gateway's M5, so research and planning share one ceiling. |
| M10 | Telemetry for search issued, candidates returned, accepted, rejected with reason, escalated to a model judgement, budget exhausted, and topic left without material. The taxonomy itself is owned by metrics-mode. |
| M11 | Retrieved extracts are stored for internal grounding and grading only. They are never presented to the user as a copy of the source, and the user always receives a link out. See the stated deviation in section 9. |

### Should

| ID | Requirement |
| :---- | :---- |
| S1 | Content extraction prefers Exa's own contents endpoint. If it returns nothing usable, fall back to retrieving and parsing the page directly before rejecting the candidate. |
| S2 | Record publication or last-updated date and an obvious-paywall signal with each item, so the planner can prefer current, readable material and Phase 4 has something to grade against. |
| S3 | Recorded contract tests against captured real Exa responses, so a change in the provider's response shape is caught by CI without CI making a live call. |
| S4 | A CLI command that runs a research pass for a concept and prints the read list with decisions and reasons. |

### Could

| ID | Requirement |
| :---- | :---- |
| C1 | A diversity rule beyond the domain cap: prefer a mix of formats (overview, tutorial, reference) within one topic. |
| C2 | Within-course caching, so two topics that search similar terms do not pay twice. |

### Won't (this phase)

The Octen fallback (Phase 5, registered as `search-fallback`). The full
three-band verification report with core idea summary and confirmed
alternatives (Phase 4, registered as `material-verifier`, and explicitly split
from this phase by PRD decision 8). PDF and book ingestion, video, paid or
login-walled content, scheduled re-verification of links already accepted, and
any hosting or republishing of source content.

## 5. Non-Functional Requirements

- **Latency:** one research step must complete inside the planner step budget.
  A pass that covers many topics is therefore split across steps by the
  planner, not run as one long operation.
- **Cost:** bounded by the per-course ceiling in the gateway. The verification
  policy is deliberately the cheap one: the score decides most cases and the
  model is consulted only at the margin.
- **Correctness over completeness:** an unverified link must never reach the
  read list. A short read list is an acceptable outcome; a plausible but
  unchecked one is not.
- **Storage:** extracts are capped in size per item, so a course cannot grow
  without bound. The cap value is an open question below.
- **Backups:** extracts live in Postgres, which the existing S3 daily backup
  already covers. This is a deliberate reason to keep them there rather than on
  disk alongside the markdown course files.
- **Secrets:** the Exa key lives in environment configuration only, covered by
  the existing secret scan.
- **Offline test suite:** the full automated suite runs with no Exa key.

## 6. Inputs and Outputs

| Direction | Item | Source or destination |
| :---- | :---- | :---- |
| In | Concept, topic, learner level, goal | Course planner |
| In | Per-course research budget | Environment configuration |
| In | Search results and page content | Exa |
| In | Relevance judgement at the margin | Model gateway |
| Out | Verified read list items with URL, title, extract, decision and reason | Postgres, for the planner and for Phase 3 |
| Out | Topics with no verified material | Course planner, and from there the user |
| Out | Retry timer on transient failure | Timer store |
| Out | Telemetry events | PostHog, through the ADR 0004 adapter |

## 7. Success Criteria

Each item is a test that must pass before this feature is considered complete.

1. A research pass for a known concept returns a read list in which every item
   has non-empty stored content, a recorded decision and a recorded reason.
2. A scripted empty result set produces a reduced read list, names the topics
   with no material, and does not fail the course.
3. A scripted unretrievable link, and a link whose content comes back empty,
   never reach the read list, whatever their score.
4. A borderline score escalates to exactly one model judgement. A clear accept
   and a clear reject escalate to none. Verified by call count.
5. The same URL surfaced for two topics appears once, and the domain cap is
   enforced.
6. Budget exhaustion ends the pass, is visible in telemetry, and leaves the
   course in a state the planner can present.
7. A scripted transient failure schedules a retry timer, and the retried pass
   completes the read list.
8. The full automated suite passes with no network access and no Exa key.
9. One manual pass against the real Exa API produces a read list whose links
   all resolve and whose stored extracts match the pages.

## 8. Failure Handling and Fallbacks

| Failure | Handling |
| :---- | :---- |
| Exa unavailable or returning an error | Bounded retries on a timer. After exhaustion the pass returns what it has and names the topics with no material. The course is never blocked by one vendor, which matches how the calendar is treated in PRD decision 4. There is no second search provider until Phase 5. |
| Zero results for a topic | Not an error. The topic is reported as having no verified material, and the planner tells the user. One query reformulation is attempted first. |
| Page retrieval fails or returns empty content | The candidate is rejected. No link reaches the read list unverified, per PRD section 5.2. |
| Exa score is borderline | One model judgement through the gateway, counted against the course budget. A failed judgement call rejects the candidate rather than accepting it. |
| Model gateway refuses on the ceiling | Research stops, the pass returns what it has, and the planner pauses the course per the gateway's ceiling policy. |
| All candidates for every topic rejected | The syllabus is presented with no read list and says so plainly. The user can approve anyway or narrow the concept. |
| A link that resolves now but dies later | Out of scope this phase. The stored extract means Phase 3 and Phase 4 still work. Re-verification is a Phase 4 concern. |
| Duplicate or single-domain results | Deduplicated by URL, capped by domain. If the cap leaves a topic empty, it is reported as empty rather than filled with a duplicate. |

## 9. Non-Goals

Carried forward from PRD section 1 and the Phase 1 plan: multiple users, more
than one course at a time, payments, long-running subjects, a native mobile
app, and any component from TheAgentic library.

**One stated deviation, recorded rather than glossed.** The Phase 1 plan lists
"hosting or archiving source content (link out only)" as a non-goal. M4 stores
a retrieved extract of each accepted source. These are reconcilable but not
identical, so the line is drawn explicitly: the user always receives a link
out and never a copy, the extract exists only to ground quiz generation (PRD
section 5.2) and source grading (Phase 4), it is capped in size, and it is
never served as a substitute for visiting the source. If architecture-mode
disagrees, the alternative is refetching on demand in Phase 3, which trades
storage for the risk that the page changed between verification and use.

Also out of scope: search provider fallback, the full verification report,
paid content, and any form of content republishing.

## 10. Open Questions

1. **Budget allocation.** Round two of discovery settled the verification
   policy (score first, model at the margin) but not how the budget is divided.
   Recommendation: a per-topic target of at least one verified item, under a
   per-course cap, so Phase 3 can pull the right reading for the right session.
   The alternative, a flat per-course pool, is cheaper but gives no guarantee
   that every topic has material.
2. **Score band boundaries.** Where a clear accept ends and a borderline begins
   cannot be chosen honestly before seeing real Exa scores. Recommendation: fix
   the bands after the first manual pass and record them in ADR 0006 with the
   other operational thresholds.
3. **Extract size cap and retention.** How much text per item, and whether
   extracts are pruned when a course completes. Recommendation: a per-item cap
   large enough to generate quizzes from, and no pruning in version 1, since
   one user with one course at a time cannot accumulate much.
4. **Query construction.** Whether queries are templated from the topic fields
   or generated by a model call. Recommendation: templated first, because it is
   free and deterministic, with a model-generated reformulation used only on a
   zero-result retry.

## 11. Chosen Approach

Settled in architecture-mode on 2026-11-20 and recorded in ADR 0009, with the
numbers in the Phase 2 amendment to ADR 0006.

| Decision | Choice | ADR |
| :---- | :---- | :---- |
| Adapter | Hand-rolled on `httpx`, no SDK, following the same idiom as the channel, alert and telemetry adapters. Octen slots in behind the same interface in Phase 5 as an implementation, not a change to any caller. | 0009 |
| Where verified content lives | Postgres, alongside the read list item, with the retrieval timestamp, decision, reason and which judge decided. Chosen because the existing daily backup and the executed restore drill already cover Postgres, so the content Phase 3 depends on inherits a tested recovery path. | 0009 |
| Verification bands | Relative to the result set, not absolute. Accept at or above the best score in that query minus 0.10, reject below best minus 0.30 or below an absolute floor of 0.30, escalate between to exactly one model judgement. | 0009, 0006 |
| Retrieval gate | Empty or unretrievable content is rejected outright whatever the score, because PRD 5.2 requires retrieval and not merely a good score. A model judgement that itself fails rejects rather than accepts. | 0009 |
| Failure | Retry on a timer, 3 retries at 60s/300s/900s, then proceed with what exists and name the topics with no verified material. A vendor outage never blocks the product's first real interaction. | 0009, 0006 |

**Open questions, all four closed.**

1. **Budget allocation. Closed as recommended.** Per topic, 2 searches, under per-course caps of 20 searches, 40 retrievals and 10 escalated judgements. Four separate caps because they fail differently: searches bound the vendor bill, retrievals bound time, escalated judgements bound model spend. The per-topic allocation exists so the first few topics do not consume the pool.
2. **Score bands. Closed, and the question changed.** Research into the vendor established that Exa's score is query-dependent rather than absolute, so the original plan of calibrating two constants was weaker than it looked. The bands are now anchored to the best result in the same query, with an absolute floor underneath, because a query that returns nothing good still has a best result. These four numbers remain the least grounded in the system and are calibrated against the first real pass.
3. **Extract size cap and retention. Closed as recommended.** 20,000 characters per item, no pruning in version 1, since one user with one course at a time cannot accumulate much.
4. **Query construction. Closed as recommended.** Templated from the topic fields, because that is free and deterministic, with a single model-generated reformulation used only on a zero-result retry.

**One consequence worth carrying into qa-mode.** The cheapness of the verification policy is the reason it was chosen, so a test must assert by call count that a borderline score escalates to exactly one model judgement and that a clear accept and a clear reject escalate to none. Relative bands also make the test shape harder: a case has to construct a result set with a distribution rather than assert against a constant.

## 12. QA

Defined in qa-mode on 2026-11-20. Test strategy: a fake search adapter with
scripted result sets plus recorded Exa responses replayed through
`httpx.MockTransport`. Every automated test runs offline with no Exa key and
no spend.

**The hard part of testing this feature is the band rule.** ADR 0009 anchors
accept and reject to the best score in the same result set rather than to a
constant, so a test case is a distribution rather than a number. Each case
below names the shape it constructs, because a case that simply asserts
against a threshold would be testing the wrong rule.

### 12.1 Acceptance Criteria

| ID | Criterion | Pass condition |
| :---- | :---- | :---- |
| MR-AC-1 | Retrieval is a hard gate | A candidate whose content fails to retrieve, or retrieves empty, never reaches the read list, whatever its score. Asserted with a scripted high-scoring unretrievable result |
| MR-AC-2 | Bands are relative to the result set | In a set whose best score is 0.9, an item at 0.82 is accepted and an item at 0.55 is rejected. In a set whose best is 0.6, an item at 0.52 is accepted. The same raw score falls on different sides in the two sets, which is the behaviour a constant cannot produce |
| MR-AC-3 | The absolute floor holds under the relative rule | In a set whose best score is 0.32, nothing is accepted, because every item is below the 0.30 floor or within noise of it. A bad result set yields an empty topic, not its least bad member |
| MR-AC-4 | Escalation happens only at the margin | A clear accept and a clear reject produce zero model judgements. A borderline item produces exactly one. Asserted by call count on the fake gateway, because the cheapness of the policy is why it was chosen |
| MR-AC-5 | A failed judgement rejects | A model judgement that errors or times out rejects the candidate. Nothing reaches the read list because a check could not be completed |
| MR-AC-6 | Duplicates and domain concentration are controlled | The same URL surfaced for two topics appears once. At most 2 items per domain per course. If the cap empties a topic, the topic is reported empty rather than filled with a duplicate |
| MR-AC-7 | Budgets are enforced and visible | 2 searches per topic, and per course 20 searches, 40 retrievals and 10 escalated judgements. Exhaustion ends the pass, emits telemetry, and leaves the course in a state the planner can present |
| MR-AC-8 | Transient failure retries then proceeds | A scripted search failure schedules retries at 60s, 300s and 900s. A success on any retry completes the read list. After exhaustion the pass returns what it has and names the topics with no material |
| MR-AC-9 | A zero-result query reformulates exactly once | One model-generated reformulation is attempted, then the topic is reported as having no material. Not two attempts, and not zero |
| MR-AC-10 | Accepted items carry their evidence | Every read list item has non-empty stored content within the 20,000 character cap, a retrieval timestamp, a decision, a reason, and which judge decided. Phase 3 can write a quiz from the row alone |
| MR-AC-11 | The suite runs without the vendor | The full automated suite passes with no Exa key and no network access |

### 12.2 Evaluation Criteria

- **All eleven are release blocking.** None of them is conversation behaviour, so the advisory category agreed for this phase does not apply here.
- MR-AC-1 and MR-AC-5 are the two that protect PRD section 5.2. A regression in either means a link reaches the read list unverified, which silently breaks Phase 3's grounded quizzes rather than failing visibly.
- MR-AC-4 is asserted by call count rather than by cost, because a cost assertion would pass against a fake that charges nothing.
- A test that passes because the fake adapter scores differently from Exa is a failed test. The contract tests bound this, and a contract failure blocks release.
- The four band numbers are the least grounded values in the system. A test proving the rule is correct does not prove the numbers are right, and section 12.4 records what would.

### 12.3 Automated Test Cases

**Unit, fast, no I/O**

1. MR-AC-2 and MR-AC-3: the band rule over three constructed distributions, a tight high-scoring set, a spread set, and a uniformly poor set, asserting which items land in each band
2. The floor interacts correctly with the relative rule: an item that is relatively strong but absolutely weak is rejected
3. Deduplication by URL, including trailing-slash and query-string variants that are the same page
4. Domain cap arithmetic, including the case where the cap empties a topic
5. Budget arithmetic for all four caps independently, at and past each boundary

**Integration, fake adapter plus fake gateway plus Postgres**

6. MR-AC-1: a high-scoring result whose retrieval fails, and one whose content is empty, neither reaching the read list
7. MR-AC-4: a result set containing one clear accept, one clear reject and one borderline, asserting exactly one judgement call
8. MR-AC-5: a borderline item whose judgement errors, asserting rejection
9. MR-AC-6: the same URL returned for two topics, and three results from one domain
10. MR-AC-7: each of the four budgets driven to exhaustion in turn, asserting a clean end and a presentable course
11. MR-AC-8: a scripted transient failure, a retry timer scheduled, and completion on the retry. Then the same with all retries failing, asserting a reduced read list that names the empty topics
12. MR-AC-9: a zero-result query, asserting exactly one reformulation
13. MR-AC-10: a full pass, asserting every accepted row carries content, timestamp, decision, reason and judge

**Contract, recorded Exa responses**

14. A search response parses into neutral results, including the score field
15. A contents response yields usable text, and a response with empty text is distinguishable from one with no text field
16. An error envelope maps to the right error class
17. A changed or missing field fails loudly rather than defaulting

**Static**

18. The import contract: the processing core does not import the Exa implementation module

### 12.4 Edge Cases to Handle

| Edge case | Required behaviour |
| :---- | :---- |
| Every result in a set is equally scored | The relative rule degenerates to accepting all of them. The absolute floor and the per-topic budget are what bound it, and a test must prove that |
| One result, so it is also the best result | Judged against the absolute floor alone, since a relative rule over one item is meaningless |
| Content retrieves but is a cookie banner or a paywall stub | Non-empty and therefore passes the retrieval gate, so the band rule and the model judgement are the only defences. Recorded as a known weakness rather than solved this phase |
| Content longer than the cap | Truncated at the cap, with the truncation recorded, so Phase 3 knows it is working from a partial source |
| The same source is the best result for two different topics | Allowed once, attached to the topic that scored it higher, and the second topic searches again |
| Exa returns a score outside the expected range | Treated as data rather than as an error: the relative rule still works, and the floor still applies |
| A topic with no material reaches the syllabus | The planner names it. Phase 3 must handle a session whose reading is absent, and that is recorded as a Phase 3 obligation rather than solved here |

### 12.5 What Would Validate the Band Numbers

The four values in ADR 0006 parameter 19 are reasoned, not measured. The tests
above prove the rule, not the calibration. Validation is the first live run in
manual test 12: capture the full result set with scores for three different
concepts, apply the bands by hand, and compare the accept and reject sets
against human judgement. If they disagree, the numbers move and ADR 0006 is
amended. Until that has been done, treat the bands as provisional and say so
in the feature documentation.
