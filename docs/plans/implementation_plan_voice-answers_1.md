---
type: implementation_plan
feature: voice-answers
version: 1
status: approved
unplanned: false
linear_issue: null
created: 2026-11-25
updated: 2026-11-25
---

# Implementation Plan: Voice Answers

**Version 1.** Phase 5 of Wiser, per PRD section 9.3 and roadmap milestone M5.
The first of three Phase 5 plans, in PRD order: voice-answers, then
docs/plans/implementation_plan_dashboard_1.md, then
docs/plans/implementation_plan_search-fallback_1.md. It closes the voice
half of event-backbone S1, which has persisted every voice message's
`file_id` since Phase 1 and replied that voice is not supported yet.

## 1. Problem Statement

PRD section 8.1 requires all four quiz formats to work end to end, including
voice note answers. Today a Telegram voice message is stored with its
`file_id` (event-backbone S1) and answered with a fixed "not supported yet"
note (`worker/handler.py`, `VOICE_NOTE`). Nothing transcribes it, so a learner
who would rather talk through an explain-it-back answer than type it has no
way to do so, and the fourth format in PRD section 5.3 does not exist.

## 2. Business Objective and End Goal

**Objective:** protect course completion (at least 70 percent of planned
sessions completed by the approved end date) by lowering the effort of
answering. Explain-it-back and applied answers are the longest replies in a
session, and typing them on a phone is the friction voice removes.

**End goal:** a voice message is treated exactly as if its transcript had been
typed, wherever typed text is accepted, with a clear request to repeat or type
when the transcript cannot be trusted.

## 3. Users and UX

One learner, over Telegram.

1. **Answering by voice.** The learner records a voice message in reply to a
   quiz question, a free-form question, or an intake question.
2. **Echo.** Wiser first sends a short message quoting what it heard, so a
   mishearing is visible: "Heard: '...'". Grading or the normal reply follows.
3. **Low confidence.** If the transcript cannot be trusted, Wiser says it did
   not catch that and asks the learner to repeat or type the answer (PRD
   section 5.2). Nothing is graded and no state changes.
4. **Confirmations.** Approvals and pending confirmations (syllabus approval,
   the narrow-or-split choice, `/endcourse`, verification "yes",
   alternatives choice, re-plan approval) are never taken from a voice
   message. While one of the short confirmations is open, Wiser asks the
   learner to type the reply. A pending re-plan does not block voice answers;
   a spoken reply simply never counts as approving it.
5. **No course yet.** A voice message with no course and no setup in
   progress gets a reply asking the learner to type to start a course.
6. **Voice unavailable.** With no ElevenLabs key configured, voice keeps a
   plain reply asking the learner to type, as today.

## 4. Functional Requirements

### Must

| ID | Requirement |
| :---- | :---- |
| M1 | **Transcribe in the worker.** A voice event is transcribed during the worker run, never on the webhook or polling path, which stays validate, deduplicate, persist, return (event-backbone contract, `api/app.py`). |
| M2 | **Fetch the audio.** The audio is downloaded from Telegram by `file_id` through the channel adapter. No Telegram type crosses into the processing core. A stale or expired `file_id` (event-backbone 4, edge case table) is a handled failure: Wiser asks the learner to send it again. |
| M3 | **Speech to text adapter.** A hand-rolled `httpx` adapter for ElevenLabs speech to text (`POST /v1/speech-to-text`, `xi-api-key` header, multipart upload of the Telegram OGG/Opus file as received, model `scribe_v3`, `language_code` fixed from configuration with English as the default) behind a `Protocol` with an error taxonomy (transient, auth, rejected) and a fake in `src/`, following the channel, search and calendar adapter idiom. No ElevenLabs type crosses the boundary, enforced by an import-linter contract. |
| M4 | **Transcript as text.** A trusted transcript is routed through the same path as a typed message of the same content: quiz answers, free-form questions, and intake answers. The router does not branch on modality beyond M5 and M6. |
| M5 | **Low-confidence gate.** Confidence is the exponential of the mean `logprob` over the response's `words` entries of type `word` (the vendor documents `logprob` in the range minus infinity to 0, higher meaning more confident). A transcript below the configured threshold, or with no words, is not routed. Wiser asks the learner to repeat or type (PRD section 5.2). The threshold starts at 0.5 and is calibrated with S2 against real recordings before release. |
| M6 | **No state-changing confirmations by voice.** A voice message that arrives while an approval or pending confirmation is the expected reply (syllabus approval, the narrow-or-split length choice, a verifier pending request or `/endcourse` confirmation still inside its window) is not applied, whatever the transcript says, and is checked before routing so it cannot clear that state either. Wiser asks for a typed reply. A lapsed request does not block voice. A pending re-plan proposal does not block voice either, but a spoken reply is never classified as approving it. Slash commands are not recognised from transcripts. This follows the pending-request pattern (ADR 0011) so a misheard word cannot change course state. |
| M7 | **Grading.** Multiple choice answers given by voice are graded by rule on the transcript; a transcript that does not resolve to exactly one option letter or option text is treated as low confidence (M5). Explain-it-back and applied answers given by voice are graded by the model against the same rubric and source material as typed answers (PRD section 5.3). |
| M8 | **Echo.** Every routed voice message is answered first by a short echo message quoting the transcript it acted on, truncated to a configured length, then by the normal reply. |
| M9 | **Stored record.** The transcript, its confidence, the vendor, and the audio duration are stored with the event. The audio itself is never stored. |
| M10 | **Duration cap.** Voice messages longer than a configured maximum are not transcribed. Wiser asks for a shorter answer or a typed one. |
| M11 | **Spend.** Every transcription's cost, the returned `audio_duration_secs` times a configured rate (0.20 USD per audio hour for batch Scribe at the time of writing), is recorded in the same spend ledger as OpenRouter calls, under the budget scope in force, and counts against that scope's ceiling: the 2 USD planning ceiling during intake (ADR 0008) and the 3 USD run ceiling during a course (ADR 0012). The ceiling is checked before the call, estimated from the Telegram-reported duration. At the ceiling, voice replies "please type"; the voice call itself never pauses the course, though its spend counts toward a later run-scope pause like any model call. |
| M12 | **Optional dependency.** With no ElevenLabs key, the system starts, logs a warning once, and voice messages get the "please type" reply. Voice is never a reason to refuse startup. |
| M13 | **Telemetry.** Voice received, transcribed, rejected for low confidence, rejected for duration, refused for a confirmation, and failed. Duration and confidence only, never transcript or audio content. Taxonomy owned by metrics-mode. |
| M14 | **Fakes.** The whole flow runs against the fake channel adapter and the fake speech to text adapter, with scripted transcripts and confidences, and no network calls. |
| M15 | **Voice grading eval.** Ten labelled spoken-style transcripts (fillers, self-corrections, run-on sentences) added to the existing grading set, tagged `spoken`, and run alone by `wiser grade-eval --spoken`, with a gate of 8 of 10 (QA, 2026-11-25, the Phase 4 small-sample deviation from PRD section 8.2's 85 percent). |
| M16 | **Calibration command.** `wiser voice-eval <directory>` runs a folder of labelled real recordings through the real adapter and reports accept or reject per file against parameter 49, with a summary. It is the release gate for the threshold (QA, 2026-11-25), as `grade-eval` is for grading. |

### Should

| ID | Requirement |
| :---- | :---- |
| S1 | Several voice messages in one batch (PRD section 5.1 batching) are transcribed in arrival order and each is routed in place, so the session engine's existing join at grading combines consecutive spoken and typed answers exactly as it combines typed ones. |
| S2 | A CLI command that transcribes a local audio file through the real adapter, for checking confidence values against real recordings before setting the threshold. |

### Could

| ID | Requirement |
| :---- | :---- |
| C1 | Keep the transcript language configurable for a learner who studies in a language other than English. |

### Won't (this phase)

Spoken replies from Wiser (text to speech). Storing audio. Voice approvals or
commands. Transcribing voice messages received before Phase 5, which were
already answered with the not-supported note. Video notes and audio files sent as documents. Live or streaming
transcription.

## 5. Non-Functional Requirements

- **Latency:** a transcribed answer is graded within the same run step budget
  as a typed one (ADR 0006 step budget). Transcription has its own configured
  timeout.
- **Cost:** one transcription per voice message, capped by duration (M10).
  Counted against the course budget (M11).
- **Async:** all I/O is async `httpx` (ADR 0002). No vendor SDK.
- **Privacy:** audio passes through Telegram and ElevenLabs only, both already
  listed in PRD section 7.1. Wiser holds it in memory for the call and
  discards it. ElevenLabs keeps audio and transcripts by default on
  non-Enterprise plans (zero retention is Enterprise only). Accepted by the
  user on 2026-11-25 as low-sensitivity learning content, to be recorded in
  PRD section 7.1.
- **Quiet hours:** replies to voice messages are replies to the learner's own
  message and fall under the ADR 0014 exemption like any other reply.
- **Secrets:** the ElevenLabs key lives in the environment only and never in
  logs, prompts or memory files.

## 6. Inputs and Outputs

**Inputs:** a persisted voice event with its `file_id` and duration, the
audio bytes from Telegram, and the session state that says what reply is
expected.

**Outputs:** a transcript with confidence stored on the event, a routed
text-equivalent message, an echo message, a grade or normal reply, a
request to repeat or type when the transcript is not trusted, a spend record,
and telemetry events.

## 7. Success Criteria

1. A voice answer to an explain-it-back question is transcribed, graded
   against the rubric, and the reply shows what was heard.
2. A voice answer to a multiple choice question that names one option is
   graded by rule; one that names none or two is treated as low confidence.
3. A low-confidence or empty transcript produces a request to repeat or type,
   and no grade.
4. A voice "yes" to a pending syllabus approval does not approve it.
5. A stale `file_id` produces a request to resend, not an error or silence.
6. Every transcription appears in the spend record for the course.
7. With no ElevenLabs key, the system runs and voice gets the "please type"
   reply.
8. Grading agreement on the spoken eval items is at least 8 of 10, and the
   threshold passes calibration on real recordings (M16).

## 8. Failure Handling and Fallbacks

| Failure | Behaviour |
| :---- | :---- |
| `file_id` expired or download fails | Wiser asks the learner to send the voice message again. The event is marked handled. |
| ElevenLabs timeout or transient error | One retry within the run's voice budget (ADR 0006 parameter 59). On exhaustion, Wiser says it could not transcribe and asks the learner to type. No state change. |
| Several voice messages exceed the run's voice budget | Those not started get a reply asking the learner to send again or type. |
| ElevenLabs auth failure | Alert through the ADR 0003 path once, and treat voice as unavailable (M12 reply) until the key is fixed. |
| Low confidence or empty transcript | Request to repeat or type (M5). |
| Message over the duration cap | Request for a shorter or typed answer (M10). No vendor call. |
| Spend ceiling reached | Voice is unavailable for that course until the ceiling is raised; Wiser asks the learner to type. The course is not paused by voice alone. |
| Crash after transcription, before commit | The run retries and transcribes again. Spend is recorded per vendor call outside the run transaction, as for every model call (ADR 0008 amendment), so both charges appear, which is the true vendor cost. |

## 9. Non-Goals

Carried forward from PRD section 1: multiple users, more than one course at a
time, payments, long-running subjects, a native mobile app, and any component
from TheAgentic library. Also out of scope: text to speech, audio storage,
voice approvals or commands, and any change to grading rubrics beyond adding
spoken-style eval items.

## 10. Open Questions

None open. Resolved on 2026-11-25:

1. **Scope.** A transcript is accepted wherever typed text is, except
   approvals and pending confirmations, which stay typed only (user).
2. **Confidence signal.** The exponential of the mean word `logprob`, from
   the vendor's documented response (M5). `language_probability` is not used
   while the language is fixed.
3. **Spend.** The same ledger and the ceilings of the scope in force (user,
   M11; corrected in architecture-mode to name both scopes).
4. **Model and language.** `scribe_v3`, the vendor's recommended model for
   recorded audio; language fixed by configuration, English by default (M3).
5. **Parameter values.** Confidence threshold 0.5 (calibrated before
   release), duration cap 180 seconds, echo length 200 characters, cost rate
   0.20 USD per audio hour. All configured, recorded as ADR 0006 parameters
   by architecture-mode.
6. **Batch joining.** Each routed in place; the existing join at grading
   combines them (S1, corrected in architecture-mode).
7. **Vendor retention.** ElevenLabs default retention accepted, noted in
   PRD section 7.1 (user).
8. **Build order.** PRD order: voice-answers, dashboard, search-fallback
   (user).
9. **Optional dependency.** Voice is optional; the system starts without the
   key (user, M12).
10. **Audio storage.** Wiser never stores audio (user, M9).
11. **Echo.** Every routed voice message gets an echo of the transcript
    (user, M8; a separate message, per architecture-mode).

## 11. Chosen Approach

Decided in architecture-mode on 2026-11-25. ADR 0021, with ADR 0006 Part 6.

- **Entry point.** A pre-routing voice stage in the worker's handler, in the
  same run (user's pick over a second run through an internal event). It
  checks duration, then the typed-reply guard, then the scope ceiling,
  downloads through a new `ChannelAdapter.download_voice`, transcribes,
  records spend, stores the transcript, gates on confidence, sends the echo,
  and routes a copy of the event with the transcript as its text.
- **Guard.** One `expects_typed_reply` check over the five confirmation
  states, before any owner sees the event.
- **Adapter.** `wiser.speech` with an ElevenLabs implementation on `httpx`
  (`scribe_v3`, fixed language), a fake, and an import fence.
- **Multiple choice.** A spoken-letter normaliser before the existing reader;
  anything still ambiguous is low confidence, not a wrong answer.
- **Spend.** Task slot `transcribe`, one `model_calls` row per call, cost from
  duration times parameter 53.
- **Migration 0006.** `events` gains `transcript`, `transcript_confidence`,
  `transcript_vendor` and `voice_duration_secs`.

## 12. QA

Defined in qa-mode on 2026-11-25. Test strategy as in Phases 3 and 4: the
fake gateway, calendar, memory, channel and search adapters, plus a fake
speech to text adapter with scripted transcripts, confidences and failures,
Postgres, a temporary course directory and the injectable clock. The suite
runs offline with no keys.

**Decisions from this mode's confirmation round (user, 2026-11-25).** The
release rule carries over from Phases 2 to 4: correctness, exactly-once
delivery, quiet hours, spend, privacy and fallbacks block release, and copy
quality is advisory. Dashboard security is added as blocking. Voice ships
only after two gates against real recordings: threshold calibration and
spoken-answer grading. The edge case of voice against an open confirmation
was not promoted, so the lapsed-request nuance is advisory; the core rule
that voice never applies or clears a confirmation stays blocking.

**Signed off by the user later the same day**, after a review of the
criteria: the settings row wins once it exists and the environment only seeds
it (ADR 0022 decision 1); M15 (spoken items in the existing grading set, gate
8 of 10) and M16 (`wiser voice-eval`) as Musts; a 70 percent sourced-topic
bar for a real Exa outage and one `search provider call` log line per
provider call (search-fallback SF-AC-4, SF-AC-15); Supabase and Composio
optional at startup (P5-AC-5); and the `wiser next-slots --record-fixture`
test aid (dashboard DA-AC-19).

**Test aids this plan adds.** `wiser transcribe <file>` (plan S2) prints
the transcript, confidence and duration for one local recording.
`wiser voice-eval <directory>` runs a labelled folder of recordings through
the real adapter and prints accept or reject against parameter 49 per file
with a summary. The recordings are personal audio and stay outside the
repository; only `backend/evals/voice_set_labels.json` (file name to `clear`
or `muddled`) is checked in. `wiser grade-eval --spoken` runs the ten items tagged `spoken` in
`backend/evals/grading_set.json` through the grader (M15).

**This section also holds the shared Phase 5 criteria** (P5-AC), which the
dashboard and search-fallback QA sections cite rather than repeat.

### 12.1 Acceptance Criteria

| ID | Criterion | Pass condition |
| :---- | :---- | :---- |
| VA-AC-1 | A spoken free-text answer is graded | A voice reply to an open explain-it-back or applied question produces, in order, an echo message quoting the transcript (truncated to parameter 51) and the normal grade, graded against the same rubric as typed text. The event row holds `transcript`, `transcript_confidence`, `transcript_vendor` and `voice_duration_secs` |
| VA-AC-2 | A spoken letter is read as a letter | For an open multiple choice question, transcripts "B", "b.", "option B", "bee" and "It's B." are each graded by rule as B. "B or C" and "I am not sure" produce the repeat-or-type reply, no answer row, and no use of the existing re-ask |
| VA-AC-3 | Untrusted transcripts change nothing | A transcript below parameter 49, or with no words, produces the repeat-or-type reply and no echo, no answer row, no owner state change and no grade |
| VA-AC-4 | Voice never applies or clears a short confirmation | With the planner awaiting syllabus approval or the length choice, or a verifier pending request or `/endcourse` request inside its window, a voice "yes" produces the type-it reply. The approval is not applied, and the pending request and `end_requested_at` are unchanged afterwards |
| VA-AC-5 | Voice never approves a re-plan | With a re-plan proposal pending, a voice "yes, approve it" is routed as spoken, is never classified by the approval gate, and the proposal stays pending. A spoken answer to an open quiz question during the pending re-plan is graded normally |
| VA-AC-6 | A lapsed request does not block voice | A verifier or `/endcourse` request past its window does not trigger the type-it reply. The transcript is routed and the owner clears the lapsed request as it does for text. Advisory |
| VA-AC-7 | Voice cannot start a course | With no course and no planner session, a voice message produces the type-to-start reply and no vendor call |
| VA-AC-8 | A stale file is asked for again | A download that fails because the `file_id` expired produces the send-again reply, completes the event, and makes no vendor call |
| VA-AC-9 | Long notes are refused before cost | A voice message longer than parameter 50 produces the shorter-or-type reply and no download or vendor call |
| VA-AC-10 | Voice work fits the run | A transient vendor error is retried once. Voice events not started within parameter 59 get the send-again reply and are completed. A batch of five scripted 30 second stalls finishes its run inside the 120 second step budget |
| VA-AC-11 | Spend lands in the right scope | Each transcription writes exactly one `model_calls` row with task slot `transcribe`, model `scribe_v3`, `cost_source` `table`, and cost equal to the returned duration times parameter 53, under the planning scope during intake and the course run scope during a course |
| VA-AC-12 | The ceiling stops voice, not the course | With the scope at its ceiling, a voice message produces the type-it reply and no vendor call, and the voice call itself never sets a pause |
| VA-AC-13 | No key, no voice, no failure | With no ElevenLabs key, the process starts in production, logs one warning, and every voice message gets the type-it reply with no vendor call |
| VA-AC-14 | A bad key alerts once | An auth error raises exactly one `SPEECH_AUTH` alert across repeated voice messages, and voice behaves as if no key were set until restart |
| VA-AC-15 | Nothing spoken leaks | No telemetry property, log line or database column holds audio. `transcript` and `audio` are in `FORBIDDEN_PROPERTIES`. No log line contains the Telegram file URL or the bot token. Telemetry for voice carries duration and confidence only |
| VA-AC-16 | Mixed batches join at grading | Consecutive voice and typed messages sent while a free-text question is open are graded as one answer, joined in arrival order. Advisory (plan S1) |
| VA-AC-17 | The threshold is calibrated | `wiser voice-eval` over 20 real recordings accepts at least 9 of 10 labelled clear and rejects at least 8 of 10 labelled muddled, at the configured parameter 49. Manual, test 40 |
| VA-AC-18 | Spoken answers are graded fairly | `wiser grade-eval --spoken` agrees with the human labels on at least 8 of 10, the Phase 4 small-sample deviation from the PRD's 85 percent. Manual, test 40 |
| VA-AC-19 | `wiser transcribe` explains itself | It prints transcript, confidence and duration for a local file. Advisory |
| VA-AC-20 | Voice works wherever text does | A spoken intake answer (for example minutes per day) is recorded as the typed answer would be, and a spoken free-form question during a session is answered as the typed question would be |

**Shared Phase 5 criteria**

| ID | Criterion | Pass condition |
| :---- | :---- | :---- |
| P5-AC-1 | Migration 0006 is reversible and backfills | Up and down on a seeded Phase 4 database. Up seeds the settings row from the environment, backfills `read_list_items.provider` to `exa`, and converts an existing calendar row to "needs reconnecting". Down restores the Phase 4 schema |
| P5-AC-2 | Earlier phases still pass | The Phase 1 to 4 suites pass. Every Phase 1 to 4 test changed in Phase 5 names, in its docstring, the Phase 5 criterion or ADR that changed it (for example the Phase 1 voice reply, the Google adapter and token cipher, the calendar CLI, reconnect copy, contract-name assertions, and parameters 18 and 48) |
| P5-AC-3 | Fences, tables and configuration | Import-linter contracts fence `wiser.speech.elevenlabs`, `wiser.research.octen` and `wiser.calendar.composio`. `ALL_TABLES` lists every new table. `.env.example` documents every new setting and none of the removed Google and encryption key settings. The secret scan covers the ElevenLabs, Composio and Octen keys |
| P5-AC-4 | Every new event is content-free | Every Phase 5 telemetry event passes the content-free test, and the taxonomy matches the Phase 5 tracking plans |
| P5-AC-5 | Each new vendor is optional | With any one of the ElevenLabs, Supabase, Composio or Octen settings absent, the process starts in production and every Phase 1 to 4 flow works. Missing Supabase makes the dashboard API answer 503; missing Composio leaves the calendar on the fixed slot |

### 12.2 Evaluation Criteria

- **Blocking:** VA-AC-1 to VA-AC-5, VA-AC-7 to VA-AC-15, VA-AC-17,
  VA-AC-18, VA-AC-20, and P5-AC-1 to P5-AC-5. **Advisory:** VA-AC-6 (the edge case
  not promoted), VA-AC-16 (a Should) and VA-AC-19.
- VA-AC-3, VA-AC-4 and VA-AC-5 protect against the failure that would make
  voice dangerous rather than merely unreliable: a misheard word changing
  course state. A failure in any of them is a design defect, not a test to
  adjust.
- VA-AC-17 and VA-AC-18 are the only criteria that need real audio. If
  VA-AC-17 fails, parameter 49 may be tuned once and the whole set rerun;
  recordings and labels are never changed to make a number pass.
- IDs are appended, never renumbered. Flakiness is failure.

### 12.3 Automated Test Cases

**Unit, fast, no I/O**

1. The confidence formula over scripted `words` lists, including spacing and audio-event entries and an empty list (VA-AC-3)
2. The spoken-letter normaliser over the VA-AC-2 inputs and their ambiguous cases (VA-AC-2)
3. `expects_typed_reply` for each of the five states, inside and outside each window (VA-AC-4, VA-AC-6)
4. Cost arithmetic from duration and parameter 53 (VA-AC-11)

**Integration, fakes plus Postgres**

5. A spoken explain-it-back answer through the stage, the echo and the grade, then the stored event columns (VA-AC-1)
6. Spoken multiple choice: each normalised form, and both ambiguous forms (VA-AC-2)
7. Low confidence and empty transcripts at a quiz question, at intake and at a free-form question (VA-AC-3)
8. Voice during each confirmation state, asserting the state rows before and after (VA-AC-4), and during a pending re-plan with and without an open question (VA-AC-5)
9. A lapsed verifier request and a lapsed end request (VA-AC-6)
10. No course and no planner session (VA-AC-7)
11. An expired `file_id` (VA-AC-8), an over-long note (VA-AC-9)
12. One transient error then success; five stalls in one batch on the fake clock (VA-AC-10)
13. Spend rows during intake and during a course; a lowered ceiling (VA-AC-11, VA-AC-12)
14. No key in production mode, and an auth error repeated three times (VA-AC-13, VA-AC-14)
15. A voice note and a typed message in one batch at an open free-text question (VA-AC-16)
16. A spoken intake answer and a spoken free-form question (VA-AC-20)
17. Migration 0006 up and down on a seeded Phase 4 database (P5-AC-1)
18. Each new vendor setting absent in turn (P5-AC-5)

**Contract**

19. A recorded ElevenLabs response with word log probabilities parses to a `Transcript`; 401, 429 and 5XX map to the right errors; the multipart request carries `model_id`, `language_code` and the file
20. A recorded Telegram `getFile` response and file download through the channel adapter, and a 400 for an expired file mapping to `VoiceUnavailable`

**Static**

21. Import contracts, `ALL_TABLES`, `.env.example`, secret scan and task slot registration (P5-AC-3)
22. Scrub list membership, a log capture asserting no file URL or token, and the content-free test for every voice event (VA-AC-15, P5-AC-4)
23. The Phase 1 to 4 suites, with the replaced tests listed (P5-AC-2)

### 12.4 Edge Cases to Handle

| Edge case | Required behaviour |
| :---- | :---- |
| A voice note arrives while a run is already grading a typed answer | Claimed by the next run like any event; its transcript joins nothing retroactively |
| Silence or background noise only | No words or low confidence: the repeat-or-type reply (VA-AC-3) |
| The learner speaks in another language | Transcribed in the fixed language with low confidence, so the repeat-or-type reply. Plan C1 would make the language configurable |
| A transcript that is a slash command, for example "slash skip" | Routed as plain text, never as a command |
| The same voice update delivered twice by Telegram | Deduplicated at ingest as today, so transcribed once |
| A voice note forwarded from another chat | Treated as the learner's answer; Telegram marks it as voice either way |
| A crash after the vendor call and before the run commits | The retry transcribes again and records a second spend row, the true vendor charge (ADR 0021 decision 6) |
| Quiet hours | The echo and the reply answer the learner's own message and are exempt within the ADR 0014 window |
