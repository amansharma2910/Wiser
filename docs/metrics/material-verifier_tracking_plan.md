---
type: tracking_plan
feature: material-verifier
status: draft
review_due: null
linear_issue: null
created: 2026-11-24
updated: 2026-11-24
---

# Tracking Plan: Material Verifier

## 1. Objective Anchor

docs/plans/implementation_plan_material-verifier_1.md protects the **quiz
score trend** by keeping weak material out of lessons and questions, and
keeps **daily effort small** by telling the learner what to skip. Grading
accuracy is a release gate (MV-AC-13, 8 of 10 against a person's labels);
this plan measures what happens after a verdict, in use.

Rejected as vanity: **verifications per course**, which measures curiosity,
not value; **skip rate** as a north star, because a grader that skips more
is not a better grader. It is kept as a leading indicator.

## 2. North Star

**Skip resolution rate**, decided by the user on 2026-11-24:

> skip verdicts that end with at least one confirmed alternative, divided by
> all skip verdicts

| Term | Definition |
| :---- | :---- |
| Skip verdict | A `source_verified` event with verdict `skip`, counted once per item (a regrade is not a second skip) |
| Resolved | An `alternatives_resolved` event for the same item with at least one alternative picked |
| Unresolved | No alternative offered, "none" picked, or the pick lapsed or was replaced |

Target: **at least 50 percent**, provisional. A skip with no alternative
offered counts as unresolved on purpose: it shows when the search path
fails, which is the part of the feature the learner cannot work around.

Reported alongside: the split of unresolved skips into no alternative
offered, "none" picked, and lapsed.

## 3. Leading Indicators

| Indicator | Traces to | Target | Why it leads |
| :---- | :---- | :---- | :---- |
| Alternatives offered per skip | Resolution | At least one in 80% of skips | Resolution cannot happen without an offer |
| Verdict distribution | Grader calibration | Tracked; investigate if skip is 0% or above 50% of verdicts | A grader that never skips, or skips most of a list the ingest check already accepted, is miscalibrated |
| Unreadable rate | Quiz trend | Under 10% of requests | An unreadable source gets no verdict, so the learner is left with the question unanswered |
| Plain-language confirmation rate | Effort | Tracked | The share of plain-language confirmations answered "yes". A low rate means the intent classifier fires on messages that were not requests |

## 4. Guardrails

| Guardrail | Value | Source |
| :---- | :---- | :---- |
| Lessons, questions or reviews written from a not-recommended item after its skip | **Zero**, checked in Postgres from question source ids and verdict times | MV-AC-6 |
| Alternatives offered that fail the link check when sent | **Zero** | MV-AC-7, PRD section 8.2 link validity |
| Verdicts given without fetched content | **Zero** | MV-AC-4, PRD section 5.2 |
| Plain-language requests classified while a quiz question is open | **Zero** | MV-AC-2 |
| Courses paused for spend by the verifier | **Zero** | MV-AC-11, P4-AC-4 |

## 5. Event Taxonomy

Six events. **No property carries a URL, source text, a core idea, a
justification or a message.** Items are referred to by `item_index` (their
number in the `/verify` list) and topics by `topic_position`.

| Event | Properties | Fires at |
| :---- | :---- | :---- |
| `verify_requested` | `course_id`, `item_index`, `via` (`command` or `plain_language`), `stored` (a stored report was returned) | When a request is accepted: on `/verify <n>`, or on "yes" to a plain-language confirmation |
| `verify_confirmation_offered` | `course_id`, `outcome` (`confirmed`, `declined`, `lapsed`, `replaced`) | When a plain-language confirmation stops being pending |
| `source_verified` | `course_id`, `item_index`, `topic_position`, `verdict` (`worth_reading`, `mixed`, `skip`), `extract_truncated`, `fetched`, `regrade` | In the commit that stores the verdict |
| `source_unreadable` | `course_id`, `item_index` | When the extract is unusable and the fetch fails |
| `alternatives_offered` | `course_id`, `item_index`, `topic_position`, `offered` (0 to 2), `searches`, `fetches` | When the offer is queued, or when none passed the checks |
| `alternatives_resolved` | `course_id`, `item_index`, `topic_position`, `picked` (0 to 2), `outcome` (`picked`, `none`, `lapsed`, `replaced`) | When the alternatives-pick request stops being pending. The north star is computed from this event |

The intent classifier's calls are counted from `model_call_completed` on the
`verify_intent` slot. Search and fetch calls are counted by the material
researcher plan's `search_issued` and related events, which carry the
course id.

## 6. Unit Economics

| Measure | Definition | Target | Ceiling |
| :---- | :---- | :---- | :---- |
| Cost per verification | Run-scope spend on `verify_grade` per graded request | About **0.015 USD** (about 5,000 tokens in, 400 out, at the ADR 0012 prices) | None per call. Counts toward the 3 USD run ceiling |
| Research per skip | Searches and fetches per skip verdict | At most 1 search and 6 fetches | Parameter 48, enforced |
| Cost per classified message | Spend on `verify_intent` per call | Under **0.001 USD** | Same |
| Repeat verification cost | Spend on a stored report | **Zero** | MV-AC-5 |

## 7. Review Checkpoint

**Shared by the three Phase 4 plans: seven days after the first approved end
date of the first course run with Phase 4, or 45 days after ship, whichever
is first.** release-mode sets `review_due` at ship time.

The review answers:

1. How many skip verdicts were there, and how many were resolved? Why were
   the rest not?
2. Did the verdict distribution look calibrated, and did the learner agree
   with the skips? Add any field disagreements to `source_set.json`.
3. Is the 8 of 10 gate still right, or should it move to the PRD's 85
   percent now that more labelled sources exist?
4. Did any guardrail fire?

## 8. Instrumentation Gate

Held at `draft` on the shared PostHog gate. Verdict columns on
`read_list_items`, the pending request history and the spend ledger let
every number above be computed from Postgres in the meantime.
