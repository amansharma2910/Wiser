---
type: implementation_plan
feature: quiz-engine
version: 1
status: approved
unplanned: false
linear_issue: null
created: 2026-11-21
updated: 2026-11-21
---

# Implementation Plan: Quiz Engine

**Version 1.** Phase 3 of Wiser, per PRD section 9.3 and roadmap milestone M3.
The second of four Phase 3 plans. It writes and grades the questions that
docs/plans/implementation_plan_session-engine_2.md asks, and schedules each
topic's spaced repetition reviews. It reads the stored reading that
docs/plans/implementation_plan_material-researcher_1.md persisted, and writes
learner facts through docs/plans/implementation_plan_memory-layer_1.md.

## 1. Problem Statement

Reading without recall practice is forgotten within days (PRD section 3).
Wiser's answer is a quiz in every session and a review timer on every topic,
with intervals that grow after a correct answer and shrink after a wrong one.

Two constraints from earlier phases set this feature's shape. PRD section 5.2
requires quiz questions on a reading to be written from the fetched content of
that reading, not from the model's memory, which is why Phase 2 stored every
verified extract. And PRD decision 5 sets the success metric as a positive
quiz score trend, so grading has to produce a number that trend can be
computed from, without the false precision of a numeric score from a model.

## 2. Business Objective and End Goal

**Objective:** the learner's understanding rises across the course, as shown
by graded quiz results (business goal 2), and what they learn survives the
two weeks through spaced review.

**End goal for this phase:** every session carries three questions in three
formats, written from the stored reading. Every answer is graded with written
feedback and scored, and every topic has a review schedule that responds to
how the learner answers.

## 3. Users and UX

One learner. The quiz engine has no surface of its own; its output appears
inside a session:

- A multiple choice question with lettered options. The answer is a letter or
  the option text.
- An explain it back question. The learner answers in their own words.
- An applied problem. The learner works through a short scenario.
- After each answer: correct, partly correct, or not quite, with what was
  right, what was missing, and a short explanation.
- Reviews appear after the day's three questions, marked as reviews of an
  earlier topic.

Grading is in three bands. The learner never sees a number like 72 out of 100,
because a model grader cannot reliably tell 72 from 78.

## 4. Functional Requirements

### Must

| ID | Requirement |
| :---- | :---- |
| M1 | Three formats: multiple choice, explain it back, and applied. Voice answers are Phase 5. |
| M2 | Each session gets three new questions on its topic, one per format. |
| M3 | Questions are written from the topic's stored extract when one exists, never from the model's memory. When the topic has no reading, questions are written from the generated lesson, and the question record is flagged as not grounded in a verified source. A truncated extract is used as stored. |
| M4 | Each question is stored before it is asked, with its format, topic, session, the read list item it was written from (or the lesson), and its answer key. For multiple choice that is the options and the correct option. For free text it is a rubric of expected points and a reference answer. Storing the source item lets Phase 4 drop a skip-band source's questions (PRD decision 7). |
| M5 | Multiple choice is graded by rule with no model call. A letter, a lowercase letter, or the option's text are all accepted. An answer that matches no option is re-asked once. |
| M6 | Explain it back and applied answers are graded by one model call through the gateway, against the stored rubric and the source text. The output is a band (correct, partial, wrong) and written feedback, under a strict schema. |
| M7 | Bands score 1, 0.5 and 0. Every graded answer stores its band, score, format, topic, session, study day and course week, so the weekly trend is a query and never a model output. |
| M8 | Each topic has a Leitner review box. Intervals are 1, 2, 4 and 8 calendar days. A correct review moves the topic up one box, a wrong one returns it to the first box, and a partial one leaves it in place. A topic enters the first box when its session completes. |
| M9 | Reviews ride on sessions. Due reviews are added after the day's three questions, one question per due topic, freshly written from that topic's stored source in a format different from its previous review where possible. Reviews are capped per session, and the overflow carries forward, oldest due first. |
| M10 | The answer is stored before grading starts. A grading failure never loses an answer and never records a band the grader did not produce. |
| M11 | A grader that fails or returns an invalid result never yields "correct". After the schema re-ask budget (ADR 0006 parameter 11) and the retry schedule, the answer stays ungraded, the learner is told feedback is delayed, and grading retries on a timer. |
| M12 | New model task slots for question writing and grading, configured per task through the gateway (ADR 0008), so either model can change without code changes. |
| M13 | Telemetry for question asked, answer received, graded (with band and format), review scheduled, review overflowed, and grading delayed. Never question or answer content. The taxonomy is owned by metrics-mode. |
| M14 | The fake gateway scripts question writing and grading, including invalid schemas, timeouts and each band, so the suite runs offline. |

### Should

| ID | Requirement |
| :---- | :---- |
| S1 | The learner can disagree with a grade. The disagreement is stored next to the grade as data for PRD section 8.2's grading quality check (85 percent agreement on 20 free text answers). It does not trigger a regrade. |
| S2 | Multiple choice options are shuffled, so the correct option's position carries no signal. |
| S3 | Promoted to Must in qa-mode on 2026-11-21, because the PRD section 8.2 gate is release blocking (QE-AC-12). A grading evaluation command that runs a hand-labelled set of answers through the real grader and reports agreement by band, so grader prompts can be tuned against PRD section 8.2 before a course depends on them. |
| S4 | "I don't know", or an empty answer, is graded wrong without a model call, with the reference explanation as feedback. |

S1, S2 and S4 are committed to the Phase 3 build (decided 2026-11-21). They
stay Should requirements, and QE-AC-13 to QE-AC-15 stay advisory: the Phase 2
rule classifies criteria by what they protect, not by whether the work is
committed.

### Could

| ID | Requirement |
| :---- | :---- |
| C1 | Weight format choice for reviews toward the format the learner does worst in. |
| C2 | Pre-write the next session's questions ahead of the check-in, to cut latency. |

### Won't (this phase)

Voice answers (Phase 5). Numeric scores. SM-2 or any ease-factor algorithm,
whose advantage over Leitner shows across months, not a two-week course.
Regrading on disagreement. Quizzes requested outside a session. Dropping
questions from skip-band sources, which is Phase 4's material verifier acting
on the source link stored by M4.

## 5. Non-Functional Requirements

- **Step budget:** question writing for one session and grading of one
  answer each fit inside a 120 second step.
- **Grader honesty over grader coverage:** an ungraded answer is acceptable,
  but a band the grader did not produce is not.
- **Determinism:** multiple choice grading is a pure function, unit-testable
  with no model.
- **Cost:** one model call to write a session's questions (open question 4)
  plus one per free text answer. Multiple choice costs nothing to grade.
- **Grounding:** every question can be traced to the stored text or lesson it
  was written from.

## 6. Inputs and Outputs

| Direction | Item | Source or destination |
| :---- | :---- | :---- |
| In | Topic, subtopics, learner level and goal | Postgres, course spine |
| In | Stored extract, truncation flag | Postgres, read list |
| In | Generated lesson when no reading exists | Session engine |
| In | Learner's answer | Session engine |
| In | Recalled misconceptions and preferences | Memory layer |
| Out | Questions with answer keys and rubrics | Postgres |
| Out | Band, score and feedback per answer | Postgres, and to the learner through the session engine |
| Out | Leitner box and next review date per topic | Postgres |
| Out | Misconceptions and explanations from grading | Memory layer |
| Out | Grading retry timers | Timer store |
| Out | Telemetry events | PostHog |

## 7. Success Criteria

1. A session's three questions are one of each format, and each records the
   read list item it was written from.
2. A topic with no reading yields three questions flagged as ungrounded.
3. Multiple choice grading accepts the letter, the lowercase letter and the
   option text, and makes zero model calls. Verified by call count.
4. Each band from a scripted grader stores the right score and feedback.
5. A grader that errors, times out, or returns an invalid schema twice leaves
   the answer stored and ungraded, schedules a retry, and never records
   "correct".
6. The Leitner rule over a scripted sequence (correct, correct, wrong,
   partial) produces the expected boxes and due dates.
7. With four topics due and a cap of two, two reviews are asked and two
   carry to the next session, oldest due first.
8. The weekly average is computed from stored scores alone.
9. The full suite passes offline with no keys.
10. A manual spot check of 20 free text grades agrees with the learner's own
    judgement in at least 17, per PRD section 8.2.

## 8. Failure Handling and Fallbacks

| Failure | Handling |
| :---- | :---- |
| Question writing fails after retries | The session continues with the questions that were written. If none were, the learner is told, and the session closes as completed with no quiz, rather than holding the course. |
| Grader fails or returns an invalid result | The answer is kept, the learner is told feedback is delayed, and grading retries on a timer (M11). |
| Multiple choice answer matches no option | Re-asked once, then graded wrong. |
| Extract is too short to write three questions from | Questions are written from the extract plus the lesson, and the shortfall is flagged on the question record. |
| Too many reviews due | Capped per session, and the overflow carries forward (M9). |
| Spend ceiling reached | Grading stops with the answer stored. The course pauses per ADR 0008. |

## 9. Non-Goals

Carried forward from PRD section 1. Also out of scope: voice answers, numeric
scoring, adaptive difficulty, and quizzes outside sessions.

## 10. Open Questions

1. **Review cap per session.** Recommendation: 2, so a session stays inside a
   short day. Owned by architecture-mode, and recorded with the other
   operational parameters in ADR 0006.
2. **Whether reviews count toward the weekly trend.** Recommendation: yes,
   all graded answers count, because a review is the clearest evidence of
   retention. Owned by metrics-mode.
3. **Rubric shape.** How many expected points per question, and what earns
   partial. Owned by architecture-mode.
4. **When questions are written.** At check-in, as one call for all three, or
   in advance (C2). Recommendation: one call at lesson time, which keeps the
   step count low and writes questions against the reading the learner has
   just seen. Owned by architecture-mode.
5. **A wrong answer on the topic's first session.** Whether it starts the
   topic in the first box like everything else, or adds a same-session
   follow-up. Recommendation: first box, so a wrong answer surfaces the next
   day as a review. Owned by architecture-mode.
6. **The review unit when a topic spans several sessions.** Session-engine
   open question 1 lets one topic run across several study days through its
   subtopics. That leaves open whether review boxes are per topic or per
   subtopic, and whether a topic enters review after its first session or
   its last. Recommendation: per topic, entering review when its last
   session completes, so a topic is not reviewed while it is still being
   taught. Decide together with session-engine open question 1 in
   architecture-mode.

## 11. Chosen Approach

Settled in architecture-mode on 2026-11-21. The quiz engine runs inside the
session machine of ADR 0011, so it has no ADR of its own; its numbers are in
the Phase 3 amendment to ADR 0006.

| Decision | Choice | ADR |
| :---- | :---- | :---- |
| Where it runs | As steps of the session machine. Question writing and each free-text grade are separate steps with a deadline. Grading is queued by the reply as a continuation, so a slow grader never holds the reply path. | 0011 |
| Question writing | One model call at lesson time writes all three questions, with answer keys and rubrics, against the stored extract. | 0006 param 32 |
| Rubric and bands | 2 to 4 expected points per free-text question. Partial means at least one point but not all. Bands score 1, 0.5 and 0. | 0006 param 32 |
| Reviews | Per topic, entering the first box when the topic's last session completes. Intervals 1, 2, 4 and 8 calendar days. At most 2 per session, overflow carried oldest first. | 0006 params 28 to 30 |
| Spend | Every call carries the course's run budget scope. | 0012 |
| Memory | Misconceptions and worked explanations come from fields in the grader's own schema, so extraction costs no extra call. | 0013 |

**Open questions.**

1. **Review cap. Closed as recommended**, 2 per session (parameter 28).
2. **Whether reviews count toward the weekly trend. Closed** in metrics-mode
   on 2026-11-21: every graded answer counts, and the trend is always
   reported with its new-question and review halves. See
   docs/metrics/quiz-engine_tracking_plan.md.
3. **Rubric shape. Closed**, parameter 32.
4. **When questions are written. Closed as recommended**, one call at lesson
   time.
5. **A wrong answer on the first session. Closed as recommended**: the topic
   starts in the first box like any other.
6. **The review unit. Closed as recommended**, parameter 30: per topic,
   entering review after the topic's last session. Reading is linked per
   topic in the schema, never per subtopic, which supports the choice.

## 12. QA

Defined in qa-mode on 2026-11-21, under the rules set out in the
session-engine plan's section 12. The quiz engine runs inside the session
machine, so its integration tests share that plan's fakes and fixtures.

**One requirement promoted.** S3, the grading evaluation command, is promoted
to Must. The user chose a release-blocking pre-release gate for PRD section
8.2's grading quality target (17 of 20 hand-labelled answers in agreement),
and that gate needs the command to exist.

### 12.1 Acceptance Criteria

| ID | Criterion | Pass condition |
| :---- | :---- | :---- |
| QE-AC-1 | Three formats per session | Each session's new questions are exactly one multiple choice, one explain it back and one applied |
| QE-AC-2 | Questions are written from what was verified | The question-writing prompt contains the topic's stored extract, and every question records the read list item it came from. With no reading, questions record the lesson as their source and are flagged ungrounded. Zero search calls |
| QE-AC-3 | A question exists before it is asked | No question message is queued without its question row, answer key and rubric committed in the same or an earlier transaction |
| QE-AC-4 | Multiple choice is graded by rule | "B", "b", "b)" and the option's text are accepted as B. Zero model calls, asserted by call count. An answer matching no option is re-asked once, then graded wrong |
| QE-AC-5 | Bands map to scores | A scripted grader returning each band stores 1, 0.5 or 0 with its feedback, format, topic, session, study day and course week |
| QE-AC-6 | A failing grader never yields "correct" | A grader that errors, times out, or returns an invalid schema twice leaves the answer stored and ungraded, schedules a retry timer, tells the learner feedback is delayed, and records no band |
| QE-AC-7 | An answer survives a crash in grading | With `crash_mid_step` armed in the grading step, the answer row exists after restart, is graded exactly once, and produces exactly one feedback message |
| QE-AC-8 | Leitner arithmetic is exact | For a scripted sequence of correct, correct, wrong and partial, the boxes are 2, 3, 1 and 1 with due dates 2, 4, 1 and 1 calendar days after each answer. A topic enters the first box only when its last session completes |
| QE-AC-9 | Reviews ride on sessions under a cap | With four topics due and a cap of 2, two reviews follow the day's three questions and two carry forward, oldest due first. Each review is newly written from its topic's stored source, in a format different from that topic's previous review when one exists |
| QE-AC-10 | The weekly average is a query | The weekly average is computed from stored scores alone, with zero model calls, and recomputing it gives the same value |
| QE-AC-11 | Task slots are configurable | Question writing and grading have their own task slots. An override names a model per slot, and an unknown slot name refuses startup |
| QE-AC-12 | The grader agrees with a human | The evaluation command run against the real grader on 20 hand-labelled free-text answers agrees on the band for at least 17. Release blocking and manual |
| QE-AC-13 | A non-answer costs nothing | "I don't know" and an empty answer are graded wrong with the reference explanation and zero model calls. Advisory |
| QE-AC-14 | Disagreement is recorded | A learner's disagreement with a grade is stored next to it and triggers no regrade. Advisory |
| QE-AC-15 | The correct option moves | Across 30 generated multiple choice questions, the correct option is not always in the same position. Advisory |

### 12.2 Evaluation Criteria

- **QE-AC-1 to QE-AC-12 are release blocking.** QE-AC-13 to QE-AC-15 are
  advisory.
- QE-AC-2 and QE-AC-6 protect the two promises this feature makes: questions
  come from verified text (PRD section 5.2), and a grade is never invented. A
  regression in either fails silently, which is why both are asserted
  mechanically rather than by reading output.
- QE-AC-4 and QE-AC-13 are asserted by call count, not cost, because a cost
  assertion passes against a fake that charges nothing.
- QE-AC-12 proves the grader prompt, not the code. It is the only criterion
  here that a passing suite says nothing about.
- **The hand-labelled set** is 20 free-text answers across both free-text
  formats and at least three topics: 7 correct, 7 partial and 6 wrong by the
  labeller's judgement, written before the grader is run. It is checked into
  the repository as test data, so the gate can be rerun after any prompt
  change.

### 12.3 Automated Test Cases

**Unit, fast, no I/O**

1. QE-AC-4: multiple choice matching over a table of answer spellings, including near misses that must not match
2. QE-AC-8: Leitner transitions and due dates over scripted sequences, including partial in the first box
3. QE-AC-9: review selection, cap and overflow ordering, and format rotation
4. QE-AC-10: weekly averaging across week boundaries and with reviews included
5. QE-AC-13: non-answer detection

**Integration, fakes plus Postgres**

6. QE-AC-1, QE-AC-2, QE-AC-3: one session's question writing against a topic with reading and one without, inspecting the captured prompt and the rows
7. QE-AC-5: each band from the scripted grader
8. QE-AC-6: grader error, timeout and a double invalid schema
9. QE-AC-7: `crash_mid_step` in the grading step
10. QE-AC-9: a course where four topics fall due together

**Contract**

11. The question-writing and grading schemas parse from recorded real responses, and a missing band or rubric field fails loudly

**Manual**

12. QE-AC-12: the evaluation command over the hand-labelled set, in manual test 17

### 12.4 Edge Cases to Handle

| Edge case | Required behaviour |
| :---- | :---- |
| An extract too short for three questions | Questions are written from the extract plus the lesson, with the shortfall flagged on the rows |
| The grader returns a band with empty feedback | Treated as an invalid result, re-asked once, then ungraded |
| A multiple choice answer that names two options | Matches no option. Re-asked once |
| An answer in a different language from the question | Graded on content. Not an error |
| An answer that is itself a question ("is it B?") | Graded as an answer, because a quiz question is open. The feedback can answer it |
| A topic whose only reading is truncated | Questions come from the stored text only, with the truncation passed to the prompt |
| Question writing fails entirely | The session closes as completed with no quiz, and the learner is told, rather than holding the course |
| A review falls due for a topic that was skipped | Reviewed like any other topic. A skipped topic still enters the first box after its last session |
