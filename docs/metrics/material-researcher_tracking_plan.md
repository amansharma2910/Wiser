---
type: tracking_plan
feature: material-researcher
status: draft
review_due: null
linear_issue: null
created: 2026-11-20
updated: 2026-11-25
---

# Tracking Plan: Material Researcher

## 1. Objective Anchor

The plan's stated objective is "every link in a read list has been retrieved and judged relevant before the user ever sees it, and the text behind it is stored for the phases that will build on it."

The second half of that sentence is what this plan mostly measures. A read list is not the deliverable; grounded material that Phase 3 can write a quiz from is. PRD section 5.2 requires quiz questions to come from the fetched content of a reading rather than from the model's memory, so a topic with no stored content is a topic Phase 3 cannot examine properly.

Three things were rejected as vanity. **Searches issued** measures effort, not outcome. **Links found** counts candidates, most of which are correctly thrown away. **Average relevance score** is not comparable across queries at all, since ADR 0009 established the score is query-dependent, so averaging it produces a number that looks meaningful and is not.

## 2. North Star

**Grounded-topic rate.** The proportion of syllabus topics that carry at least one accepted reading with non-empty stored content.

| Condition | Source |
| :---- | :---- |
| The topic has at least one accepted read list row | `candidate_accepted` by topic |
| That row's stored content is non-empty and within the cap | The read list row itself |
| The decision and its reason are recorded | The same row |

Target: **90%.**

Not 100%, and the gap is deliberate. A topic can legitimately end with nothing, because the web does not owe every subtopic a good introductory article, and ADR 0009 chose to name an empty topic rather than fill it with the least bad candidate. A target of 100% would create pressure to loosen the bands, which is exactly the failure this feature exists to prevent. A rate below 90% means either the budgets are too tight or the bands are too strict, and section 5's events say which.

Chosen over an acceptance rate because the denominator there is candidates, and most candidates should be rejected. A high acceptance rate would be a worrying signal, not a good one, which makes it the wrong shape for a north star.

## 3. Leading Indicators

| Indicator | Traces to | Target | Why it leads |
| :---- | :---- | :---- | :---- |
| Escalation rate | MR-AC-4, the cost of the verification policy | Under 25% of candidates | Score-first with a model at the margin is the cheap policy. If most candidates escalate, the bands are not separating anything and the policy has quietly become judge-everything |
| Budget exhaustion rate | MR-AC-7 | Under 20% of courses | A pass that runs out of budget stops early. Rising exhaustion predicts a falling grounded-topic rate before that rate moves |
| Reformulation rate | MR-AC-9, query quality | Under 20% of topics | A zero-result query means the templated query did not work for that topic shape. This is the signal that query construction needs a rethink |
| Retry rate against the vendor | MR-AC-8 | Under 5% of searches | Vendor instability. It raises latency and pass duration before it causes a visibly thin syllabus |

## 4. Guardrails

| Guardrail | Value | Why it is hard |
| :---- | :---- | :---- |
| Read list rows with empty or absent stored content | **Zero** | MR-AC-1 and MR-AC-10. This is the guarantee Phase 3 depends on. A single row here means a quiz can be written from nothing |
| Read list rows with no recorded decision or reason | **Zero** | PRD 7.2 requires the audit trail. An accepted link with no reason cannot be reviewed |
| Duplicate URLs within one read list | **Zero** | MR-AC-6 |
| Items from one domain above the cap | **Zero** | MR-AC-6. A breach means the cap is not being applied, not that a source was good |
| Candidates accepted after a failed judgement | **Zero** | MR-AC-5. Failing open would silently defeat the whole verification gate |
| Courses blocked by a search vendor outage | **Zero** | MR-AC-8. ADR 0009 chose proceed-with-less over block. A blocked course means the retry path failed to give up |

## 5. Event Taxonomy

Seven events. No property carries a URL, page text, a concept or a query string: `topic_index` identifies a topic positionally and `domain_hash` identifies a domain without recording which site it was.

| Event | Properties | Fires at |
| :---- | :---- | :---- |
| `search_issued` | `course_id`, `topic_index`, `attempt`, `reformulated`, `provider` (`exa` or `octen`), `fallback` (added 2026-11-25, ADR 0024) | In the researcher, immediately before each provider call |
| `search_completed` | `course_id`, `topic_index`, `provider`, `fallback`, `outcome` (`ok`, `empty`, `transient`, `auth`), `hits`, `latency_ms` | Immediately after each provider call returns or raises. Added 2026-11-25; defined in the search-fallback plan |
| `candidate_accepted` | `course_id`, `topic_index`, `judge`, `score_relative`, `domain_hash`, `provider` (added 2026-11-25) | After a candidate passes the gate and before the row is written |
| `candidate_rejected` | `course_id`, `topic_index`, `reason`, `score_relative`, `provider` (added 2026-11-25) | On every rejection. `reason` is one of `no_content`, `empty_content`, `below_floor`, `below_band`, `duplicate`, `domain_cap`, `judgement_failed`, `judgement_rejected`, and from 2026-11-25 `judgement_cap` (an unjudged Octen hit) |
| `judgement_escalated` | `course_id`, `topic_index`, `score_relative` (null for Octen hits), `provider` (added 2026-11-25) | When a borderline score triggers the single model judgement, before the gateway call |
| `research_budget_exhausted` | `course_id`, `budget_kind` | When any of the four budgets is reached. `budget_kind` is `searches_topic`, `searches_course`, `retrievals` or `judgements` |
| `topic_left_unsourced` | `course_id`, `topic_index`, `reason` | When a pass finishes a topic with nothing accepted. `reason` distinguishes `no_results`, `all_rejected` and `budget_exhausted`, which is what makes the north star diagnosable |
| `research_retry_scheduled` | `course_id`, `attempt`, `delay_s`, `error_class` | When a transient failure schedules its retry timer |

`score_relative` is the candidate's score expressed against the best score in its own result set, not the raw value. Recording the raw score would invite exactly the cross-query averaging that section 1 rejects.

## 6. Unit Economics

| Measure | Definition | Target | Ceiling |
| :---- | :---- | :---- | :---- |
| Searches per course | Count of `search_issued` per course | Tracked | **20**, per ADR 0006 parameter 18 |
| Retrievals per course | Content retrievals per course | Tracked | **40** |
| Escalated judgements per course | Count of `judgement_escalated` | Under 10 when Exa never failed | **30**, raised from 10 on 2026-11-25 (ADR 0024, ADR 0006 parameter 18) so Octen hits can be judged during an outage. The search-fallback plan guards the normal-operation median at 10 |
| Model cost attributable to research | Sum of `cost_usd` for the research task slot, per course | Under **0.25 USD** | Shares the 2 USD course ceiling |
| Stored content per course | Sum of stored extract sizes | Tracked | 20,000 characters per item |

Search and retrieval costs are vendor-side and small. The number worth watching is the escalated judgement count, because it is the only part of research that spends model money, and the whole point of the score-first policy was to keep it at the margin. If escalations approach their cap routinely, the policy has not delivered what it was chosen for.

## 7. Review Checkpoint

**The third planned course, or 30 days after ship, whichever is first.** release-mode sets `review_due` at ship time.

This review has one obligation the other two Phase 2 reviews do not. ADR 0006 parameter 19's four band values are the least grounded numbers in the system, and section 12.5 of the implementation plan makes calibrating them a release obligation via manual test 12. The review checks whether that calibration happened, whether the bands moved, and whether the escalation rate landed inside its target. If calibration was skipped, that is the finding.

## 8. Instrumentation Gate

Held at `draft` on the same gate as the other two Phase 2 plans: a PostHog project in the US region must exist and one event must have been received. Until then every number above is computable from Postgres, since read list rows carry the decision, the reason and the judge directly.
