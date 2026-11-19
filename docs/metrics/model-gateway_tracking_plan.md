---
type: tracking_plan
feature: model-gateway
status: draft
review_due: null
linear_issue: null
created: 2026-11-20
updated: 2026-11-20
---

# Tracking Plan: Model Gateway

## 1. Objective Anchor

The plan's stated objective is "one adapter through which every model call passes, with the model for each task set in configuration, and with every call accounted for in Postgres."

This feature cannot move Wiser's product objectives (70% course completion, a positive quiz trend). Those need a course that runs, which is milestone M3, and they stay Not Started in the roadmap after Phase 2 ships. What this feature can be measured on is whether the accounting is complete and whether the cost of a planned course stays where it was assumed to be.

Three things were rejected as vanity. **Total model calls** measures how much planning happened, not whether it worked. **Average latency** is dominated by which model is configured and tells you nothing you can act on at one user. **Token counts in isolation** are an input to cost, and cost is the thing that matters, so tracking both invites reading the easier number.

One honest limit, stated up front: at one user planning a handful of courses, every percentage here has a denominator in the low tens. The metrics below are chosen to degrade gracefully at that volume, and anything that needed hundreds of observations was left out.

## 2. North Star

**Accounted-call rate.** The proportion of model calls whose cost is recorded, complete and attributed to a budget scope.

A call is accounted when all of the following hold:

| Condition | Source |
| :---- | :---- |
| A spend row exists for the call | `model_call_completed` count equals the spend row count for the period |
| Tokens in and out are both present | Neither is null |
| Cost is present and its source is recorded | `cost_usd` non-null, `cost_source` is `provider` or `table`, never absent |
| The call is attributed to a budget scope | `budget_scope` present and resolvable to a course or a setup session |

Target: **100%.**

This is the north star rather than cost itself because the ceiling is enforced from recorded spend. An unaccounted call is not a reporting gap, it is a hole in the control: ADR 0008 and the QA work both turn on the fact that spend committed only on a successful run would let a repeating crash spend without ever tripping the ceiling. A number below 100% names which calls escaped the ledger, which is actionable. Cost itself is a unit economic and lives in section 6.

A call that fails before dispatch is not a call and does not count against this. A call that fails after dispatch does count, because the provider charged for it.

## 3. Leading Indicators

| Indicator | Traces to | Target | Why it leads |
| :---- | :---- | :---- | :---- |
| Median cost per planned course | Unit economics, and the 2 USD ceiling | Under 1.00 USD | The ceiling is runaway protection. A median drifting toward half of it means prompts or research budgets grew, which shows up here before it shows up as a paused course |
| Retry rate | MG-AC-9, provider stability | Under 5% of calls | A rising retry rate is the first visible sign of provider trouble, and it raises cost and latency before it causes a failure |
| Schema violation rate | MG-AC-11, prompt and schema fit | Under 2% of structured calls | Each violation costs a re-ask. A rise means a prompt or a schema drifted apart from the model, which is a silent quality problem |
| Share of spend by task slot | Model selection, per-task overrides | No single slot above 70% | Shows where the money actually goes, which is what makes a per-task override decision evidence-based rather than a guess |

## 4. Guardrails

Each of these must stay at its stated value. A breach is a defect, not a trend.

| Guardrail | Value | Why it is hard |
| :---- | :---- | :---- |
| Calls dispatched past a reached ceiling | **Zero** | MG-AC-6. The ceiling refuses before dispatch. One dispatch past it means the control is advisory, not a control |
| Spend rows lost to a crashed run | **Zero** | MG-AC-5. Spend commits separately for exactly this reason |
| Daily alerts per threshold crossing | **Exactly one** | MG-AC-8. More than one is noise that trains the operator to ignore the alert |
| Prompt or completion text in any emitted property | **Zero** | MG-AC-13 and PRD 7.1. The scrub list is a backstop; this guardrail is the assertion |
| Paid calls made by CI | **Zero** | The suite runs offline. A single paid call in CI means a fake was bypassed |
| Fallback model substitutions | **Zero** | ADR 0008 chose no fallback. A substitution would mean a different model wrote the user's course without anyone deciding that |

## 5. Event Taxonomy

Five events. Properties are scalars only, and no property may carry prompt, completion, concept or syllabus text. `budget_scope` is an identifier, not content.

| Event | Properties | Fires at |
| :---- | :---- | :---- |
| `model_call_completed` | `task_slot`, `model`, `tokens_in`, `tokens_out`, `cost_usd`, `cost_source`, `latency_ms`, `attempts`, `budget_scope` | In the gateway, after the spend row commits and before the result is returned to the caller |
| `model_call_failed` | `task_slot`, `model`, `error_class`, `attempts`, `transient` | In the gateway's error path, after retries are exhausted or on a non-transient class |
| `model_schema_violation` | `task_slot`, `model`, `reasked` | In the validation path, once per violation, so a re-ask that also fails emits twice |
| `spend_ceiling_reached` | `budget_scope`, `spend_usd`, `ceiling_usd` | In the pre-dispatch ceiling check, on the refusal, before any HTTP request |
| `spend_threshold_alerted` | `day`, `spend_usd`, `threshold_usd` | In the daily alert transition, using the same once-per-condition mechanism Phase 1 uses for webhook health |

Phase 1's eighteen events are unchanged. `run_completed` already carries `model`, `tokens_in`, `tokens_out` and `cost_usd` as properties, emitted as null throughout Phase 1 by design. From this phase they carry real values, and no change to that event's shape is needed.

## 6. Unit Economics

This is the first feature in Wiser with a marginal cost, so this section is the reason the tracking plan exists rather than an appendix to it.

| Measure | Definition | Target | Ceiling |
| :---- | :---- | :---- | :---- |
| Cost per planned course | Sum of `cost_usd` across one `budget_scope`, from the first intake call to approval | Median under **1.00 USD** | **2.00 USD**, enforced, per ADR 0006 parameter 12 |
| Cost per planned course, p90 | Same, ninetieth percentile | Under **1.50 USD** | As above |
| Cost per revision | Sum of `cost_usd` between one `syllabus_presented` and the next | Tracked, no target in Phase 2 | Counts toward the course ceiling |
| Tokens per planned course | Sum of `tokens_in` plus `tokens_out` across one scope | Tracked, no target | None |
| Daily spend | Sum of `cost_usd` per day across all scopes | Tracked | **5.00 USD** alert, per ADR 0006 parameter 13 |

**The targets are assumptions, not measurements.** Nothing has been planned yet and no real syllabus has been generated. The first number that matters is step 16 of manual test 11, which records the cost of a full real session. If it lands far from these targets, the targets move and this section is updated rather than the number being explained away.

**Where this becomes a product question.** At a median of 1.00 USD per course and a two-week course, model spend is immaterial for one user and would be the dominant cost of a multi-user product. Multi-user is an explicit non-goal, so this is recorded as context for a future decision rather than as a problem to solve now.

## 7. Review Checkpoint

**The third planned course, or 30 days after ship, whichever is first.** release-mode sets `review_due` at ship time.

Three courses is the smallest number from which cost can be read as a distribution rather than as an anecdote, and the 30 day backstop means the review happens even if only one course is ever planned. The review answers three questions: is accounted-call rate at 100%, is median cost per course under 1.00 USD, and did any guardrail breach.

## 8. Instrumentation Gate

This plan stays `status: draft` until events are arriving somewhere readable, which is the same gate the Phase 1 tracking plan is held at and for the same reason. Instrumented means received, not emitted.

Three steps close it, and the first two are shared with Phase 1 rather than new:

1. A PostHog project exists in the US region.
2. One Phase 1 event has been received, which flips the event-backbone plan.
3. One `model_call_completed` with a non-null `cost_usd` has been received here.

Until step 1 happens, telemetry emission is disabled and every number above is computable from Postgres directly, which is where the `runs` cost columns and the spend rows live. That is a deliberate property rather than a workaround: Postgres stays the system of record per ADR 0001, and PostHog is a derived copy per ADR 0004.
