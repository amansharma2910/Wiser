---
type: adr
id: 0009
status: accepted
supersedes: null
related_feature: material-researcher
created: 2026-11-20
---

# 0009. Exa for research, with verification relative to the result set

## Context

PRD section 5.2 states that a link reaches the read list only after it has been fetched successfully and its content checked for relevance to the topic. The same section carries a second requirement that sets this component's real shape: quiz questions on a reading are written from the fetched content of that reading, not from the model's memory. Phase 3 cannot write a grounded quiz, and Phase 4 cannot grade a source, unless the text that justified accepting a link is still available.

Requirements discovery settled the verification policy as score-first with a model judgement only at the margin, chosen over a per-topic or per-course model budget because it is the cheap option and the score is free.

Research into the vendor then complicated that. Exa returns a normalised relevance score per result, and the rough reading is that above 0.7 is strong and below 0.5 is weak, but the distribution is query-dependent rather than absolute. A fixed global threshold therefore means something different for a narrow query than for a broad one, which is precisely the situation where a constant silently stops working.

One further tension was carried forward from the plan rather than discovered here. The Phase 1 plan lists "hosting or archiving source content (link out only)" as a non-goal, and storing an extract is not identical to that.

## Options Considered

### Where verified content is stored

**A. Postgres, alongside the read list item.** Covered by the existing daily `pg_dump` and the executed S3 restore drill at no extra cost. **B. On disk with the markdown course files.** Needs the volume and backup work that ADR 0010 settles, for content that is structured rather than narrative. **C. Not stored, refetched on demand in Phase 3.** Cheapest now, and it trades storage for the risk that the page changed between verification and use, which would silently break the guarantee that a quiz comes from the text that was checked.

### How the accept, reject and escalate bands are defined

**A. Absolute thresholds**, calibrated once against a real pass and recorded as constants. Simplest to implement and to assert in a test, and exactly what the query-dependence caveat argues against.

**B. Relative to the result set.** Accept results within a margin of the best score in that same query, reject the clear tail, escalate the middle to one model judgement. Robust to a distribution that shifts per query, harder to reason about and to assert.

**C. No score gate, judge everything** with retrievable content. Most accurate, removes the calibration problem, and makes verification cost scale with the number of candidates rather than sitting at the margin, which is the opposite of the policy discovery chose.

## Decision

**A search adapter interface with one Exa implementation, hand-rolled on `httpx`**, following the same idiom as the channel, alert and telemetry adapters: a `Protocol` beside an error taxonomy, a fake in `src/` with scripted results, and recorded fixtures replayed through `httpx.MockTransport`. Octen slots in behind the same interface in Phase 5 as an implementation rather than a change to any caller.

**Verified content is stored in Postgres** with the read list item, together with the retrieval timestamp, the decision, the reason and which judge made it. The decisive argument is that the existing backup and the executed restore drill already cover Postgres, so the content that Phase 3 and Phase 4 depend on inherits a tested recovery path rather than needing a new one. A per-item size cap keeps a course bounded.

**Bands are relative to the result set**, chosen by the user on 2026-11-20. Within one query, results close to the best score are accepted, the clear tail is rejected, and the middle escalates to exactly one model judgement through the gateway. Empty or unretrievable content is rejected outright whatever the score, because PRD section 5.2 requires retrieval and not merely a good score. A model judgement that itself fails rejects the candidate rather than accepting it.

**On failure, retry on a timer and then proceed.** A search error, a timeout or a retrieval failure schedules a bounded retry rather than failing the course. When the retries are exhausted the pass returns what it has and names the topics with no verified material, so a thin read list is never presented as a complete one. There is no second search provider until Phase 5, and a vendor outage must not block the product's first real interaction.

**The extract is internal grounding, not a copy.** The user always receives a link out and never a reproduction. The extract exists only to ground quiz generation and source grading, is capped, and is never served as a substitute for visiting the source. This is a deliberate narrowing of the Phase 1 non-goal rather than a reversal of it, and it is recorded here so the distinction is visible rather than inferred.

## Consequences

**Positive**

- Phase 3 writes quizzes from the exact text that was verified, which is what PRD section 5.2 requires and what a URL alone cannot deliver.
- Research content inherits the existing backup and the restore drill that has actually been executed, so ADR 0001's single-datastore claim survives this phase intact.
- The relative band rule degrades gracefully as query breadth varies, where a constant would quietly accept noise on a broad query or reject everything on a narrow one.

**Negative**

- Relative bands are harder to test than constants. A test has to construct a result set with a shape rather than assert against a number, and a regression in the rule is correspondingly harder to see.
- The margin and the tail boundary are still numbers chosen from reasoning rather than measurement, so the calibration problem is reduced rather than eliminated.
- Storing extracts puts third-party page text in our database. At one user and one course this is small, and it is still a category of data the system did not previously hold.
- A topic can legitimately end with no material, which means the planner, the syllabus message and Phase 3's session delivery all have to handle an empty reading rather than assume one exists.

**Obligations this creates**

- The per-item extract cap, the per-course research budget, the band margin and the retry bound are configured values in the ADR 0006 amendment.
- A test must prove that a borderline score escalates to exactly one model judgement and that a clear accept and a clear reject escalate to none, asserted by call count, because the cheapness of the policy is the reason it was chosen.
- A test must prove that an unretrievable link and a link with empty content never reach the read list, whatever their score.
- The band values are calibrated against the first real pass and recorded, rather than left at their initial guesses.
- A new import-linter contract forbids the processing core from importing the Exa implementation module, matching the existing contract for the channel vendor.
