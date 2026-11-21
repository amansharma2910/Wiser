---
type: implementation_plan
feature: memory-layer
version: 1
status: approved
unplanned: false
linear_issue: null
created: 2026-11-21
updated: 2026-11-21
---

# Implementation Plan: Memory Layer

**Version 1.** Phase 3 of Wiser, per PRD section 9.3 and roadmap milestone M3.
The third of four Phase 3 plans. It extends the markdown course file that
ADR 0010 put on a backed-up volume, and adds hosted mem0 for learner facts.
It is written to by docs/plans/implementation_plan_session-engine_2.md and
docs/plans/implementation_plan_quiz-engine_1.md, and read by both when they
write lessons, questions and feedback.

## 1. Problem Statement

PRD section 5.3 gives the agent two kinds of memory. Markdown files hold the
instructions, the course plan, progress, and a log of what has been reported.
Hosted mem0 holds learner facts for semantic recall: misconceptions,
preferences, and which explanations worked.

Phase 2 built half of the first kind. The course file exists on the volume,
written by the planner, holding the syllabus prose and sequencing rationale.
Nothing records progress or what was reported, and nothing remembers the
learner from one session to the next. Without that, day 9's lesson is written
as if day 3's misconception never happened.

ADR 0010 already settled the split this feature must respect: a fact the
system queries or branches on lives in Postgres, and a fact a human or a
model reads as narrative lives in markdown. Scores, outcomes and dates are
Postgres facts. This feature does not move them.

## 2. Business Objective and End Goal

**Objective:** sessions get better as the course goes on, because what the
agent learned about the learner is used in later sessions. Indirectly, this
supports both business metrics.

**End goal for this phase:** the course file carries a readable,
append-only log of each session and of everything reported to the learner.
Misconceptions and effective explanations are captured automatically from
grading, stated preferences are captured from chat, and all of them are
recalled when the next lesson, question or feedback is written.

## 3. Users and UX

One learner. Mostly invisible:

- A lesson on day 9 that addresses the misconception from day 3 without being
  asked.
- "Remember that I prefer worked examples" is acknowledged and acted on in
  later sessions.
- The course file is readable by a human as the story of the course.

## 4. Functional Requirements

### Must

| ID | Requirement |
| :---- | :---- |
| M1 | After each session closes, a narrative entry is appended to the course file: the date, the topic, the outcome, how the answers went in words, and any slip against the planned date. Scores and outcomes stay in Postgres as the record (ADR 0010). The file is narrative only. |
| M2 | An append-only log section of what was reported to the learner: session closes, the course closing message, and pause or resume notices. PRD section 5.3 names this log explicitly. |
| M3 | The ADR 0010 write order holds for every new write: file first, then the Postgres commit, with Postgres as the point of record. A crash between the two leaves an inert entry that the retried step overwrites. |
| M4 | A memory adapter interface with a hosted mem0 implementation. No mem0 type crosses the boundary, enforced by an import-linter contract, mirroring the channel, gateway and search boundaries. |
| M5 | Misconceptions are written automatically from grading. A partial or wrong answer yields a misconception fact, taken from the grader's own output so it costs no extra model call where possible. |
| M6 | Explanations that worked are written automatically. When a topic reviewed correct follows an earlier wrong or partial answer on it, the earlier feedback's explanation is recorded as one that worked. |
| M7 | Preferences the learner states in chat are written as preference facts. |
| M8 | Lesson writing, question writing and feedback each recall a bounded number of facts relevant to the current topic and include them in the model's context. |
| M9 | mem0 is an enhancement, never a dependency. When it is unavailable, sessions proceed without recalled facts, and writes are queued in Postgres and retried, so no fact is lost to an outage. |
| M10 | Facts never contain secrets or keys (PRD section 7.1). Each fact carries the course and topic it came from as metadata. |
| M11 | A fake memory adapter for the automated suite, including unavailability and slow responses. |
| M12 | Telemetry for fact written by kind, facts recalled per call, and memory unavailable. Never fact content. The taxonomy is owned by metrics-mode. |

### Should

| ID | Requirement |
| :---- | :---- |
| S1 | Promoted to Must and made the record by ADR 0013: facts live in Postgres first, and mem0 holds a searchable copy. As first written: every fact written to mem0 is mirrored in Postgres. This survives the loss of the mem0 account, gives the audit trail PRD section 7.2 asks for, and makes S2 cheap. See open question 1. |
| S2 | `/memory` lists what Wiser remembers about the learner, and `/forget` removes a fact from both mem0 and the mirror. |
| S3 | Preference facts carry across courses. Misconceptions are recalled only within their own course unless architecture-mode finds a reason otherwise. |

S2 and S3 are committed to the Phase 3 build (decided 2026-11-21). S3 was
chosen over the recommendation to defer it. It matters inside Phase 3,
because session-engine v2 adds `/endcourse`, so a second course can follow
the first. Both stay Should requirements. ML-AC-12 and ML-AC-14 stay
advisory, and ML-AC-11 blocks because a half-done delete is a privacy defect.

### Could

| ID | Requirement |
| :---- | :---- |
| C1 | An instructions file on the volume carrying the agent's standing session rules, editable without a deploy. |

### Won't (this phase)

Self-hosted mem0 or any vector store of our own. Showing memory on the
dashboard (Phase 5). Moving any structured fact into markdown. Summarising or
compacting the course file.

## 5. Non-Functional Requirements

- **Latency:** recall adds no more than a few seconds to a step and is
  bounded by a timeout, after which the step proceeds without facts.
- **Backups:** the course file is covered by the ADR 0010 backup. mem0 is a
  hosted service that our backups do not cover, which is the main argument
  for S1.
- **Single writer:** the existing advisory lock keeps one writer on the
  course file, as ADR 0010 relies on.
- **Data handling:** fact content passes to mem0, which PRD section 7.1
  already lists as a processor of learner data.
- **Secrets:** the mem0 key lives in environment configuration only, covered
  by the existing secret scan.

## 6. Inputs and Outputs

| Direction | Item | Source or destination |
| :---- | :---- | :---- |
| In | Session outcomes and narrative | Session engine |
| In | Bands and feedback | Quiz engine |
| In | Stated preferences | Session engine routing |
| Out | Session log and reported log entries | Markdown course file on the volume |
| Out | Learner facts | Hosted mem0, and the Postgres mirror (S1) |
| Out | Recalled facts for a topic | Session engine and quiz engine |
| Out | Telemetry events | PostHog |

## 7. Success Criteria

1. A completed session appends exactly one narrative entry and one reported
   entry to the course file, even across an injected crash between the file
   write and the commit.
2. No score, outcome or date exists only in markdown.
3. A scripted wrong answer writes one misconception. A later correct review
   on the same topic records the earlier explanation as one that worked.
4. A stated preference is written and is present in the next lesson's
   context.
5. With mem0 unavailable, a full session completes, the writes are queued,
   and they reach mem0 when it returns.
6. The import contract holds: the processing core never imports the mem0
   implementation.
7. The full suite passes offline with no mem0 key.

## 8. Failure Handling and Fallbacks

| Failure | Handling |
| :---- | :---- |
| mem0 unavailable or slow | Proceed without recalled facts after a timeout. Queue writes and retry (M9). |
| mem0 returns irrelevant facts | Bounded count keeps the damage small. Recall quality is checked in the manual course run. |
| Course file write fails | The step fails before it commits, per ADR 0010, and retries. |
| Disk full on the volume | The step fails loudly and an alert is raised through the ADR 0003 path. No session state is committed without its narrative. |
| mem0 key missing in production | Startup logs CRITICAL and runs without recall, unlike the gateway and search adapters, because memory is an enhancement (M9). |

## 9. Non-Goals

Carried forward from PRD section 1. Also out of scope: a self-hosted memory
store, memory editing on the dashboard, and cross-learner memory.

## 10. Open Questions

1. **Postgres mirror of facts (S1).** Recommendation: build it. It is a
   single table, it makes `/memory` and `/forget` straightforward, and without
   it the learner's facts exist only at a vendor our backups do not cover.
   This sits close to ADR 0010's no-duplication rule, so architecture-mode
   should record the reasoning: mem0 is treated as a recall index over the
   Postgres record, not as a second record.
2. **Version control of memory files.** PRD section 7.2 says memory files are
   kept under version control so changes to the agent's notes can be
   reviewed. The volume today is not a repository. Options: a git repository
   inside the volume with one commit per write, or accept the append-only log
   as the review trail. Owned by architecture-mode.
3. **mem0 integration style.** Hand-rolled on `httpx`, like every other
   adapter in the project, or mem0's SDK. Recommendation: hand-rolled, for
   consistency and for the same reasons as ADRs 0008 and 0009. Owned by
   architecture-mode.
4. **Recall bound.** How many facts per call, and the recall timeout. Owned
   by architecture-mode, and recorded in ADR 0006.

## 11. Chosen Approach

Settled in architecture-mode on 2026-11-21 and recorded in ADR 0013, with the
numbers in the Phase 3 amendment to ADR 0006.

| Decision | Choice | ADR |
| :---- | :---- | :---- |
| Record of learner facts | A `learner_facts` table in Postgres. S1's mirror is promoted from Should to the record itself. A fact is something the system queries, so Postgres is its home under ADR 0010's rule. | 0013 |
| mem0's role | A recall index over that table. Called with `infer: false` only, so mem0 runs no model calls of its own and every model call stays in the ledger. | 0013 |
| Extraction | Through our own gateway, on the run budget. Misconceptions and worked explanations come from the grader's existing output fields. | 0013, 0012 |
| Sync | mem0 writes are queued from the table and retried. An unsynced fact is still recalled from Postgres by topic. | 0013 |
| Recall | Up to 8 facts, 3 second timeout, then topic-keyed recall from Postgres. | 0006 params 33, 34 |
| Adapter | Hand-rolled on `httpx` behind a memory port with a fake and an import-linter contract. | 0013 |
| Course file | Entries upserted by marker through the existing atomic write. A retried step overwrites its own entry. ADR 0010's write order holds. | 0013 |
| PRD 7.2 | Met by the marker-keyed log and daily backups, not git. A recorded deviation. | 0013 |

**Open questions.**

1. **Postgres mirror. Closed, and strengthened**: Postgres is the record and
   mem0 the index.
2. **Version control of memory files. Closed**: the log and backups, with the
   deviation from PRD section 7.2 recorded in ADR 0013.
3. **mem0 integration style. Closed as recommended**: hand-rolled on `httpx`.
4. **Recall bound. Closed**: parameters 33 and 34.

**One fact to confirm before implementation, with the rule now decided.**
Whether mem0 adds with `infer: false` still need the account's own model key
once the 30 day free period ends. The user decided on 2026-11-21 that if
they do, a key is supplied and mem0 stays. This was chosen over the
recommendation to fall back to topic-keyed Postgres recall. The check, and
how mem0 accepts the key, are confirmed when the mem0 account is created,
before implementation, and recorded here. The key's embedding spend falls
outside the OpenRouter ledger, a deviation recorded in the ADR 0013
amendment. Topic-keyed Postgres recall stays the fallback if mem0 is dropped
for any other reason.

## 12. QA

Defined in qa-mode on 2026-11-21, under the rules set out in the
session-engine plan's section 12.

**One new crash point.** `crash_after_memory_sync` fires between mem0
confirming an add and the fact's synced mark committing. It is the window
where a retry can add the same fact to mem0 twice, and nothing else in the
suite can reach it.

### 12.1 Acceptance Criteria

| ID | Criterion | Pass condition |
| :---- | :---- | :---- |
| ML-AC-1 | One entry per marker, even across a crash | A closed session leaves exactly one session block and one reported block in the course file. With `crash_after_markdown` armed, the retry overwrites its own blocks, and there is still exactly one block per marker |
| ML-AC-2 | A damaged marker is refused | A course file with a hand-damaged marker makes the writer refuse. The step fails loudly, commits nothing, and raises an alert. The file is not rewritten |
| ML-AC-3 | No structured fact lives only in markdown | Every score, outcome and date that appears in a session block exists in Postgres with the same value |
| ML-AC-4 | Facts are written to Postgres first, at no extra cost | A wrong or partial answer writes one misconception row from the grader's output with no extra model call, asserted by call count. A later correct review on that topic records the earlier explanation as one that worked. A stated preference writes a preference row |
| ML-AC-5 | mem0 never extracts | Every add request sent to mem0 carries `infer: false`, asserted on the transport |
| ML-AC-6 | Recall degrades, never blocks | With mem0 timing out after 3 seconds or erroring, the lesson prompt still contains the topic's facts from Postgres, and the session completes |
| ML-AC-7 | No fact is lost or duplicated in sync | With mem0 down, facts stay unsynced and are synced in order once it returns. With `crash_after_memory_sync` armed, the retry does not create a second mem0 memory for the fact, and recall never returns the same fact twice |
| ML-AC-8 | Recall is bounded and used | Recall returns at most 8 facts, and recalled facts appear in the lesson, question-writing and feedback prompts |
| ML-AC-9 | A missing key degrades rather than refuses | With no mem0 key in production, startup logs CRITICAL and the system runs with topic-keyed recall only |
| ML-AC-10 | The vendor stays behind its port | The import contract holds: the processing core never imports the mem0 implementation |
| ML-AC-11 | A forgotten fact stays forgotten | After `/forget`, the fact is gone from Postgres and mem0 and is never recalled again. A failed mem0 delete is retried. Blocking once `/forget` exists |
| ML-AC-12 | `/memory` lists what is remembered | It lists the learner's facts by kind. Advisory |
| ML-AC-13 | A restore brings memory back | The restore drill recovers `learner_facts` and a course file containing session blocks, from the same point in time. Manual test 25 |
| ML-AC-14 | Preferences carry into the next course | With a preference recorded in a course that was completed or ended with `/endcourse`, the first lesson of a new course receives it in recall. A misconception from the earlier course is not recalled. Advisory |

### 12.2 Evaluation Criteria

- **ML-AC-1 to ML-AC-11 and ML-AC-13 are release blocking.** ML-AC-12 and
  ML-AC-14 are advisory. `/memory` and `/forget` are committed to the Phase 3
  build, so ML-AC-11 applies in full: a delete that only half happens is a
  privacy defect, not a nicety.
- ML-AC-5 is what keeps the 100 percent accounted-call target true. It is
  asserted on the outgoing request, because a fake mem0 would accept either
  value.
- ML-AC-6 is the guarantee that mem0 is an enhancement. A session that waits
  on mem0 is a failed test.

### 12.3 Automated Test Cases

**Unit, fast, no I/O**

1. Marker parsing and upsert: a new block, a replaced block, a block in each section, and a damaged marker (ML-AC-1, ML-AC-2)
2. Fact extraction from grader output for each band, with no model call (ML-AC-4)
3. Recall merge: mem0 results deduplicated by fact id, bounded at 8, with Postgres fallback (ML-AC-7, ML-AC-8)

**Integration, fakes plus Postgres plus a temporary directory**

4. ML-AC-1: a closed session, then `crash_after_markdown` and retry
5. ML-AC-3: compare every value in the session blocks against Postgres
6. ML-AC-4: a wrong answer, then a correct review on the same topic
7. ML-AC-6: fake mem0 timing out, then erroring
8. ML-AC-7: fake mem0 down for three facts, then up; then `crash_after_memory_sync`
9. ML-AC-11: `/forget` with a mem0 delete that fails once

**Contract**

10. Recorded mem0 add, search, list and delete responses parse through the adapter, and a changed field fails loudly

**Static**

11. ML-AC-10: the import contract and the source-scan test include the memory adapter
12. `learner_facts` and the sync queue are in `ALL_TABLES`, and the mem0 key is in `.env.example` and the secret scan

**Added 2026-11-21** (numbered on, so earlier references hold)

13. ML-AC-14, integration: a preference and a misconception in a course ended with `/endcourse`, then recall for the first lesson of a new course

### 12.4 Edge Cases to Handle

| Edge case | Required behaviour |
| :---- | :---- |
| The course file is deleted by hand mid-course | The writer refuses rather than recreating a partial file, and an alert is raised. Postgres still holds every structured fact |
| A preference contradicts an earlier one | Both are kept. The newer is recalled first |
| mem0's quota is exhausted | Treated like unavailability: queued, retried, recall falls back to Postgres |
| A fact would contain a URL, a key-like string or an email address | Stored, because it is learner data, but never logged or emitted in telemetry |
| The volume is full | The step fails before it commits, and an alert is raised |
| mem0 returns a memory with no fact id in its metadata | Ignored for recall. It was not written by Wiser |
