---
type: tracking_plan
feature: weekly-replan
status: draft
review_due: null
linear_issue: null
created: 2026-11-24
updated: 2026-11-24
---

# Tracking Plan: Weekly Re-plan and Summary

## 1. Objective Anchor

docs/plans/implementation_plan_weekly-replan_2.md protects both business
metrics: **course completion**, by re-pacing the remaining course, and the
**quiz score trend** (owned by docs/metrics/quiz-engine_tracking_plan.md), by
bringing weak topics back into review. Completion is now measured against
the latest approved re-plan (ADR 0019), so this plan also watches how far
re-plans move that target.

Rejected as vanity: **summaries sent**, which counts output; **re-plan
approval rate** as a north star, because it measures whether the learner
accepted a proposal, not whether the proposal helped. It is kept as a
leading indicator.

## 2. North Star

**Reinforced-topic recovery**, decided by the user on 2026-11-24:

> weak topics reinforced by an approved re-plan whose next two graded
> reviews are both correct or partial, divided by weak topics reinforced
> that received two graded reviews

| Term | Definition |
| :---- | :---- |
| Reinforced topic | A topic named weak in an approved proposal and returned to box 1 when it was applied (plan M10) |
| Next two reviews | The first two `answer_graded` events with `is_review` true for that topic after the apply commit |
| Recovered | Both bands are correct or partial |
| Excluded | Reinforced topics with fewer than two graded reviews by the course's end. Reported as a count |

Target: **at least 60 percent**, provisional until a course has run.

Reported alongside, never instead: **completion against the first
approval**, from the session-engine tracking plan. The gap between it and
completion against the latest plan is how much re-plans moved the target,
which the 3-day cap bounds.

## 3. Leading Indicators

| Indicator | Traces to | Target | Why it leads |
| :---- | :---- | :---- | :---- |
| Proposal approval rate | Both objectives | Tracked; read with the share approved by `/approve` against the classifier | A re-plan that is never approved changes nothing. A very high rate with weak recovery means approval is a rubber stamp |
| Hours to approval | Completion | Median under 24 hours | A proposal approved late re-paces less of the course |
| Cumulative end-date shift | Completion | Median at most 2 days at course end | A course that uses the full 3 days every time is slipping, and the re-plan is absorbing it |
| Discard rate | Proposal quality | Under 10% of generated proposals | Proposals that fail validation mean the prompt or the schema is wrong, and the learner gets summaries without re-plans |

## 4. Guardrails

| Guardrail | Value | Source |
| :---- | :---- | :---- |
| Re-plans applied without approval | **Zero** | Plan M8, WR-AC-8, WR-AC-9 |
| Replies classified approve that the learner did not mean as approval | **Zero** in the labelled set; every disputed apply in the field read at review | WR-AC-10, ADR 0017 decision 5 |
| End date more than 3 days past the first approval | **Zero** | WR-AC-5 |
| Out-of-bounds proposals shown to the learner | **Zero** | WR-AC-4 |
| Duplicate summaries or applies after a crash | **Zero** | WR-AC-15 |
| Courses paused for spend by the re-plan | **Zero** | WR-AC-17, P4-AC-4 |

## 5. Event Taxonomy

Seven events. **No property carries a topic name, a summary or a
proposal.** Topics are referred to by `topic_position`, as in the quiz
engine's events.

| Event | Properties | Fires at |
| :---- | :---- | :---- |
| `weekly_summary_sent` | `course_id`, `week_index`, `proposal_included`, `no_proposal_reason` (`runway`, `merge`, `spend`, `validation`, `model_error` or none), `weak_topic_count`, `completed_this_week`, `planned_this_week` | In the re-plan owner, when the weekly message is queued |
| `replan_proposed` | `course_id`, `proposal_id`, `trigger` (`weekly` or `resume`), `weak_topic_count`, `shift_days`, `cumulative_shift_days` | When a validated proposal is stored as pending |
| `replan_discarded` | `course_id`, `trigger`, `rule` (the validation rule that failed) | When a generated proposal fails validation |
| `replan_reminded` | `course_id`, `proposal_id` | When the one reminder is queued |
| `replan_approved` | `course_id`, `proposal_id`, `via` (`command` or `classifier`), `hours_to_approval`, `cumulative_shift_days`, `reinforced_count` | In the apply commit |
| `replan_lapsed` | `course_id`, `proposal_id`, `reason` (`declined`, `replaced`, `paused`, `completed`, `abandoned`) | When a pending proposal stops being pending without approval |
| `topic_reinforced` | `course_id`, `proposal_id`, `topic_position`, `box_before` | In the apply commit, once per weak topic. The north star joins it to later `answer_graded` events by `course_id` and `topic_position` |

The approval classifier's calls are counted from the model-gateway plan's
`model_call_completed` on the `approval_intent` slot, so no event is added
for them.

## 6. Unit Economics

| Measure | Definition | Target | Ceiling |
| :---- | :---- | :---- | :---- |
| Cost per proposal | Run-scope spend on the `replan` slot per proposal | About **0.015 USD** (about 3,000 tokens in, 800 out, at the ADR 0012 prices) | None per call. Counts toward the 3 USD run ceiling |
| Cost per classified reply | Spend on the `approval_intent` slot per call | Under **0.001 USD** | Same |
| Re-plan cost per course | Total spend on both slots | Under **0.05 USD** for a two-week course | Same |

## 7. Review Checkpoint

**Shared by the three Phase 4 plans: seven days after the first approved end
date of the first course run with Phase 4, or 45 days after ship, whichever
is first.** release-mode sets `review_due` at ship time.

The review answers:

1. Was any re-plan applied, and did its reinforced topics recover? If the
   course had none, say so; a two-week course has one weekly re-plan, so the
   sample may be zero.
2. How was each proposal approved, by `/approve` or the classifier, and did
   any classifier approval surprise the learner?
3. How far did re-plans move the end date, and how far apart were
   completion against the latest plan and against the first approval?
4. Did any guardrail fire?

## 8. Instrumentation Gate

Held at `draft` on the shared PostHog gate. `replan_proposals`, the course's
first and latest plan values, and the quiz engine's answer rows let every
number above be computed from Postgres in the meantime.
