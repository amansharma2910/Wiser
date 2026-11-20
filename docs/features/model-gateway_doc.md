# Feature: Model Gateway

Phase 2 of Wiser. Implemented 2026-11-20 against
docs/plans/implementation_plan_model-gateway_1.md (v1, approved), with
ADR 0008 and the Phase 2 amendment to ADR 0006.

## What It Does

Every model call in the system passes through one adapter. A caller names a
task slot, hands over a prompt and a Pydantic schema, and gets a validated
object back or a typed error. In between, the gateway picks the model from
configuration, refuses the call if the course has reached its spend ceiling,
retries transient failures on a bounded schedule, re-asks exactly once when a
response violates its schema, and writes a ledger row for every call the
provider answered.

This is the first phase with a bill. The `runs.model`, `runs.tokens_in`,
`runs.tokens_out` and `runs.cost_usd` columns that the first migration created
and left null on purpose now carry real numbers.

## Status Against the Plan

| Group | Count | Implemented |
| :---- | :---- | :---- |
| Must (M1 to M12) | 12 | 12 |
| Should (S1 to S4) | 4 | 4 |
| Could (C1) | 1 | 0. Pre-dispatch cost estimation was not built. The ceiling refuses on recorded spend, which is accurate to the last committed call |
| Acceptance criteria (MG-AC-1 to MG-AC-13) | 13 | 12 automated. MG-AC-1's live half and success criterion 9 need an OpenRouter key, which does not exist yet |
| Automated test cases (1 to 19) | 19 | 19, realised as 108 tests across unit, integration, contract and static |

## Implementation Detail

### The shape, and why it is two layers rather than one

`gateway/openrouter.py` does one HTTP round trip and maps status codes to a
small error taxonomy. `gateway/service.py` owns everything that is policy:
model selection, the ceiling, retries, the re-ask, the ledger and the
telemetry. The split matters because retrying inside the adapter would hide
the attempt count from the thing that has to bound it, and because the fake
client then has only one job to do honestly.

This is the Phase 1 idiom applied to a fourth vendor: a `Protocol` beside an
error taxonomy, one vendor implementation, one fake in `src/`, construction
confined to the composition roots, and recorded fixtures replayed through
`httpx.MockTransport`.

### Spend commits in its own transaction

ADR 0007 decision 5 routes every domain write through `RunOutcome` so a run
commits whole or not at all. The ledger is the one deliberate exception, and
ADR 0008's amendment records why: the ceiling is enforced from recorded
spend, so recording spend only when a run succeeds would mean a repeating
crash spends on every attempt and trips nothing. That is the exact scenario
the ceiling exists for.

The scope of the exception is as narrow as it can be. `model_calls` is append
only, is never read back as domain state, and holds accounting rather than
content. MG-AC-5 asserts the consequence directly: with `crash_mid_step`
armed, the spend row is present after the restart and the run row is not.

### Exactly one ledger row per answered call

Written by `_settle`, after the caller knows whether the response satisfied
its schema. A response that violated its schema was still paid for, so it
gets a row with `outcome = 'schema_violation'`; a re-ask is a second call and
a second row. Double counting would make the ceiling fire early and skipping
the violation row would make it fire late, and both were live possibilities
in an earlier draft where the row was written inside the dispatch loop.

### Cost has three states, not two

| `cost_source` | `cost_usd` | Means |
| :---- | :---- | :---- |
| `provider` | a number | OpenRouter reported what it charged. Authoritative |
| `table` | a number | The provider reported nothing and `gateway/pricing.py` priced it |
| `unknown` | null | Neither could price it |

Null is not zero. A genuinely free model reports zero and stays
distinguishable, which MG-AC-4 asserts. `scope_spend` sums the nulls to
nothing, so an unpriced call understates spend rather than inventing a figure,
and the `wiser spend` command prints an `unpriced_calls` count beside every
total so the gap is visible rather than assumed away.

### The retry that is not started

ADR 0006 parameters 8 and 9 leave the arithmetic uncomfortably close: a 60
second timeout twice over, plus the waits between, exceeds the 120 second step
budget. Rather than breach it quietly, `_can_retry` compares the remaining
step deadline against the next delay plus the timeout and declines to start a
retry that cannot fit. The transient failure then surfaces to the planner,
whose own retry schedule picks it up on a timer. This is what makes CP-AC-8
true by construction rather than by luck.

### Failing closed, in one environment only

ADR 0008 option D. In production a missing `WISER_OPENROUTER_API_KEY` refuses
to start; in development it logs a CRITICAL line and uses the fake. This is a
deliberate divergence from the three Phase 1 adapters, all of which degrade
quietly, and the reason is that the others degrade to something honest: a fake
channel sends nothing and a null telemetry sink records nothing, whereas a
fake model produces plausible content a user would act on.

## Key Files and Entry Points

| File | Holds |
| :---- | :---- |
| `backend/src/wiser/gateway/base.py` | The `ModelClient` protocol, the error taxonomy, `strict_schema` |
| `backend/src/wiser/gateway/service.py` | `ModelGateway`: selection, ceiling, retries, re-ask, ledger, telemetry |
| `backend/src/wiser/gateway/openrouter.py` | The only module that knows what an OpenRouter response looks like |
| `backend/src/wiser/gateway/fake.py` | `FakeModelClient` and `synthesise`, used by every test and by development |
| `backend/src/wiser/gateway/pricing.py` | The fallback price table, read from the live model list on 2026-11-20 |
| `backend/src/wiser/repository.py` | `insert_model_call`, `scope_spend`, `spend_between`, `run_spend`, `spend_by_day`, `spend_by_scope` |
| `backend/migrations/versions/0002_planned_course.py` | The `model_calls` table |

Operator entry point: `wiser spend --days 30` prints spend by day and by
course without SQL.

## Interfaces and Contracts

### ModelClient (`gateway/base.py`)

```python
async def complete(
    *, model, messages, schema=None, schema_name="result",
    timeout=60.0, max_output_tokens=4000,
) -> ModelResponse
async def close() -> None
```

One completion, one round trip, no policy. Raises `ModelTransientError`,
`ModelAuthError`, `ModelConfigError` or `ModelError`.

### ModelGateway (`gateway/service.py`)

```python
async def structured(slot, *, schema, prompt, budget_scope, system=None,
                     ceiling=None, run_id=None, correlation_id=None,
                     deadline=None) -> schema
async def check_ceiling(budget_scope, *, ceiling=None) -> None
async def spend(budget_scope) -> Decimal
async def spend_today(now=None) -> Decimal
```

`SpendCeilingError` carries the scope, the spend and the ceiling, because the
caller has to tell the user what was reached.

### Configuration

Model selection is `WISER_MODEL_DEFAULT` plus `WISER_MODEL_OVERRIDES`, written
as `slot=model` pairs. An unknown slot name is rejected at startup rather than
ignored, because a typo that silently falls back to the default is invisible
until the bill arrives.

The shipped override is `reply_classification=anthropic/claude-haiku-5.5`
against a default of `anthropic/claude-sonnet-5.5`. ADR 0008's amendment gives
two reasons: classification is the most frequent call in a conversation and
the cheapest to move, and an override that ships unused is an untested code
path.

## Traceability Matrix

### Requirements

| ID | Where |
| :---- | :---- |
| M1 | `ModelGateway.structured`, validated before return |
| M2 | `Settings.model_for`, `_parse_overrides` |
| M3 | Import contract "M3: the processing core never imports the model vendor" |
| M4 | `insert_model_call`, `Worker._run_spend`, `finish_run` |
| M5 | `budget_scope` on every call and on `model_calls` |
| M6 | `check_ceiling`, called before the request is built |
| M7 | `_check_daily_threshold`, keyed by local day in `system_state` |
| M8 | `_dispatch`, transient classes only, `backoff_delay` |
| M9 | `model_timeout_seconds` passed to every call |
| M10 | `gateway/fake.py` |
| M11 | Five events in `telemetry/base.py` |
| M12 | Prompts never logged or emitted; static test asserts the call sites |
| S1 | `/health` `model` block |
| S2 | `tests/contract/test_vendor_contract_cases.py` |
| S3 | `model_schema_reask_budget`, one re-ask |
| S4 | `wiser spend` |

### Acceptance criteria

| ID | Verified by |
| :---- | :---- |
| MG-AC-1 | Integration: the recorded outbound request names the configured default. Live half pending a key |
| MG-AC-2 | Unit and integration: an override changes one slot only |
| MG-AC-3 | Integration: `model_calls` and `runs` both carry model, tokens and cost |
| MG-AC-4 | Unit and integration: unknown is null with `cost_source = 'unknown'`, never zero |
| MG-AC-5 | Integration with `crash_mid_step` armed: the spend row survives, the run row does not |
| MG-AC-6 | Integration: a scope at its ceiling makes zero outbound calls |
| MG-AC-7 | Integration: pause, message, explicit resume, continue from the refused step |
| MG-AC-8 | Integration: one alert per local day, and a new day can alert again |
| MG-AC-9 | Integration: a scripted 429 then success, attempts recorded as 2 |
| MG-AC-10 | Integration: a 401 fails with zero retries and one alert |
| MG-AC-11 | Integration: exactly two calls, two violation events, then `ModelSchemaError` |
| MG-AC-12 | Integration: production refuses to start, development returns the fake and logs CRITICAL |
| MG-AC-13 | Unit, integration and static: the scrub list, the database rows, and the log call sites |

## Deviations From the Plan

### 1. C1 was not built

Per-call cost estimation before dispatch is a Could, and the ceiling works
without it. The refusal is exact against recorded spend rather than predicted
spend, so the only case it misses is a single call that takes a scope from
under the ceiling to well over it. At a 2 USD ceiling and sub-cent calls that
is not reachable.

### 2. Two task slots named in the plan were never created

An earlier draft of `TaskSlot` carried `concept_narrow` and `concept_split`
for the two escape routes the three-week warning offers. They were folded into
`CourseEstimate` instead, which returns `narrower_concept` and
`split_sequence` on every estimate. One call is cheaper than three, and M5
requires narrowing to produce a concrete proposal rather than an invitation to
try again.

Three slots were added that the plan did not name: `setup_classification`,
which open question 4 of the course planner plan requires; `intake_extraction`,
for reading concept, level and goal out of a long reply; and `intake_minutes`
(2026-11-21, docs/fixes/fix_plan_minutes-natural-language.md), which reads
every answer to the minutes question.

### 3. Pre-session spend has a scope of its own

ADR 0008 attributes setup spend to a session identifier promoted to the course.
Classifying whether a stray message means "start a course" happens before any
session exists, so it is attributed to `unattributed-YYYY-MM-DD`. A fixed
scope would eventually reach its ceiling and refuse every classification
forever; a per-day scope still bounds a loop of stray messages, which is what
the ceiling is for.

### 4. The scope identifier is joined rather than rewritten

ADR 0008 says the setup session identifier is "promoted to the course
identifier when the course is created". The identifier is instead kept stable
and recorded on `courses.budget_scope`, so setup spend and course spend share
one scope and a join reads them together. Rewriting ledger rows to
re-attribute them is the one thing an append-only ledger must not do.

## Pointers for Developers

- **Never construct `OpenRouterClient` outside `wiser.factories`.** Two
  import contracts and a static test enforce it, and the reason is the
  Phase 5 model switch: a second implementation should be an added file, not
  a change to any caller.
- **A new task is a new `TaskSlot` member plus an optional environment
  variable.** Nothing else. If you find yourself passing a model name at a
  call site, the configuration path has been bypassed.
- **Prompts never leave the process.** They are not logged, not emitted as
  telemetry and not written to the database. The scrub list names `prompt`,
  `completion`, `query`, `syllabus` and `extract` as a backstop, and a static
  test asserts no log call site passes one.
- **The fake synthesises from the schema when nothing is scripted**, which is
  what lets a planner test exercise most of the flow in one line. The
  exception is intake: a synthesised boolean is `false`, so an unscripted
  `intake_minutes` reading is not understood and intake never completes.
  Script it with `script_minutes` in `tests/support/planning.py`. When a test
  cares what the model said, script it: a synthesised syllabus is full of
  placeholder strings and asserting against them proves nothing.

## Open Obligations

1. **One live call.** Success criterion 9 and the live half of MG-AC-1 need an
   OpenRouter key. Manual test 11 step 14 is the procedure.
2. **Re-record the contract fixtures from a real response.** They are built
   from the documented shape, which is the same basis Phase 1 used, and the
   contract test says so in its docstring.
3. **The 1.00 USD median cost target in the tracking plan is an assumption.**
   Manual test 11 step 16 produces the first real number.
