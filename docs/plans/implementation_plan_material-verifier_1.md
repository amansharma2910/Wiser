---
type: implementation_plan
feature: material-verifier
version: 1
status: approved
unplanned: false
linear_issue: null
created: 2026-11-24
updated: 2026-11-24
---

# Implementation Plan: Material Verifier

**Version 1.** Phase 4 of Wiser, per PRD section 9.3 and roadmap milestone M4.
The third of three Phase 4 plans, after
docs/plans/implementation_plan_nudge-policy_1.md and
docs/plans/implementation_plan_weekly-replan_2.md. It reuses the material
researcher's search adapter and link checks for alternatives (PRD
section 9.2), and acts on the source link the quiz engine stores with every
question (quiz-engine M4).

## 1. Problem Statement

Every read-list link passes a light fetch and relevance check at ingest
(PRD section 5.2, decision 8), but the learner has no way to ask whether a
particular reading is worth their time. A weak source stays on the list, and
lessons and quiz questions keep drawing on it.

PRD sections 5.3 and 11.1 require an on-request verification: the agent
grades a read-list source against the course plan and the learner's goal,
level and time, returns a three-band verdict (worth reading, mixed, skip)
with written justification and a summary of the core ideas, and for a skip
verdict marks the source not recommended, drops its quiz questions, and
offers alternatives that are added only after the learner confirms them.

## 2. Business Objective and End Goal

**Objective:** protect the quiz score trend by keeping weak material out of
lessons and questions, and keep daily effort small by telling the learner
what to skip.

**End goal for this phase:** the learner asks Wiser to verify a reading, by
command or in plain words, and receives a verdict, its reasoning and a core
idea summary. On a skip verdict they are offered up to two verified
alternatives, and the ones they confirm become that topic's reading for later
sessions.

## 3. Users and UX

One learner, over Telegram.

1. **Asking.** `/verify` lists the read list, numbered. `/verify 3` verifies
   item 3. A plain message such as "is the second link any good?", sent when
   no quiz question is open, is recognised and confirmed first: "Verify
   reading 2, <title>? Reply yes." Only a "yes" starts grading.
2. **Report.** A verdict (worth reading, mixed, or skip), a short
   justification covering relevance and quality, and three to five core
   ideas.
3. **Skip verdict.** The source is marked not recommended and stays on the
   list. Wiser offers up to two alternatives on the same topic, numbered:
   "Reply 1, 2, both, or none."
4. **Outcome.** Wiser says what changed: which alternatives joined the read
   list, and that later lessons and reviews for the topic will draw on them,
   or on the lesson itself if none were chosen.
5. **Mixed verdict.** The source stays fully active, and the caveat is
   recorded with it.

## 4. Functional Requirements

### Must

| ID | Requirement |
| :---- | :---- |
| M1 | **Command.** `/verify` with no argument lists the active course's read list, numbered, with any stored verdict beside each item. `/verify <n>` verifies item n. Matched deterministically in the command table, so it never passes through a model. |
| M2 | **Plain-language request.** A request to verify a reading is recognised only when no quiz question is open and no other confirmation is pending, and the message is question-like or mentions a reading, link, source, article or list number. Such messages go to a small classifier call (task slot `verify_intent`), decided on 2026-11-24 because the free-form path is rule-based and has no model call to share. A message the classifier does not recognise is passed to the session engine unchanged. A recognised request is never acted on directly. Wiser names the item it understood and asks for "yes" within the confirmation window. Any other reply cancels it and is routed normally. This follows the `/endcourse` pending-request pattern (ADR 0011), so a misread message cannot change state (session-engine M13). |
| M3 | **Read list only.** Only items on the active course's read list can be verified. A pasted URL that is not on the list gets a reply saying so. |
| M4 | **Grading input.** A source is graded only on its fetched and parsed content (PRD section 5.2). The stored extract is used as stored, including a truncated one, and the report says when it was truncated (decided 2026-11-24, over a fresh fetch). If no usable extract exists, the source is fetched once through the researcher's fetch path. If that fails, Wiser says the source could not be read and gives no verdict. |
| M5 | **Verdict.** One model call through the gateway grades the source against the course plan, the topic, and the learner's goal, level and minutes per day. It returns a three-band verdict (worth reading, mixed, skip), a written justification covering relevance and quality, and three to five core ideas, as structured output. There is no numeric score and no threshold (PRD decision 6). |
| M6 | **Stored result.** The verdict, justification, core ideas, model, and date are stored with the read-list item. A repeat `/verify` of the same item returns the stored report without a new model call. |
| M7 | **Skip effect.** In one commit: the item is marked not recommended and stays on the list (PRD decision 7, audit trail per section 7.2), and no later lesson, question or review is written from it. Questions are written per session from the topic's reading, so excluding the item is how its questions are dropped. The open session is not altered (M12). Questions already asked, and their grades, are kept. |
| M8 | **Alternatives.** On a skip verdict, up to two alternatives (proposed parameter 45) for the same topic are found through the researcher's search adapter and pass the same fetch and relevance checks as any read-list item, including the domain cap. They are offered numbered. The reply ("1", "2", "both" or "none") is taken as a pending confirmation within the window, by the same pattern as M2. |
| M9 | **Confirmed alternatives.** Confirmed alternatives join the read list for that topic with their stored extracts. Later lessons and reviews for the topic draw on them. If none are confirmed, the topic's later questions come from the lesson, a path quiz-engine M4 already supports. Content already taught is left alone. Wiser tells the learner what changed. |
| M10 | **Plan update.** When the read list changes, a new syllabus version and a course file log entry are written under ADR 0010, by marker before the commit. The topic spine and schedule are not changed. |
| M11 | **Mixed effect.** A mixed verdict leaves the source fully active and records the caveat with it. |
| M12 | **Open session.** Verification can be requested at any time and never changes the state of an open session. A skip verdict on a source the open session is using takes effect from the next session. |
| M13 | **Telemetry.** Verification requested (command or plain language), verdict band, alternatives offered and confirmed, and fetch failures. Never message or source content. The taxonomy is owned by metrics-mode. |
| M14 | **Fakes.** The flow runs against the fake gateway, fake search adapter and fake fetcher, with no network calls. |
| M15 | **Grading eval set.** A labelled set of sources with expected verdicts, in the style of `backend/evals/grading_set.json`, so the 85 percent agreement benchmark (PRD section 8.2) can be measured before and after prompt changes. |

### Should

| ID | Requirement |
| :---- | :---- |
| S1 | `/verify <n> again` regrades an item, replacing the stored verdict, for when the learner disagrees or the source has changed. |
| S2 | A CLI command that verifies a read-list item against real vendors without sending anything, for tuning the prompt. |

### Could

| ID | Requirement |
| :---- | :---- |
| C1 | Show the stored verdict beside each item in the lesson's source link. |

### Won't (this phase)

Verifying links that are not on the read list. Automatic grading before a
source is first suggested (PRD decision 8). Numeric scores. Changing the
topic spine or schedule because of a verdict. Octen as a search fallback for
alternatives (Phase 5).

## 5. Non-Functional Requirements

- **Cost:** one grading call per verification, plus at most 1 search and 6
  fetches for alternatives on a skip verdict (parameter 48), and a small
  classifier call on gated plain-language messages. All on the run budget,
  checked before each call. At the ceiling, verification answers
  "unavailable now" and never pauses the course (ADR 0017 decision 6). A
  stored verdict costs nothing to repeat.
- **Step budget:** grading fits in one 120 second step. Finding and checking
  alternatives may take a further step, under the research retry schedule
  (ADR 0006 parameter 20).
- **Quality:** at least 85 percent agreement with the learner's own judgment
  on 10 verified sources (PRD section 8.2).
- **Link validity:** every alternative resolves when offered, as for every
  read-list link.
- **Quiet hours:** verification replies answer the learner's own message and
  are exempt within the ADR 0014 window. A report that takes longer is held
  like any other message.

## 6. Inputs and Outputs

**Inputs:** the read-list item and its stored extract, the course plan and
topic, the learner's goal, level and minutes per day, and the search adapter
for alternatives.

**Outputs:** a verification report, a stored verdict on the item, the
not-recommended flag, dropped questions, new read-list items, a syllabus
version and course file entry when the list changes, and telemetry events.

## 7. Success Criteria

1. `/verify 2` returns a verdict, justification and core ideas from the
   stored extract.
2. A plain-language request is confirmed before grading, and is never
   recognised while a quiz question is open.
3. A skip verdict marks the item not recommended, keeps it on the list, and
   stops any later question being written from it.
4. Up to two alternatives are offered, every one has passed the link checks,
   and only confirmed ones join the read list.
5. With no alternatives confirmed, the topic's later questions come from the
   lesson.
6. An unreadable source gets no verdict and a plain explanation.

## 8. Failure Handling and Fallbacks

| Failure | Behaviour |
| :---- | :---- |
| Source cannot be fetched or parsed | No verdict. Wiser says so (PRD section 5.2). |
| Model call fails or the ceiling is reached | Wiser says verification is unavailable now. Nothing is stored or changed. The course is not paused. |
| Search finds no alternative that passes the checks | The skip verdict stands, Wiser says no alternative was found, and the topic falls back to the lesson. |
| Confirmation reply arrives after the window | Treated as a normal message. Nothing is applied. |
| Crash between verdict and skip effect | The skip effect is one commit, so a retry applies it once or not at all. |

## 9. Non-Goals

Carried forward from PRD section 1: multiple users, more than one course at a
time, payments, long-running subjects, a native mobile app, and any component
from TheAgentic library. Also out of scope: verifying arbitrary links, Octen,
and dashboard display of source grades (Phase 5).

## 10. Open Questions

None open. Resolved on 2026-11-24:

1. **One verdict or two bands.** One three-band verdict, with relevance and
   quality covered in the justification (PRD decision 6).
2. **Stored extract or fresh fetch.** The stored extract (M4).
3. **Recognition cost.** A separate `verify_intent` classifier call behind a
   gate (M2). The assumption that recognition could share an existing call
   did not hold.
4. **Parameters.** ADR 0006 parameters 45, 46 and 48.

## 11. Chosen Approach

Decided in architecture-mode on 2026-11-24. ADR 0017 (owners, routing,
spend) and ADR 0020 (verifier), with ADR 0006 Part 5.

- **Owner.** A new package, `wiser.verifier` (`wiser/verify.py` is taken by
  `verify-live`), with timer kind `verifier` and continuation owner
  `verifier`.
- **Routing.** `/verify` joins the command table. Verify-confirm and
  alternatives-pick are pending requests in a new `courses.pending_request`
  column, one at a time per course, checked before state-first routing and
  matched only against their exact reply grammar.
- **Storage.** `read_list_items` gains `verdict`, `verdict_justification`,
  `core_ideas`, `verdict_model`, `verified_at` and `not_recommended`.
  `decision` keeps its ingest meaning. `topic_reading` excludes
  not-recommended items.
- **Alternatives.** The researcher is built once in `factories.py` and
  shared with the planner. The verifier supplies its own seen set and domain
  counts, so parameter 21 holds. Confirmed items are inserted with
  `course_id` and `topic_id` under the course's planner session id, which
  `CourseRecord` now exposes.
- **Plan update.** A new approved syllabus version, using the supersede op
  from ADR 0019, and a course file entry by marker.
- **Migration 0005** carries the new columns.

## 12. QA

Defined in qa-mode on 2026-11-24. Test strategy as in the nudge-policy plan,
with the fake search adapter and fake fetcher. The shared Phase 4 criteria
P4-AC-1 to P4-AC-9 in docs/plans/implementation_plan_nudge-policy_1.md
section 12 apply here too.

**Two labelled sets.** `backend/evals/source_set.json` holds 10 read-list
sources with a course context and an expected verdict, confirmed by a person
before the gate runs. `backend/evals/verify_intent_set.json` holds about 30
plain messages labelled verify request (with the item meant) or not.

**A recorded deviation.** The user set the source grading gate at 8 of 10 on
2026-11-24, which is 80 percent against PRD section 8.2's 85 percent. Ten
sources is a small sample, where one disagreement moves the score 10 points.
The gate is revisited once a real course has produced verified sources.

### 12.1 Acceptance Criteria

| ID | Criterion | Pass condition |
| :---- | :---- | :---- |
| MV-AC-1 | `/verify` lists and grades deterministically | `/verify` lists the read list numbered, with stored verdicts, and makes zero model calls. `/verify 2` grades item 2. A number out of range returns the list |
| MV-AC-2 | Plain-language requests are confirmed first | A gated message the classifier recognises produces a confirmation naming the item and no grading. "yes" within 10 minutes grades it. Any other reply cancels it and is routed normally. A "yes" after 11 minutes grades nothing. No message is classified while a quiz question is open |
| MV-AC-3 | Only read-list items can be verified | A pasted URL not on the read list gets a reply saying so, with zero model and search calls |
| MV-AC-4 | Grading uses the stored extract | The grading prompt contains the item's stored extract, and the search adapter receives zero calls. A truncated extract is graded and the report says so. With no usable extract, exactly one fetch is made. A failed fetch gives no verdict and stores nothing |
| MV-AC-5 | The verdict is complete and stored | The report has one band of three, a justification and 3 to 5 core ideas. The item's verdict columns are filled. A repeat `/verify` of the item returns the stored report with zero model calls |
| MV-AC-6 | A skip stops the source being used | After a skip verdict the item has `not_recommended` true and its `decision` unchanged. `topic_reading` no longer returns it. The topic's next lesson, questions and reviews draw nothing from it. The open session is unchanged, and answers already given are kept |
| MV-AC-7 | Alternatives pass every check | At most 2 are offered. Each passed the fetch and relevance checks, the domain cap holds across the course, and none is a URL already in the course's read list. One verification makes at most 1 search and 6 fetches |
| MV-AC-8 | Only confirmed alternatives join, and they are used | "1", "2", "both" or "none" within 10 minutes is applied as asked. Confirmed items have `course_id` and `topic_id` set and are returned by `topic_reading`. The topic's next lesson uses one. With "none", the topic's next questions are written from the lesson |
| MV-AC-9 | A read-list change is a plan version | A new approved syllabus version supersedes the previous approved one, the course file gains exactly one entry, and the topic spine is unchanged |
| MV-AC-10 | A mixed verdict changes nothing but the record | The item stays active, and its caveat is stored and shown in the report |
| MV-AC-11 | Spend degrades, never pauses | At a lowered ceiling, verification answers "unavailable now", stores nothing, makes zero gateway calls, and the course stays active |
| MV-AC-12 | The skip effect happens once | With `crash_mid_step` between the verdict and the skip effect, a restart applies the effect once, offers alternatives once, and sends one report |
| MV-AC-13 | Source grading agrees with a person | On the confirmed `source_set.json`, at least 8 of 10 verdicts match the label (recorded deviation above) |
| MV-AC-14 | Plain-language recognition is good enough | Accuracy on `verify_intent_set.json` is recorded, with false positives and misses listed. Advisory, because a false positive costs only a confirmation and a miss leaves `/verify` |
| MV-AC-15 | Verifier telemetry carries no content | Every verifier event is in the taxonomy, with no URL, source text, core idea or message text |
| MV-AC-16 | A regrade replaces the stored verdict | `/verify <n> again` grades afresh and replaces the stored verdict. Advisory (S1) |

### 12.2 Evaluation Criteria

- **Blocking:** MV-AC-1 to MV-AC-13 and MV-AC-15. MV-AC-14 and MV-AC-16 are
  advisory.
- MV-AC-6 and MV-AC-8 together are the feature's point: a skipped source
  stops reaching the learner, and something better or the lesson takes its
  place. A failure in either is a design defect.
- IDs are appended, never renumbered. Flakiness is failure.

### 12.3 Automated Test Cases

**Unit, fast, no I/O**

1. The pick reply grammar: "1", "2", "both", "none", and everything else (MV-AC-8)
2. Verdict schema validation, including too few or too many core ideas (MV-AC-5)

**Integration, fakes plus Postgres plus a temporary directory**

3. `/verify` listing, grading, out-of-range, and a repeat (MV-AC-1, MV-AC-5)
4. Plain-language confirm, decline, lapse, and a quiz question open (MV-AC-2)
5. A URL not on the list (MV-AC-3)
6. Stored, truncated and missing extracts, and a failed fetch (MV-AC-4)
7. A skip verdict followed by the topic's next session (MV-AC-6)
8. Alternatives with the domain cap near its limit and a candidate already on the list (MV-AC-7)
9. Each pick reply, then the topic's next session (MV-AC-8, MV-AC-9)
10. A mixed verdict (MV-AC-10)
11. A lowered ceiling (MV-AC-11)
12. `crash_mid_step` between verdict and skip effect (MV-AC-12)

**Eval**

13. `source_set.json` and `verify_intent_set.json` through the real task slots when a key is present, skipped otherwise (MV-AC-13, MV-AC-14)

**Static**

14. Telemetry taxonomy and scrub list for every verifier event (MV-AC-15)

### 12.4 Edge Cases to Handle

| Edge case | Required behaviour |
| :---- | :---- |
| `/verify` on an item already marked not recommended | Returns the stored report and offers alternatives again |
| The skipped source is the topic's only reading and "none" is picked | Later questions come from the lesson, and the lesson says it is not drawn from a verified source |
| A skip verdict on the source the open session is using | The open session continues unchanged. The effect starts with the next session |
| No alternative passes the checks | The skip stands and Wiser says no alternative was found |
| `/verify` while a re-plan proposal is pending | Handled normally. The proposal stays pending |
| A pick reply within the window arrives during quiet hours | Applied. The confirmation is a reply to the learner's own message and is sent at once, exempt under ADR 0014 |
