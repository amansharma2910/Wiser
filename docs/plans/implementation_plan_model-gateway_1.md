---
type: implementation_plan
feature: model-gateway
version: 1
status: approved
unplanned: false
linear_issue: null
created: 2026-11-20
updated: 2026-11-20
---

# Implementation Plan: Model Gateway

**Version 1.** Phase 2 of Wiser, per PRD section 9.3 and roadmap milestone M2.
This is the first of three Phase 2 plans. It covers model access and cost
control only. The planner that calls it is
docs/plans/implementation_plan_course-planner_1.md, and the researcher that
calls it is docs/plans/implementation_plan_material-researcher_1.md.

## 1. Problem Statement

Phase 1 made no model calls. Every behaviour from here on makes several: sizing
a course, drafting a syllabus, judging whether a link is relevant, classifying
a reply, and in later phases writing lessons, generating quizzes and grading
answers. Without a single point of access, the vendor leaks into every one of
those call sites and the PRD's stated ability to switch models per task by
configuration stops being true the moment the second caller appears.

The second problem is money. This is the first phase with a bill. Phase 1 left
`runs.model`, `runs.tokens_in`, `runs.tokens_out` and `runs.cost_usd` null on
purpose, in the first migration, precisely so that Phase 2 would not have to
migrate live history into permanently null rows. Those columns are now due. An
agent that retries a failing model call on a timer, unattended, is the specific
failure that turns a personal project into an unexpected invoice.

## 2. Business Objective and End Goal

**Objective:** one adapter through which every model call passes, with the
model for each task set in configuration, and with every call accounted for in
Postgres.

**End goal for this phase:** a caller asks the gateway for a structured result,
gets a validated object back, and the run record carries the model name, both
token counts and the dollar cost. Changing the model for one task is an
environment change, not a code change. A course that exceeds its configured
spend ceiling cannot make another call.

This is infrastructure with one small user-facing edge: the message a user sees
when a course hits its ceiling, and the operator email when daily spend crosses
its threshold.

## 3. Users and UX

One user, as throughout version 1. The gateway has no direct product surface.
Two indirect ones:

- A spend ceiling reached mid-course produces a plain message explaining that
  the course has reached its budget, rather than a silent stall or a truncated
  syllabus.
- The operator (the same person) receives an email alert when daily spend
  crosses its threshold, through the existing ADR 0003 alert path.

A third surface is operational: today's spend and the active ceiling appear on
the health endpoint, so cost is legible without querying the database.

## 4. Functional Requirements

### Must

| ID | Requirement |
| :---- | :---- |
| M1 | A single gateway interface for model calls, supporting a structured result validated against a schema before it is returned. Callers never receive raw provider JSON. |
| M2 | Model selection is one configured default (Claude, per PRD section 10) plus per-task overrides, keyed by a named task slot. A task with no override uses the default. Changing either is a configuration change with no code change. |
| M3 | No OpenRouter type crosses the gateway boundary. The processing core imports the interface, never the vendor implementation. Only a composition root constructs the concrete client and injects it, mirroring the M13 channel boundary from Phase 1. A new import-linter contract enforces this. |
| M4 | Every call records the model used, tokens in, tokens out, dollar cost and latency, attributed to the current run and correlation ID. The `runs` columns Phase 1 left null are populated from this phase onward. |
| M5 | Every call carries a budget scope identifier, so spend is attributable to one course (or to one pre-course setup session) rather than only to a run. |
| M6 | A configured per-course spend ceiling. A call that would take a scope past its ceiling is refused with a typed error before the request is made. The gateway never truncates, downgrades or silently substitutes a cheaper model; the caller decides what the user is told. |
| M7 | A configured daily spend threshold raises an email alert through the existing alerter. The alert fires once per day per threshold, not once per call. |
| M8 | Transient failures (HTTP 429, 5xx, connection errors, timeouts) are retried a bounded number of times with jittered backoff. Non-transient failures (401, 400, unknown model) fail immediately, are logged with their class, and raise an alert. There is no fallback model: a persistent failure of the configured model surfaces rather than silently routing elsewhere. |
| M9 | Every call has a timeout, so a hung provider cannot hold a worker run past its claim lease. The timeout is configuration, and its value is chosen against the planner step budget. |
| M10 | A fake gateway implements the same interface and returns scripted responses with scripted token counts and costs, including schema violations, transient errors, and ceiling conditions. Every automated test runs offline, with no API key and no spend. This mirrors the Phase 1 fake channel adapter, which all 25 Phase 1 test cases depended on. |
| M11 | Telemetry events for call completed, call failed, schema violation, ceiling refusal and daily threshold alert, emitted through the existing ADR 0004 adapter. The exact taxonomy additions are owned by metrics-mode, not by this plan. |
| M12 | Prompts and completions are never written to logs at info level or above, and never written to the database by the gateway itself. API keys never appear in logs, errors or the database (PRD section 7.1). Truncated bodies may appear at debug level only. |

### Should

| ID | Requirement |
| :---- | :---- |
| S1 | Today's spend, the active per-course ceiling and the daily threshold appear on the health endpoint alongside the Phase 1 fields. |
| S2 | Recorded contract tests against a captured real OpenRouter response, so a change in the provider's response shape is caught by CI without CI making a live call. This is the Phase 1 pattern. |
| S3 | A schema violation in a structured response triggers exactly one bounded re-ask with the validation error fed back, before the call is treated as failed. |
| S4 | A CLI command reporting spend by day and by course, so cost is inspectable without SQL. |

### Could

| ID | Requirement |
| :---- | :---- |
| C1 | Per-call cost estimation before dispatch, so a ceiling refusal can be exact rather than based only on spend already recorded. |

### Won't (this phase)

Fallback model chains, model A/B testing, prompt caching, cheaper-model
routing, embeddings, streaming responses, and any form of cost optimisation.
Measurement is in scope; optimisation is milestone M6 (`cost-tracking` and
`nudge-experiments`). Speech to text is a separate vendor and a separate
adapter in Phase 5, not a task slot here.

## 5. Non-Functional Requirements

- **Latency:** a single call must complete or time out well inside the planner
  step budget, which itself sits inside the Phase 1 five minute claim lease.
  The timeout value and the step budget are chosen together.
- **Cost:** the first spend in the project. Concrete values for the per-course
  ceiling, the daily alert threshold and the default model are open questions
  below, recommended for an ADR 0006 amendment, which already holds the
  operational thresholds.
- **Accounting accuracy:** a call that fails after dispatch still records
  whatever usage the provider reported. Unknown cost is recorded as unknown,
  never as zero, because zero is indistinguishable from a free call.
- **Secrets:** the OpenRouter key lives in environment configuration only, and
  is covered by the existing pre-commit and CI secret scan.
- **Offline test suite:** the full automated suite runs with no network access
  and no key, as it does today.
- **Module boundary:** the gateway is a shared layer, so it never imports the
  api, scheduler, worker or sender modules, per the existing contract.

## 6. Inputs and Outputs

| Direction | Item | Source or destination |
| :---- | :---- | :---- |
| In | Task slot, prompt, schema, budget scope | Caller (planner, researcher) |
| In | Model configuration: default and per-task overrides | Environment configuration |
| In | Ceiling and threshold values | Environment configuration |
| Out | Validated structured result | Caller |
| Out | Typed refusal when a ceiling is reached | Caller |
| Out | Model, token counts, cost, latency | `runs` table |
| Out | Spend by scope | Postgres |
| Out | Telemetry events | PostHog, through the ADR 0004 adapter |
| Out | Daily threshold alert | Email, through the ADR 0003 alerter |
| Out | Spend and ceiling | Health endpoint |

## 7. Success Criteria

Each item is a test that must pass before this feature is considered complete.

1. A call with the default model returns a result validated against its schema,
   and the run record carries a non-null model, token counts and cost.
2. Setting a per-task override in configuration changes the model used for that
   task only, verified from the recorded outbound request, with no code change.
3. An unknown or unavailable model surfaces a typed error, raises an alert, and
   does not retry beyond its bound.
4. A scripted 429 followed by success retries with jitter and succeeds. The
   attempt count is logged.
5. A scope that has reached its ceiling has its next call refused before
   dispatch. The refusal is typed, visible in telemetry, and visible on the
   health endpoint.
6. Daily spend crossing the threshold produces exactly one email alert within
   that day, regardless of how many calls follow.
7. A response that violates its schema triggers one re-ask and then fails
   cleanly, with no partial object reaching the caller.
8. The full automated suite passes with no network access and no API key.
9. One manual run against the real OpenRouter API returns a real completion
   with a non-null recorded cost.

## 8. Failure Handling and Fallbacks

| Failure | Handling |
| :---- | :---- |
| Rate limited (429) | Bounded retries with jittered backoff. Exhausted retries surface a typed error to the caller, which decides what the user is told. |
| Provider 5xx or connection error | Same bounded retry path. No fallback model, by decision: a persistent outage surfaces rather than silently changing which model wrote the user's course. |
| Timeout | Treated as transient and retried within the bound. The timeout exists to protect the claim lease, so it is always shorter than the step budget. |
| Invalid API key (401) | Immediate failure, no retry, email alert. Nothing is lost: the planner step is retried later and the course state is untouched. |
| Unknown model configured | Immediate failure with the configured value named in the log, no retry, email alert. A typo in configuration must be obvious within one run. |
| Schema violation in the response | One bounded re-ask with the validation error included. A second violation fails the call. No partially parsed object is ever returned. |
| Per-course ceiling reached | Refuse before dispatch with a typed error. The caller pauses the course and tells the user. See the open question on pause versus abort. |
| Daily threshold crossed | Alert by email once, and continue. The threshold is a warning, the ceiling is the control. |
| Provider returns no usage data | Record cost as unknown, not zero, and log it. Spend accounting that silently reads zero is worse than one that admits a gap. |

## 9. Non-Goals

Carried forward from PRD section 1 and the Phase 1 plan: multiple users, more
than one course at a time, payments, long-running subjects, a native mobile
app, and any component from TheAgentic library.

Specific to this feature: no fallback model chain, no routing by price, no
caching layer, no streaming, no fine-tuning, no local model support, and no
cost optimisation. The gateway measures and bounds spend. Reducing it is
milestone M6.

## 10. Open Questions

1. **Concrete values.** Default model identifier, per-course ceiling, daily
   alert threshold, per-call timeout and the retry schedule. Recommended as an
   amendment to ADR 0006, which already holds all seven Phase 1 operational
   thresholds and is the established home for values of this kind.
2. **Cost source of truth.** OpenRouter reports usage, and for most models a
   cost, on the response. The alternative is a local price table. Recommendation:
   trust the provider-reported cost where present, fall back to a local table,
   and record which source was used so a later discrepancy is explainable.
3. **Budget scope before a course exists.** Intake spends money before a course
   record exists. Recommendation: a setup session identifier created at the
   first intake message, promoted to the course identifier when the course is
   created, so the setup spend stays attributed to the course it produced.
4. **Ceiling behaviour mid-plan.** A ceiling reached halfway through planning
   can either abort the course or pause it pending an explicit user override.
   Recommendation: pause, tell the user the ceiling was reached, and require an
   explicit resume. An aborted half-plan wastes everything already spent, which
   is the opposite of what a cost control should do. Architecture-mode owns the
   final call.

## 11. Chosen Approach

Settled in architecture-mode on 2026-11-20 and recorded in ADR 0008, with the
numbers in the Phase 2 amendment to ADR 0006.

| Decision | Choice | ADR |
| :---- | :---- | :---- |
| Client | Hand-rolled on `httpx`, no SDK, following the existing adapter idiom exactly: a `Protocol` beside an error taxonomy, one vendor implementation, one fake in `src/`, construction confined to the composition roots, recorded JSON fixtures replayed through `httpx.MockTransport`. | 0008 |
| Model selection | One configured default plus per-task overrides. No fallback model. | 0008 |
| Structured output | Strict `json_schema` on the request, validated against a Pydantic schema before the result reaches the caller, with one bounded re-ask carrying the validation error. | 0008 |
| Cost accounting | Provider-reported `cost` is authoritative, with a local price table as fallback and the source recorded. Unknown cost is recorded as unknown, never zero. | 0008 |
| Missing credential | Fail closed in production, fake in development, keyed off the existing `environment` setting. A deliberate divergence from the other three adapters, because a fake model produces plausible content a user would act on. | 0008 |
| Spend control | 2 USD per course, 5 USD daily alert. Enforced before dispatch against a budget scope that is a setup session identifier until the course exists, then the course identifier. | 0008, 0006 |
| Ceiling behaviour | Pause the course and require an explicit resume, which raises the ceiling for that course. | 0008 |

**Open questions, all four closed.**

1. **Concrete values. Closed by the ADR 0006 amendment.** Default model is an Anthropic Claude model through OpenRouter, with the exact slug confirmed against OpenRouter's model list at implementation rather than guessed. Timeout 60s, retries 3 at 2s/8s/20s with jitter, re-ask budget 1, ceiling 2 USD, daily alert 5 USD.
2. **Cost source of truth. Closed.** OpenRouter returns a `cost` field in the usage object on every response, including structured-output responses, so the provider reports what it charged. The local table is the fallback, and which source was used is recorded.
3. **Budget scope before a course exists. Closed as recommended.** A setup session identifier, promoted to the course identifier on creation, so setup spend stays attached to the course it produced.
4. **Ceiling behaviour mid-plan. Closed by the user: pause, not abort.** An aborted half-plan wastes everything already spent, which is the opposite of what a cost control is for.

**Two consequences worth carrying into qa-mode.** The ceiling path will almost never be reached at 2 USD in normal use, so it needs a test that drives a refusal through to a paused course and a successful resume, or it rots. And the telemetry scrub list does not currently name `prompt`, `completion` or `query`; those are added with this work, so the requirement that prompts never leave the process is enforced by the backstop rather than only by discipline.

## 12. QA

Defined in qa-mode on 2026-11-20. Test strategy confirmed with the user: a
fake gateway plus recorded OpenRouter responses replayed through
`httpx.MockTransport`, which is the Phase 1 pattern of fakes plus contract
tests extended to a second vendor. Every automated test runs offline, with no
API key and no spend.

**One decision taken here that belongs in an ADR.** Spend is committed in its
own transaction as soon as a call returns, independently of whether the run
later commits. The ceiling is enforced from recorded spend, so recording it
only on a successful run would mean a repeating crash spends without ever
tripping the ceiling, which is the one scenario the ceiling exists for. This
is a deliberate exception to ADR 0007's rule that domain writes reach Postgres
through `RunOutcome` and the single run transaction. **ADR 0008 needs a short
amendment to record it**, and architecture-mode owns that write.

### 12.1 Acceptance Criteria

| ID | Criterion | Pass condition |
| :---- | :---- | :---- |
| MG-AC-1 | The configured default model is used | With no override set, the recorded outbound request names the configured default and the run row records it |
| MG-AC-2 | A per-task override takes effect without code change | Setting one task's override changes the model in that task's request only. Every other task still uses the default. Verified from recorded requests, not from configuration |
| MG-AC-3 | Every call is accounted for | After a call, `runs.model`, `runs.tokens_in`, `runs.tokens_out` and `runs.cost_usd` are non-null and match the provider's usage object. The cost source is recorded as provider or table |
| MG-AC-4 | Unknown cost is recorded as unknown | A response with no cost field produces a row marked unknown and never zero, because zero is indistinguishable from a free call |
| MG-AC-5 | Spend survives a failed run | With the mid-step crash point armed after a call returns, the spend row is present after restart and the run row is not. The ceiling sees the spend that was actually incurred |
| MG-AC-6 | The ceiling refuses before dispatch | A scope at or past 2 USD has its next call refused with a typed error and zero outbound HTTP requests. The refusal appears in telemetry and on the health endpoint |
| MG-AC-7 | A ceiling breach pauses and resumes | The course moves to paused, the user is told what was built and that the budget was reached, and an explicit resume raises the ceiling and continues from the step that was refused, not from the beginning |
| MG-AC-8 | The daily alert fires once | Crossing 5 USD raises exactly one email within that day, regardless of how many calls follow |
| MG-AC-9 | Transient failures retry within their bound | A scripted 429 followed by success retries on the 2s/8s/20s jittered schedule, succeeds within 3 attempts, and logs the attempt count |
| MG-AC-10 | Non-transient failures fail immediately | A 401, a malformed request or an unknown model fails with zero retries, logs its error class, and raises one alert. A misconfigured model identifier is obvious within one run |
| MG-AC-11 | A schema violation re-asks exactly once | One re-ask carrying the validation error, then a clean failure. No partially parsed object ever reaches the caller |
| MG-AC-12 | A missing key fails closed in production | With `environment` production and no key, the process refuses to start. With development and no key, it starts on the fake, logs a CRITICAL line, and reports it on the health endpoint |
| MG-AC-13 | Prompts and completions stay in the process | After a full planning session, a scan of logs, telemetry emissions and database rows finds no prompt or completion text. The scrub list names `prompt`, `completion` and `query` |

### 12.2 Evaluation Criteria

- **All thirteen are release blocking.** Under the rule agreed for this phase, correctness, cost and durability block and only conversation behaviour is advisory. Nothing in this feature is conversation behaviour.
- MG-AC-5, MG-AC-6 and MG-AC-7 are the cost controls and are the reason this feature exists as a gateway rather than as a client. MG-AC-7 in particular will almost never execute in production at a 2 USD ceiling, so it needs a test that drives it deliberately or it rots unnoticed.
- A test that passes because the fake gateway behaves differently from OpenRouter is a failed test. A contract test failure blocks release even when every other test passes.
- The suite making zero paid calls is itself an assertion, not a convention. A test that reaches the network in CI is a failure.

### 12.3 Automated Test Cases

**Unit, fast, no I/O**

1. Task slot resolution: default with no override, override where set, and an unknown slot failing loudly rather than silently falling back
2. Cost arithmetic: provider-reported cost preferred, table fallback used when absent, unknown recorded as unknown, and the source recorded in each case
3. Ceiling arithmetic at the boundary: a call that lands exactly on the ceiling, one cent under, and one cent over
4. Retry classification: every status code and exception type mapped to transient or non-transient, with no unclassified case reaching a default
5. The scrub list covers `prompt`, `completion` and `query`, asserted by name so a later rename does not silently remove the backstop

**Integration, fake gateway plus Postgres**

6. MG-AC-3: a call records model, both token counts and cost on the run row
7. MG-AC-5: arm the mid-step crash point after a call returns, restart, assert the spend row exists and the run row does not
8. MG-AC-6: drive a scope to the ceiling, assert the next call is refused with no outbound request
9. MG-AC-7: from a refusal, assert the course is paused, the user is told, and an explicit resume continues from the refused step
10. MG-AC-8: cross the daily threshold with several calls, assert exactly one email
11. MG-AC-9 and MG-AC-10: scripted 429 then success, and scripted 401, asserting retry counts of 3 and 0 respectively
12. MG-AC-11: a response violating its schema, asserting exactly one re-ask and then a clean failure
13. MG-AC-12: both environments with no key, asserting refusal to start and the fake plus CRITICAL line respectively

**Contract, recorded OpenRouter responses**

14. A successful chat completion parses, and its usage object yields tokens and cost
15. A strict `json_schema` response parses into the expected validated object
16. An error envelope parses into the right error class rather than being swallowed
17. A changed or missing field fails loudly rather than defaulting, matching the Phase 1 rule that a silent default is worse than a crash

**Static**

18. MG-AC-13: a scan asserting no prompt or completion text in logs or database rows after a planning session
19. The import contract: the processing core does not import the OpenRouter implementation module

### 12.4 Edge Cases to Handle

| Edge case | Required behaviour |
| :---- | :---- |
| Ceiling reached on the very first call of a course | The course pauses before anything was built. The user is told that, rather than being shown an empty syllabus |
| Provider returns a cost of zero for a genuinely free model | Recorded as zero, distinguished from unknown. The two must not share a representation |
| Two task slots configured with the same model | Legal and unremarkable. Nothing deduplicates or warns |
| Override naming a model the account cannot access | Treated as non-transient: immediate failure, one alert, no retry |
| Response arrives after the timeout fired | The result is discarded, and the spend is still recorded, because the provider charged for it |
| Clock change during a daily spend window | The window follows the configured local timezone, as quiet hours already do |
| Resume issued for a course that is not paused | Rejected with an explanation rather than silently raising a ceiling that was never reached |
