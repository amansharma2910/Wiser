---
type: tracking_plan
feature: search-fallback
status: draft
review_due: null
linear_issue: null
created: 2026-11-25
updated: 2026-11-25
---

# Tracking Plan: Search Fallback

Every choice in this plan is a metrics-mode recommendation, accepted by the
user on 2026-11-25 under a standing delegation ("go ahead with your
recommendations"). Each is open to revision at the review checkpoint.

## 1. Objective Anchor

docs/plans/implementation_plan_search-fallback_1.md protects the product's
first real interaction, **a syllabus with a verified read list**, and the
verifier's alternatives from a single vendor outage. It serves course
completion indirectly: a course whose topics have no material is a course
the learner is less likely to finish. The material-researcher plan's
grounded-topic rate (target 90 percent) remains the measure of research in
normal operation; this plan measures only what happens when Exa fails.

Rejected as vanity: **Octen calls** and **fallback rate**, which measure
Exa's health, not ours. Both are tracked as context.

## 2. North Star

**Outage-covered topic rate:**

> topics whose Exa search failed or returned nothing, and which ended the
> pass with at least one verified item from Octen, divided by all topics
> whose Exa search failed or returned nothing

| Term | Definition |
| :---- | :---- |
| Exa failed for the topic | A `search_completed` event with `provider` = `exa` and `outcome` other than `ok`, for that topic's first query |
| Covered | A `candidate_accepted` event with `provider` = `octen` for the same topic in the same pass |

Target: **at least 70 percent**, matching SF-AC-15. Below the 90 percent
grounded-topic target on purpose, because an outage is degraded operation.

If Exa never fails before the review, the north star is recorded as not
exercised and the review leans on manual test 45; that is not a pass.

## 3. Leading Indicators

| Indicator | Traces to | Target | Why it leads |
| :---- | :---- | :---- | :---- |
| Octen acceptance rate | Coverage | At least 25% of judged Octen hits accepted | Octen hits are all judged, so a low rate burns the judgement cap before topics are covered |
| Judgement cap hits during an outage | Coverage | Zero courses | A cap reached mid-outage leaves later topics unsourced |
| Exa failure rate | Context | Tracked | Exa calls with outcome other than `ok`. Explains why the fallback ran |
| Octen latency | Coverage | p95 under 5 seconds | Above parameter 58 (15 seconds) a fallback call fails and the topic goes to the timer retry |

## 4. Guardrails

| Guardrail | Value | Source |
| :---- | :---- | :---- |
| Octen items accepted without a model judgement | **Zero** | SF-AC-8 |
| Searches per course above the cap | **Zero** | SF-AC-5 |
| Read list links failing when sent | **Zero** | PRD section 8.2 link validity |
| Normal-operation judgements per course | **Median at most 10**, the old cap, on courses where Exa never failed | ADR 0024 consequences: the cap was raised to 30 for outages, and normal operation must not quietly spend it |
| Alerts beyond one per auth failure | **Zero** | SF-AC-13 |

## 5. Event Taxonomy

One new event, a second (`search_circuit_opened`) added 2026-11-25, and new properties on four existing material-researcher
events, amended in that plan on 2026-11-25. **No property carries a query,
URL or page text.**

| Event | Properties | Fires at |
| :---- | :---- | :---- |
| `search_completed` | `course_id`, `topic_index`, `provider` (`exa` or `octen`), `fallback`, `outcome` (`ok`, `empty`, `transient`, `auth`), `hits`, `latency_ms`, `short_circuit` (since 2026-11-25) | In the researcher, immediately after each provider call returns or raises. New. The same fields, without `course_id` and `topic_index`, are written to the `search_calls` table for the health view's 24 hour counter (S2) |
| `search_issued` | gains `provider`, `fallback`, and `short_circuit` since 2026-11-25 | Existing, before each provider call |
| `search_circuit_opened` | `provider` (`exa`), `failures`, `minutes` | When repeated Exa errors open the short circuit (C1, added 2026-11-25). New |
| `candidate_accepted` | gains `provider` | Existing |
| `candidate_rejected` | gains `provider`; `reason` gains `judgement_cap` for an unjudged Octen hit | Existing |
| `judgement_escalated` | gains `provider`; `score_relative` is null for Octen hits | Existing |

## 6. Unit Economics

| Measure | Definition | Target | Ceiling |
| :---- | :---- | :---- | :---- |
| Octen search cost per outage course | Octen calls times about 0.001 USD | Under **0.02 USD** | Bounded by the 20-search course cap |
| Judgement cost per outage course | Research-slot spend when Exa failed | Under **0.75 USD**, from the researcher plan's 0.25 USD for up to 10 judgements, scaled to the cap of 30 | The 2 USD planning ceiling |
| Normal-operation research cost | Research-slot spend when Exa never failed | Unchanged from the researcher plan: under 0.25 USD | Same |
| Normal-operation Octen cost | Octen calls when Exa succeeds | **Zero** | None |

## 7. Review Checkpoint

**Shared by the three Phase 5 plans: seven days after the first approved end
date of the first course run with Phase 5, or 45 days after ship, whichever
is first.** release-mode sets `review_due` at ship time.

The review answers:

1. Did Exa fail in the field? If so, what share of affected topics did
   Octen cover?
2. Did the raised judgement cap change normal-operation spend?
3. Was any course capped mid-outage?
4. Did any guardrail fire?

## 8. Instrumentation Gate

Held at `draft` on the shared PostHog gate. `read_list_items.provider` and
`judge`, the spend ledger and the `search provider call` log line (ADR 0024
decision 3) let every number above be computed from Postgres and logs in
the meantime.
