---
type: adr
id: 0008
status: accepted
supersedes: null
related_feature: model-gateway
created: 2026-11-20
---

# 0008. OpenRouter gateway, and spend control as a hard ceiling

## Context

Phase 2 is the first phase with a bill. PRD section 10 fixes OpenRouter as the gateway with Claude as the default and the model for each task switchable by configuration. Phase 1 created `runs.model`, `runs.tokens_in`, `runs.tokens_out` and `runs.cost_usd` in the first migration and left them null on purpose, so that this phase would not have to migrate live history into permanently null rows. `finish_run` has no parameters for them yet, and a Phase 1 test asserts they stay null.

Three facts about the existing codebase shape the decision.

**There is no SDK anywhere.** All three existing vendor integrations, Telegram, PostHog and Resend, are hand-rolled on `httpx` with an injectable client and an `_owns_client` flag, a private `_call` helper that maps status codes to a small error taxonomy once, and a `Protocol` interface expressed only in neutral dataclasses. Offline testing is `httpx.MockTransport` replaying recorded JSON fixtures. There is no `respx`, no `vcrpy` and no SDK precedent to follow.

**Every factory degrades silently when a credential is missing.** `build_channel` returns the fake adapter on a warning, `build_telemetry` returns a null implementation, `build_alert_sender` likewise. For a channel or a telemetry sink that is a reasonable default. For a metered vendor it means a production process could quietly plan a course with a fake model and present the result to the user as real.

**Two external facts were established before deciding.** OpenRouter returns a `cost` field in the usage object on every response, including structured-output responses, so the provider reports what it actually charged. And OpenRouter supports strict `json_schema` structured outputs, so schema conformance can be requested rather than parsed hopefully.

## Options Considered

The interface, the client and the fake follow the existing adapter idiom, so there is no real option to weigh there: deviating would be the choice requiring justification. Three questions did have genuine alternatives.

### Cost source of truth

A local price table keyed by model, or the provider-reported `cost` field. A table is independent of the vendor and survives an API that stops reporting cost, at the price of going stale every time pricing changes and of disagreeing with the invoice.

### Behaviour when the key is missing

**A.** Degrade to a fake, consistent with all three existing adapters. **B.** Degrade but loudly, with a CRITICAL line at startup and a field on the health endpoint, borrowing the treatment the quiet hours override already receives. **C.** Fail closed everywhere, which breaks the current property that the whole system runs with no credentials at all. **D.** Fail closed in production, fake in development, keyed off the existing `environment` setting.

### Ceiling behaviour mid-plan

**A.** Abort the course. **B.** Pause and require an explicit resume. **C.** Warn on the first breach and pause only on a second, higher bound.

## Decision

**One gateway, hand-rolled on `httpx`, following the existing adapter idiom exactly:** a `Protocol` in `base.py` beside an error taxonomy, one vendor implementation, one fake that lives in `src/` like `channels/fake.py`, construction confined to the composition roots, and recorded JSON fixtures replayed through `httpx.MockTransport` for contract tests.

**Model selection is one configured default plus per-task overrides**, keyed by a named task slot. There is no fallback model. A persistent failure of the configured model surfaces rather than silently changing which model wrote the user's course.

**Provider-reported cost is authoritative**, with a local price table as a fallback when the field is absent, and the source recorded on the row so a later discrepancy with the invoice is explainable. Unknown cost is recorded as unknown and never as zero, because zero is indistinguishable from a free call.

**Structured output uses strict `json_schema`**, validated against a Pydantic schema before the result reaches the caller, with exactly one bounded re-ask carrying the validation error. Note that this introduces Pydantic as a domain-type mechanism; `models.py` uses stdlib dataclasses throughout, and the gateway is the first place the two meet.

**Missing credential: option D, fail closed in production and fake in development**, chosen by the user on 2026-11-20. The `environment` setting already exists and already defaults to development, so the offline suite, a credential-free checkout and local work are unaffected, while a misconfigured production process refuses to start rather than fabricating a syllabus. This is a deliberate divergence from the pattern the other three adapters follow, and the reason is that the others degrade to something honest (a fake channel sends nothing, a null telemetry sink records nothing) whereas a fake model produces plausible content that a user would act on.

**Spend: a 2 USD per-course ceiling and a 5 USD daily alert threshold**, chosen by the user on 2026-11-20. Research and planning for one two-week course should cost well under a dollar, so both values are runaway protection rather than budgeting: a breach means something is looping, not that the course was large. The ceiling is enforced in the gateway before dispatch, and spend attributes to a budget scope rather than only to a run. Before a course exists, intake spend attributes to a setup session identifier that is promoted to the course identifier when the course is created, so the setup cost stays attached to the course it produced.

**Ceiling behaviour: option B, pause and require an explicit resume**, chosen by the user on 2026-11-20. The planner stops, tells the user what has been built and that the budget was reached, and waits. Resuming raises the ceiling for that course. Aborting would throw away everything already paid for, which is the opposite of what a cost control is for.

## Consequences

**Positive**

- The `runs` cost columns stop being dead weight, and unit economics are available from the first planned course rather than reconstructed later.
- One place to change a model, one place to read spend, and a ceiling that cannot be bypassed by a caller.
- No SDK, so the dependency surface for the first metered vendor is the HTTP client already in use.

**Negative**

- A new branch on `environment` that no existing factory has, and therefore a new way for development and production to differ. The CRITICAL-at-startup treatment is kept alongside it rather than replaced by it.
- A hard ceiling that fires mid-plan creates a paused state the step machine has to honour and a resume path to build and test. At 2 USD this path is unlikely to be exercised in normal use, which means it is the kind of code that rots unnoticed unless a test drives it deliberately.
- Pydantic enters the domain layer for the first time, alongside stdlib dataclasses. If that boundary is not held to the gateway's inputs and outputs, the codebase ends up with two conventions for the same job.
- The secret scanner's named patterns cover Telegram, Resend, PostHog, AWS and PEM blocks. An OpenRouter key is caught only by the generic quoted-assignment pattern, which is weaker. A named pattern is added with this work.

**Obligations this creates**

- The ceiling, the daily threshold, the per-call timeout, the retry schedule and the default model are configured values recorded in the ADR 0006 amendment, never literals.
- A test must drive the ceiling to a refusal and the refusal to a paused course and a successful resume, because the production path will rarely reach it.
- The telemetry scrub list strips a fixed set of property names and does not include `prompt`, `completion` or `query`. Those names are added, so the Phase 2 requirement that prompts never leave the process is enforced by the backstop and not only by discipline.
- A new import-linter contract forbids the processing core from importing the OpenRouter implementation module, matching the existing M13 contract for the channel vendor.

## Amendment, 2026-11-20: spend commits separately, and the model slots are named

Two gaps surfaced after this ADR was accepted, one in qa-mode and one during a
pre-implementation audit. Both are recorded here rather than left in the
documents that found them.

### Spend commits in its own transaction

ADR 0007 decision 5 establishes that domain writes reach Postgres through
`RunOutcome` and commit inside the single run transaction. **Spend is a
deliberate exception.** The gateway commits the cost row as soon as a call
returns, independently of whether the run later commits.

The reason is that this ADR enforces the ceiling from recorded spend. If spend
were recorded only when a run succeeds, a repeating crash would spend money on
every attempt and record none of it, and the ceiling would never trip. That is
the exact scenario the ceiling exists for, so the control cannot depend on the
success of the thing it is meant to bound.

Three consequences follow, and the third is the uncomfortable one.

- A run now has two commit authorities, which ADR 0007 otherwise avoids. The
  scope is deliberately narrow: spend rows only, append-only, never read back
  as domain state.
- A discarded attempt's spend is still counted against the course. That is
  correct, because the money left the account, and it will look odd when
  reconciling a course that was retried. MG-AC-5 asserts it on purpose.
- The M8 guarantee that a run leaves no half-applied state now holds for
  everything except the ledger, and the ledger is append-only precisely so
  that a partial write of it cannot corrupt anything.

### The model slots

This ADR left the default model unset. It is now set.

| Slot | Model | Reasoning |
| :---- | :---- | :---- |
| Default, covering planning, drafting and research judgement | **Claude Sonnet** | Capable enough for syllabus drafting, which is the quality-sensitive task in this phase, without reaching for the largest model on work that is largely structured |
| `reply_classification` override | **Claude Haiku** | Classifying a reply as approve, revise, reject or unclear is a small, well-bounded task on short input. It is also the most frequent call in a conversation, so it is the one place a cheaper model measurably changes the per-course cost |

The override exists for a second reason beyond cost. A per-task override that
ships unused is an untested code path, and this phase would otherwise prove the
mechanism only in a test. Shipping one real override exercises it from the
first course.

**The exact OpenRouter slugs are confirmed against the live model list at
implementation.** This ADR names the models, not the identifier strings,
because a wrong identifier is a configuration error this ADR already requires
to fail loudly within one run, and guessing one here would plant it.

## Amendment, 2026-11-21: a separate running budget

ADR 0012 splits each course's spend into two scopes. The planning scope keeps
the 2 USD ceiling this ADR describes. A run scope, created at approval,
carries every Phase 3 session, quiz and memory extraction call under its own
3 USD ceiling (ADR 0006 parameter 23). The ceiling mechanism, enforcement
before dispatch, and the ledger are unchanged. A run budget breach pauses the
course rather than a planner session, and that path belongs to the session
engine.
