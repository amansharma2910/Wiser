# Quiz Engine

Plan: docs/plans/implementation_plan_quiz-engine_1.md (v1, approved). It runs
inside the session machine of ADR 0011 and has no ADR of its own; its numbers
are ADR 0006 parameters 28 to 32. Built 2026-11-21, unshipped.

## What It Does

Each session gets three new questions on its topic, one per format (multiple
choice, explain it back, applied), written in one call from the topic's
stored extract, plus one review question for each topic due under the
Leitner schedule. Multiple choice is graded by rule. Free text is graded by
the model against a rubric of 2 to 4 points into three bands (correct,
partial, wrong), scored 1, 0.5 and 0. A topic enters review when its last
session completes; correct moves it up a box, wrong returns it to the first,
partial keeps it; intervals are 1, 2, 4 and 8 days, and at most two reviews
ride on a session, overflow carried oldest first. From Phase 4 an approved
re-plan raises that cap to 3 for the rest of the course and returns weak
topics to the first box (docs/features/weekly-replan_doc.md).

## Status Against the Plan

| Group | Count | Implemented |
| :---- | :---- | :---- |
| Must (M1 to M14, with S3 promoted) | 15 | 15 |
| Should (S1, S2, S4) | 3 | 3: `/dispute`, shuffled options, "I don't know" graded without a call |
| Acceptance criteria QE-AC-1 to 15 | 15 | 13 automated. QE-AC-12 (the 17 of 20 gate) needs the real grader and a human-confirmed label set; QE-AC-10 (cost) is read from the ledger in manual test 18 |

## Implementation Detail

- **Writing.** `SessionEngine._step_questions` sends the topic's extract and
  each due review topic's extract in one `quiz_questions` call. `_validated`
  checks what the schema cannot: one question per format in order, 3 to 5
  options and a valid key for multiple choice, 2 to 4 rubric points for free
  text. A set that breaks a rule fails the step and is retried, never stored.
  Multiple choice options are shuffled, seeded from the question text, so a
  retried step shuffles the same way. Each question stores the read list
  item it was written from (M4).
- **Grading.** Multiple choice accepts the letter in either case or the
  option's text; an unreadable answer is asked again once, then graded wrong
  by rule. A spoken answer (Phase 5) is normalised first ("option B", "bee");
  one that still names no single option is asked again without using the
  re-ask, and is never graded wrong for it. An empty or "I don't know" answer is graded wrong by rule with the
  reference explanation. Free text queues a grading continuation; the grader
  returns the band, feedback and an optional misconception. A band lands only
  once, from the grader (QE-AC-6). Each grade stores its study day and study
  week (M7).
- **Reviews.** `review_state` holds the box, due date, last band and last
  format per topic. A review uses explain it back or applied, alternating
  from the previous review's format (M9).
- **Disputes.** `/dispute` marks the latest grade disputed; it triggers no
  regrade.
- **Evaluation.** `wiser grade-eval` runs `backend/evals/grading_set.json`
  (20 answers, 7 correct, 7 partial, 6 wrong, three topics) through the real
  grader and exits non-zero below 17 of 20. Since Phase 5 the set also holds
  ten items tagged `spoken`, run alone by `wiser grade-eval --spoken` against
  a gate of 8 of 10 (voice-answers M15).

## Key Files and Entry Points

| File | What it holds |
| :---- | :---- |
| `backend/src/wiser/session/service.py` | `_step_questions`, `_answer`, `_step_grading`, `_record_grade`, `_update_review`, `_validated`, `_shuffled` |
| `backend/src/wiser/session/state.py` | `grade_choice`, `next_box`, `review_due`, `due_reviews`, `is_non_answer` |
| `backend/src/wiser/session/schemas.py` | `QuestionSet`, `WrittenQuestion`, `GradeResult` |
| `backend/src/wiser/session/prompts.py` | `QUESTIONS_SYSTEM`, `GRADING_SYSTEM` |
| `backend/src/wiser/cli_learning.py` | `grade-eval` |
| `backend/evals/grading_set.json` | The labelled set |

## Interfaces and Contracts

Task slots `quiz_questions` and `quiz_grading`, configurable through
`WISER_MODEL_OVERRIDES`. Domain ops `SAVE_QUESTIONS`, `MARK_QUESTION_ASKED`,
`SAVE_ANSWER`, `SAVE_GRADE`, `DISPUTE_GRADE` and `SAVE_REVIEW_STATE`, each
keyed so a retried step writes once. Telemetry: the six events in
docs/metrics/quiz-engine_tracking_plan.md.

## Deviations From the Plan

1. **A retired topic is stored as box 4 with no due date**, rather than a
   fifth box; the check constraint allows boxes 1 to 4 and a null due date
   means no further review.

## Pointers for Developers

- `backend/tests/support/sessions.py` has `question_set`, `script_questions`
  and `script_grade` for scripting the fake model.
- `correct_letter(db)` returns the shuffled position of the right option.

## Open Obligations

- **The grading set's labels are drafts.** Manual test 17 asks a person to
  confirm or correct every label before the gate is trusted, and never to
  change a label to make the number pass.
- QE-AC-12, the release-blocking gate, run against the real grader.
