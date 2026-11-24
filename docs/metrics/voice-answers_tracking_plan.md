---
type: tracking_plan
feature: voice-answers
status: draft
review_due: null
linear_issue: null
created: 2026-11-25
updated: 2026-11-25
---

# Tracking Plan: Voice Answers

Every choice in this plan is a metrics-mode recommendation, accepted by the
user on 2026-11-25 under a standing delegation ("go ahead with your
recommendations"). Each is open to revision at the review checkpoint.

## 1. Objective Anchor

docs/plans/implementation_plan_voice-answers_1.md protects **course
completion** by lowering the effort of answering: explain-it-back and applied
answers are the longest replies in a session, and voice removes the typing.
Transcription and grading quality are release gates (VA-AC-17, VA-AC-18);
this plan measures whether voice actually saves effort in use.

Rejected as vanity: **voice notes per course**, which counts use, not
benefit; **mean transcription confidence**, which describes the vendor, not
the learner's outcome. Both are visible in the events and neither is a
target.

## 2. North Star

**Voice answer success rate:**

> voice messages sent while a quiz question is open that end in a graded
> answer with no typed follow-up for that question, divided by all voice
> messages sent while a quiz question is open

| Term | Definition |
| :---- | :---- |
| Voice message at a question | A `voice_received` event with `expected` = `quiz_answer` |
| Success | An `answer_graded` event with `modality` = `spoken` for that question, and no `answer_received` with `modality` = `typed` for the same question afterwards |
| Failure | Any `voice_rejected` or `voice_failed` for that message, or a typed answer to the same question after the voice note |

Target: **at least 80 percent**, provisional. Below that, voice costs the
learner more effort than it saves, because each failure is a voice note and
then typing.

Reported alongside: the share of free-text answers given by voice (adoption),
and the split of failures by reason.

## 3. Leading Indicators

| Indicator | Traces to | Target | Why it leads |
| :---- | :---- | :---- | :---- |
| Low-confidence rate | Success | Under 15% of transcribed notes | The threshold's real-world rejection rate. High means parameter 49 is too strict for the learner's voice and room |
| Correction-after-echo rate | Success | Under 10% | A typed correction within 2 minutes of a spoken answer to the same question. The best available signal that the echo showed a mishearing the confidence missed |
| Confirmation refusals | Effort | Tracked | `voice_refused` per course. Frequent refusals mean the learner expects voice to work for approvals, a copy or design question |
| Spoken answer band mix | Quiz trend | Within 10 points of typed answers' share of `correct` | A grader that treats spoken style (fillers, restarts) more harshly than typed text would show here before the score trend moves |

## 4. Guardrails

| Guardrail | Value | Source |
| :---- | :---- | :---- |
| Approvals, confirmations or cancellations caused by a voice message | **Zero**, checked in Postgres: no approval, end, verify or pending-request change whose triggering event has kind `voice` | VA-AC-4, VA-AC-5 |
| Transcript or audio in a telemetry property, log line or column other than `events.transcript` | **Zero** | VA-AC-15 |
| Courses paused by a voice call | **Zero** | VA-AC-12 |
| Spoken-answer grading agreement at review | **At least 8 of 10** on the spoken items, with field disagreements added | VA-AC-18 |
| Runs exceeding the step budget because of voice | **Zero** | VA-AC-10 |

## 5. Event Taxonomy

Five new events and one new property. **No property carries a transcript,
audio, a file id or message text.** Confidence is rounded to two decimals.

| Event | Properties | Fires at |
| :---- | :---- | :---- |
| `voice_received` | `course_id` (nullable), `duration_s`, `expected` (`quiz_answer`, `intake`, `free_form`, `confirmation`, `none`) | At the start of the voice stage, for each voice event |
| `voice_transcribed` | `course_id`, `duration_s`, `confidence`, `latency_ms`, `attempts` | After a successful vendor call, before the confidence gate |
| `voice_rejected` | `course_id`, `reason` (`low_confidence`, `empty`, `ambiguous_choice`, `too_long`, `no_course`, `ceiling`, `run_budget`, `file_unavailable`, `disabled`), `duration_s` | When the stage replies instead of routing |
| `voice_refused` | `course_id`, `state` (`syllabus_approval`, `length_choice`, `verify_pending`, `end_course`) | When the typed-reply guard stops a voice message |
| `voice_failed` | `course_id`, `error_class`, `attempts` | When the vendor call fails after its retry |
| `answer_received`, `answer_graded` | gain `modality` (`typed` or `spoken`) | Existing quiz-engine events, amended in that plan on 2026-11-25 |

Transcription spend is counted from `model_call_completed` on the
`transcribe` slot.

## 6. Unit Economics

| Measure | Definition | Target | Ceiling |
| :---- | :---- | :---- | :---- |
| Cost per voice answer | `transcribe` spend per transcribed note | About **0.003 USD** for a 60 second note (0.20 USD per audio hour) | 0.01 USD, from the 180 second cap (parameter 50) |
| Voice cost per course | `transcribe` spend per course | Under **0.15 USD** if every free-text answer in a 14-session course is spoken | Counts toward the 3 USD run ceiling (ADR 0012) |
| Grading cost per spoken answer | Gateway spend on grading | The same as a typed answer | Unchanged |
| Transcription latency | `latency_ms` on `voice_transcribed` | p95 under 10 seconds | 30 seconds (parameter 52) |

## 7. Review Checkpoint

**Shared by the three Phase 5 plans: seven days after the first approved end
date of the first course run with Phase 5, or 45 days after ship, whichever
is first.** release-mode sets `review_due` at ship time.

The review answers:

1. What was the voice answer success rate, and what were the failures?
2. Did the threshold hold in daily use, or should parameter 49 move?
3. Did corrections after the echo reveal mishearings the confidence missed?
4. Did any guardrail fire?

## 8. Instrumentation Gate

Held at `draft` on the shared PostHog gate, like every tracking plan before
it. The transcript columns on `events`, `quiz_answers`, the spend ledger and
the run log let every number above be computed from Postgres in the
meantime.
