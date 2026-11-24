---
type: tracking_plan
feature: quiz-engine
status: draft
review_due: null
linear_issue: null
created: 2026-11-21
updated: 2026-11-25
---

# Tracking Plan: Quiz Engine

## 1. Objective Anchor

The plan's stated objective is that the learner's understanding rises across
the course, as shown by graded quiz results. This is business goal 2, with the
target PRD decision 5 set: **a positive week-one to final-week trend in the
rolling quiz average**, softened from the PRD's proposed 15 points on
2026-11-17.

The trend is only as honest as the grades behind it, so this plan measures the
grader as closely as the learner.

Two things were rejected as vanity. **Questions asked** counts what Wiser
does. **Percentage correct overall** without a time dimension says nothing
about whether understanding rose.

## 2. North Star

**Quiz score trend**: the final study week's average score minus week one's
average score, per course.

| Term | Definition |
| :---- | :---- |
| Score | 1, 0.5 or 0 per graded answer, from the band (ADR 0006 parameter 32) |
| Study week | A block of consecutive sessions equal to the course's active days per week: 7 sessions at 7 days a week, 5 at 5. Decided in metrics-mode on 2026-11-21, so that every week holds the same number of sessions however the calendar slid |
| Week one, final week | The first and last blocks. A short final block is used as it is |
| Answers counted | Every graded answer, new questions and reviews alike. Decided in metrics-mode on 2026-11-21 |

Target: **greater than zero.**

**Always reported with its two halves**: the trend over new-question answers
only, and over review answers only. Later topics are usually harder, so the
new-question half can fall while understanding rises. The review half is the
retention signal. A positive headline driven only by easier late topics, or a
negative one driven only by harder ones, is visible in the split.

A course shorter than two study weeks has no trend. The review records it as
not computable rather than forcing a number. The compressed three-day course
in manual test 18 is such a course.

## 3. Leading Indicators

| Indicator | Traces to | Target | Why it leads |
| :---- | :---- | :---- | :---- |
| Review recovery rate | Retention | At least 60% of reviews that follow a wrong answer are answered correct or partial | The spaced repetition loop working, visible before the week-two average exists |
| Grader dispute rate | Grading quality, PRD section 8.2 | Under 15% of free-text grades disputed (S1, committed to the Phase 3 build on 2026-11-21) | The live counterpart to the pre-release gate in QE-AC-12 |
| Review overflow | QE-AC-9, the cap of 2 | Zero sessions carrying more than 2 overflowed reviews | A growing backlog means the cap is too low or too many topics are failing at once |
| Grading latency | SE-AC-25 | 90th percentile under 30 seconds | Slow feedback breaks the stepwise flow, and the learner leaves mid-session |

## 4. Guardrails

| Guardrail | Value | Source |
| :---- | :---- | :---- |
| A band recorded that the grader did not produce | **Zero** | QE-AC-6 |
| Questions written without the stored extract when one exists | **Zero** | QE-AC-2, PRD section 5.2 |
| Model calls to grade multiple choice | **Zero** | QE-AC-4 |
| Answers lost to a grading failure | **Zero** | QE-AC-7 |
| Pre-release grader agreement | **At least 17 of 20** | QE-AC-12. Re-run after any grading prompt change |

## 5. Event Taxonomy

Six events. **No property carries a question, an answer, a rubric or
feedback text.**

| Event | Properties | Fires at |
| :---- | :---- | :---- |
| `question_asked` | `course_id`, `session_index`, `topic_position`, `format`, `is_review`, `grounded` | When the question is queued |
| `answer_received` | `course_id`, `session_index`, `format`, `is_review`, `messages_joined`, `modality` (`typed` or `spoken`, added 2026-11-25 for voice-answers; `spoken` when any joined message was a voice note) | When the answer is stored, before grading. `messages_joined` counts texts joined from one batch (SE-AC-13) |
| `answer_graded` | `course_id`, `session_index`, `topic_position`, `format`, `is_review`, `band`, `score`, `study_week`, `via` (`rule` or `model`), `grading_latency_s`, `modality` (added 2026-11-25, as on `answer_received`) | In the commit that stores the band. The north star and both halves are computed from this event |
| `grading_delayed` | `course_id`, `format`, `attempt`, `error_class` | When grading fails and a retry timer is set (QE-AC-6) |
| `review_scheduled` | `course_id`, `topic_position`, `box`, `interval_days` | When a topic's box changes |
| `grade_disputed` | `course_id`, `format`, `band` | When the learner disputes a grade (S1, committed 2026-11-21) |

`review_overflowed` was considered and dropped: overflow is computable from
`review_scheduled` and `question_asked`, and an event whose only consumer is a
leading indicator that can be derived is not worth a line.

## 6. Unit Economics

| Measure | Definition | Target | Ceiling |
| :---- | :---- | :---- | :---- |
| Cost per graded free-text answer | Spend on the grading call | About **0.017 USD** | Counts toward the run ceiling |
| Cost of question writing per session | Spend on the question-writing call | About **0.026 USD** | Counts toward the run ceiling |
| Cost of reviews per session | Spend on review writing and grading | About **0.045 USD** at the cap of 2 | Counts toward the run ceiling |
| Grader evaluation run | Spend on one `wiser grade-eval` pass | Under **0.50 USD** | None. Run on demand |

## 7. Review Checkpoint

Shared with the session engine: **seven days after the first course's
approved end date, or 45 days after ship, whichever is first.**

The review answers:

1. Is the trend positive? What are the new-question and review halves?
2. Did any review recover from a wrong answer, and at what rate?
3. Does a spot check of 20 graded free-text answers from the real course
   agree with the learner's judgement in at least 17, as the pre-release gate
   did?
4. Did any guardrail fire?

## 8. Instrumentation Gate

The same PostHog gate as every earlier plan. Every score, band, format and
study week is in Postgres, so the trend is computable without PostHog.
