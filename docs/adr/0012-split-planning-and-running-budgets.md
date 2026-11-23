---
type: adr
id: 0012
status: accepted
supersedes: null
related_feature: session-engine
created: 2026-11-21
---

# 0012. Separate spend budgets for planning a course and running it

## Context

ADR 0008 made spend control a hard ceiling checked before dispatch, and ADR
0006 parameter 12 set it at 2 USD per course: roughly an order of magnitude
above the expected cost of planning one course, so that a breach indicates a
loop rather than a large course.

The ceiling is keyed on a `budget_scope` string, not on a course id or a
phase. The setup scope is created at intake and copied onto
`courses.budget_scope`, so any later call carrying that scope counts against
the same 2 USD that planning already spent. The pause and resume path for a
breach lives on the planner session, which is closed after approval.

Phase 3 runs model calls every study day. Estimated at the OpenRouter price
for Claude Sonnet 5.5 on 2026-11-21 (2.00 USD per million input tokens, 10.00
per million output), with the stored extract of about 5,000 tokens carried in
each call:

| Call per session | Estimate |
| :---- | :---- |
| Lesson primer | about 0.020 USD |
| Question writing, three questions with rubrics | about 0.026 USD |
| Two free-text grades | about 0.034 USD |
| Two reviews, written and graded | about 0.045 USD |
| Routing and free-form answers | about 0.010 USD |
| **Per session** | **0.10 to 0.14 USD uncached, about 0.08 with the extract cached** |

Fourteen sessions cost 1.1 to 1.9 USD. Added to the assumed 1.00 USD median
for planning, a course would reach 2.1 to 2.9 USD and trip the ceiling even
with caching.

## Options Considered

### A. Split the scope: planning keeps 2 USD, running gets its own budget

A second budget scope per course, created at approval, carries every Phase 3
model call. Each scope has its own ceiling.

- **Blast radius:** a run scope column on `courses`, a run ceiling setting,
  and a course-level spend pause that the session engine owns.
- **Cost:** none. It changes where spend is counted, not how much.
- **Risk:** two ceilings to explain. A course can be paused on its run budget
  while its planning budget is untouched, which is correct but new.

### B. Raise the single ceiling to 5 USD

- **Blast radius:** one configuration value.
- **Risk:** a planning loop can now spend 5 USD before it trips, which
  removes the property ADR 0006 chose 2 USD for. Planning and running cost
  remain mixed in one figure.

### C. A per-session cap under a raised course cap

For example 0.30 USD per session under a 5 USD course cap.

- **Blast radius:** a second kind of ceiling in the gateway, with its own
  enforcement and tests.
- **Risk:** the most precise loop detection, at the cost of the most
  machinery for a single learner.

## Decision

**Option A**, chosen by the user on 2026-11-21.

1. At approval, the course gains a run budget scope, distinct from its
   planning scope, and every session, quiz and memory extraction call carries
   it.
2. The run ceiling is **3 USD per course** (ADR 0006 parameter 23), about
   1.5 times the upper uncached estimate, so a breach still indicates a loop.
   The planning ceiling stays at 2 USD.
3. A run budget breach pauses the course, with pause reason `spend`, and tells
   the learner. `/resume` raises the run ceiling, stored on the course
   (ADR 0011 decision 8), by the same increment the planner uses and restarts
   the schedule. This path belongs to the session
   engine, because the planner session no longer exists.
4. Prompt caching of the stored extract is used where the gateway supports
   it, as a cost reduction rather than a dependency. The ceiling is sized
   without it.

## Consequences

**Positive**

- Planning keeps its loop detector at the value it was chosen for.
- The model-gateway tracking plan can report planning cost and running cost
  separately, which is the comparison anyone will want after the first
  course.

**Negative**

- The per-session estimate is reasoned, not measured. Like the 1.00 USD
  planning median, it stays an assumption until a real course runs.
- Two ceilings and two pause reasons to document and test.

**Obligations this creates**

- ADR 0008 receives a pointer amendment naming this ADR.
- metrics-mode adds per-session cost to the session-engine tracking plan, so
  the estimate above is replaced by a measured figure after the first course.

## Amendment, 2026-11-24: Phase 4 calls on the run budget

Every Phase 4 model and search call carries the course's run budget scope: nudge lines, intent classifiers, re-plan proposals, source grading and the verifier's research. Decision 3 still holds for the session engine's own calls. Phase 4 calls follow a different rule: each checks the ceiling before calling and degrades at or over it rather than pausing the course (ADR 0017 decision 6). The ceiling stays 3 USD (parameter 23). The per-session estimate above does not include Phase 4. A weekly re-plan, three nudge lines and a few verifications add an estimated 0.05 to 0.15 USD to a two-week course, which stays inside the ceiling, and is replaced by a measured figure after the first course.
