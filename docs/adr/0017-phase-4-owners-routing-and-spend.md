---
type: adr
id: 0017
status: accepted
supersedes: null
related_feature: nudge-policy
created: 2026-11-24
---

# 0017. Three Phase 4 owners on the event router, one pending request, and degrade-not-pause spend

## Context

Phase 4 adds three features: nudges for stalled sessions
(docs/plans/implementation_plan_nudge-policy_1.md), the weekly summary and
re-plan (docs/plans/implementation_plan_weekly-replan_2.md), and on-request
source verification (docs/plans/implementation_plan_material-verifier_1.md).

ADR 0011 put an event router above the planner and the session engine and
anticipated the re-plan as a third owner. The repository survey of
2026-11-24 found these constraints:

- Owners are chosen in `worker/handler.py` `_route`: continuations by
  `payload.owner`, timers by `timer_kind`, text to the planner while a
  planner session is open, otherwise to `SessionEngine.takes`, which claims
  any non-reserved text while a course is live. A timer of unknown kind falls
  silently to Phase 1.
- The only pending confirmation is `/endcourse`, held in
  `courses.end_requested_at` and checked before state-first routing.
- Free-form questions are recognised by the `is_question` regex, not by a
  model. ADR 0011 decision 3 says a model classification is used; the code
  does not do that (corrected in the ADR 0011 amendment of this date).
- A plain "yes" is the ready reply at a pending check-in.
- Every catch of `SpendCeilingError` pauses the course. The gateway exposes
  `check_ceiling`, which can be called without making a call.
- `wiser/verify.py` already exists and backs `wiser verify-live`.

## Options Considered

### A. Hybrid: nudges inside the session engine, two new owners

- **Blast radius:** medium. Nudges reuse session timer cancellation.
- **Risk:** the session engine, already the largest module, takes on nudge
  scheduling.

### B. All three inside the session engine

- **Blast radius:** smallest router change, largest growth of
  `session/service.py` (2,084 lines).
- **Risk:** ownership blurs, which ADR 0011 was written to prevent.

### C. Three new owners, one per feature

- **Blast radius:** three packages, three timer kinds and three router
  branches. Nudges must provide their own suppression.
- **Risk:** the most routing surface to test.

## Decision

**Option C**, chosen by the user on 2026-11-24, over the recommendation of A.
The specifics below form part of the decision.

1. **Three owners.** Packages `wiser.nudge`, `wiser.replan` and
   `wiser.verifier` (not `verify`, which is taken). Each has a timer kind of
   the same name (`nudge`, `replan`, `verifier`) and a `ContinuationOwner`
   member. Each joins the import-linter source lists, the static source scans
   and `ALL_TABLES`, as ADR 0011 decision 9 required of `wiser.session`. None
   imports another Phase 4 package. Each may read the session engine's pure
   rules in `session/state.py`; none imports `session/service.py`.
2. **No silent fallthrough.** `_route` names every timer kind it accepts:
   `planner`, `session`, `nudge`, `replan`, `verifier`, and Phase 1's
   `checkin`, `noop` and `soak`. Any other kind is a routing error, logged
   and alerted, never handed to Phase 1. A test asserts it.
3. **Text routing order during a live course.** The planner keeps first
   claim while a planner session is open (ADR 0011 decision 1). Otherwise:
   1. **A pending request**, matched only against its exact reply grammar.
      Anything else clears it and routes on. At most one request is pending
      per course: setting one clears any other, and the learner sees only
      the newest prompt. The kinds are end-course (session engine, in
      `end_requested_at`, unchanged), verify-confirm ("yes") and
      alternatives-pick ("1", "2", "both", "none"), both owned by the
      verifier and held in a new `courses.pending_request` column (kind,
      created time, payload). Multiple-choice answers are letters
      (`grade_choice`), so the pick grammar does not collide with them.
   2. **Commands**, from the single table (ADR 0011 decision 2), which gains
      `/verify` (verifier) and `/approve` (re-plan; with no pending proposal
      it says so).
   3. **State-first session routing**, unchanged: an open quiz question
      takes the reply as its answer, and a ready reply at a pending check-in
      starts the session.
   4. **Re-plan approval gate.** If a proposal is pending, the session is
      not at its check-in step and no quiz question is open, the message
      goes to the re-plan owner's approval classifier.
   5. **Verify intent gate.** If no quiz question is open, the course has a
      read list, and the message is question-like (`is_question`) or matches
      a lexical prefilter for reading words (reading, link, source, article,
      a list number), it goes to the verifier's intent classifier.
   6. **Otherwise** the session engine, as today.
4. **Classifiers hand back.** A classifier that finds nothing for its owner
   queues a continuation with owner `session` carrying the original inbound,
   which the session engine handles exactly as it would have at step 6. Each
   inbound is handled once.
5. **What a classifier may do.** The verify intent classifier never acts: a
   hit only sets a verify-confirm pending request. The approval classifier
   can apply a pending, validated, bounded re-plan. That is the user's
   decision of 2026-11-24, and it overrides weekly-replan v1 M8, which said
   no message is interpreted as approval by a model. It is a bounded
   exception to session-engine M13: the only state a misread can change is
   applying a proposal the learner has already been shown, inside the limits
   of ADR 0019, and the confirmation message lists exactly what changed.
   Every proposal and reminder advertises `/approve` as the deterministic
   route, which matters because the gate excludes the check-in step.
6. **Spend: run budget, degrade, never pause.** Every Phase 4 model and
   search call carries the course's run budget scope (ADR 0012). Before each
   call the owner checks `check_ceiling`. At or over the ceiling it degrades:
   a nudge goes as its template alone, a weekly message goes as the summary
   alone, a verification answers "unavailable now", and a classifier returns
   "nothing for me" so the message routes on. Phase 4 code never pauses a
   course for spend. A `SpendCeilingError` raised despite the pre-check
   degrades the same way. Only the session engine's existing paths pause for
   spend.
7. **New task slots** for per-task model configuration (ADR 0008):
   `nudge_line`, `replan`, `approval_intent`, `verify_intent` and
   `verify_grade`. Settings reject unknown slots, so each is registered.

## Consequences

**Positive**

- Each feature has one owner and one timer kind, so a defect in one cannot
  be hidden by another.
- An unknown timer kind can no longer disappear into Phase 1.
- Spend never stops a course for an accountability feature.

**Negative**

- Free-form questions that pass the verify gate gain one step and one small
  model call before they are answered. The prefilter keeps chatter off the
  model.
- Plain-word re-plan approval is unreachable while a check-in is pending,
  which, with the weekly message sent at a check-in slot, will be common.
  `/approve` carries those cases.
- Nudges do not inherit session timer cancellation and need their own guard
  (ADR 0018).
- The router has three more branches and two classifier handoffs to test.

**Obligations this creates**

- Router tests: the precedence in decision 3, the handoff in decision 4, and
  the unknown-kind error in decision 2.
- A routing test that "yes" at a pending check-in starts the session even
  with a re-plan proposal pending.
