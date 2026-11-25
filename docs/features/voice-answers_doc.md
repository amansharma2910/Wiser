# Voice Answers

Plan: docs/plans/implementation_plan_voice-answers_1.md (v1, approved).
ADR 0021, ADR 0006 Part 6 (parameters 49 to 53, 59). Built 2026-11-25 on
`feat/surfaces`, unshipped, and not yet run against ElevenLabs.

## What It Does

The learner can answer by Telegram voice note wherever typed text is
accepted: a quiz answer, a free-form question during a session, or an intake
answer. Wiser transcribes the note with ElevenLabs, first sends a short echo
("Heard: ...") so a mishearing is visible, and then handles the transcript
exactly as if it had been typed. A transcript it cannot trust, a note that is
too long, or one whose file has expired gets a reply asking the learner to
repeat, shorten, resend or type. A voice message never approves, confirms or
cancels anything: while a short confirmation is open, Wiser asks for a typed
reply, and a spoken reply is never read as approving a re-plan.

## Status Against the Plan

| Group | Count | Implemented |
| :---- | :---- | :---- |
| Must (M1 to M16) | 16 | 16. M15's ten spoken items in `backend/evals/grading_set.json` are drafted and need a person's confirmation |
| Should (S1, S2) | 2 | 2: batches join at grading through the existing join; `wiser transcribe <file>` |
| Could (C1) | 1 | 1, in effect: the language is configuration (`WISER_VOICE_LANGUAGE`) |
| Acceptance criteria VA-AC-1 to 20 | 20 | 18 automated. VA-AC-17 (threshold calibration) and VA-AC-18 (spoken grading) need real recordings and a confirmed label set (manual test 40) |
| Shared P5-AC-1 to 5 | 5 | 5 automated |

## Implementation Detail

**Where it runs.** `VoiceStage.prepare` (`wiser/speech/stage.py`) runs in the
worker's handler before routing, for each Telegram VOICE event, in arrival
order (ADR 0021 decision 4). It replies and returns None, or returns a copy of
the event with `text` set to the transcript and `payload["spoken"] = True`.
The webhook and polling paths are unchanged: they still only persist.

**The order of checks**, cheapest first, so a refused note costs nothing:

1. Voice disabled (no key, or a key already refused): "please type".
2. Telegram-reported duration over parameter 50 (180 s): "send a shorter one".
3. The typed-reply guard: planner `AWAIT_APPROVAL` or `AWAIT_LENGTH_CHOICE`,
   a verifier pending request inside parameter 46, or an `/endcourse` request
   inside parameter 37. Owner state is not touched, so nothing is cleared. A
   lapsed request does not block voice.
4. The spend scope: the open planner session's scope during intake, the
   course run scope during a course, none otherwise ("type to start a
   course"). Spend so far plus this note's estimated cost must stay under
   that scope's ceiling.
5. The run's voice budget (parameter 59, 60 s shared by every voice event in
   the batch). `VoiceRun` reads elapsed time from an injectable monotonic
   source (`VoiceStage(monotonic=...)`, `time.monotonic` by default), so a
   test can spend it.
6. Download through `ChannelAdapter.download_voice`, then transcription with
   one retry on a transient error.
7. One `model_calls` row on the `transcribe` slot, priced at duration times
   parameter 53, written in its own transaction like every gateway call.
8. A `SAVE_TRANSCRIPT` write stores transcript, confidence and vendor on the
   event, in the run's transaction. Audio is never stored.
9. Confidence below parameter 49 (0.5), or no words: "say it again or type".
10. The echo, then the routed copy. Leading slashes are stripped, so a
    transcript is never a command.

**Confidence** is the exponential of the mean `logprob` over the response's
`words` of type `word` (`confidence_from_words` in `wiser/speech/base.py`).

**Multiple choice by voice.** The session engine sets `SessionContext.spoken`
from the payload marker. For a spoken answer, `normalise_spoken_choice`
(`wiser/session/state.py`) lowercases, strips punctuation, drops a leading
"option", "answer" or "it's", and maps spoken letter names ("bee", "see") to
letters before the existing `grade_choice`. A spoken reply that still names
no single option gets `SPOKEN_CHOICE_UNCLEAR` and does not use up the typed
re-ask.

**Re-plans.** The router's re-plan approval gate (`worker/handler.py`,
`_route_live_text` step 4) never takes an event marked spoken, so a spoken
"yes" falls through to the session engine.

**Telemetry.** Five events (`voice_received`, `voice_transcribed`,
`voice_rejected`, `voice_refused`, `voice_failed`) carry duration and
confidence only. `answer_received` and `answer_graded` gain `modality`.
`transcript`, `audio` and `file_id` are on the scrub list.

## Operator Commands

| Command | What it does |
| :---- | :---- |
| `wiser transcribe <file>` | One local recording through the real adapter: transcript, confidence, accept or reject, duration (S2) |
| `wiser voice-eval <dir> [--labels path]` | The VA-AC-17 gate: twenty labelled recordings, at least 9 of 10 clear accepted and 8 of 10 muddled rejected. Refuses until `backend/evals/voice_set_labels.json` is confirmed |
| `wiser grade-eval --spoken` | The VA-AC-18 gate: the ten spoken items in the grading set, at least 8 of 10 agreeing |

## Key Files and Entry Points

| Path | What is there |
| :---- | :---- |
| `backend/src/wiser/speech/stage.py` | `VoiceStage`, `VoiceRun`, the copy |
| `backend/src/wiser/speech/base.py` | `SpeechToText` port, `Transcript`, the error taxonomy, `confidence_from_words` |
| `backend/src/wiser/speech/elevenlabs.py` | The ElevenLabs adapter (`POST /v1/speech-to-text`, `scribe_v3`) |
| `backend/src/wiser/speech/fake.py` | `FakeSpeechToText`, scripted transcripts and failures |
| `backend/src/wiser/channels/telegram.py` | `download_voice` (getFile, then the file path) and the duration parse |
| `backend/src/wiser/worker/handler.py` | Where the stage runs, and the spoken exclusion from the re-plan gate |
| `backend/src/wiser/session/state.py` | `normalise_spoken_choice` |
| `backend/src/wiser/cli_surfaces.py` | `transcribe` and `voice-eval` |

## Interfaces and Contracts

- `SpeechToText.transcribe(audio: bytes, *, filename) -> Transcript`; raises
  `SpeechTransientError`, `SpeechAuthError` or `SpeechError`.
- `ChannelAdapter.download_voice(file_id) -> bytes`; raises `VoiceUnavailable`
  for an expired or missing file. Errors name the exception class only and
  never chain the httpx error, because the file URL carries the bot token.
- `Handler(..., voice=VoiceStage)`; `Runtime.owners()` passes it. A handler
  built with no stage keeps the Phase 1 "not supported" reply.
- Migration 0006: `events.transcript`, `transcript_confidence`,
  `transcript_vendor`, `voice_duration_secs`.
- Import contract "P5-AC-3: the processing core never imports the speech
  vendor".
- Settings: `WISER_ELEVENLABS_API_KEY` (optional; empty means voice off),
  `_BASE_URL`, `WISER_VOICE_MODEL`, `WISER_VOICE_LANGUAGE`, and parameters 49
  to 53 and 59.

## Deviations From the Plan

- **The echo is a separate message**, not a prefix on the reply (ADR 0021,
  accepted in architecture-mode), because replies are emitted from many sites.
- **Spend scope.** The plan first said the 2 USD per-course ceiling; the scope
  in force is used: 2 USD planning during intake, 3 USD run in a course.
- **A retried run records spend twice**, the true vendor charge, as every
  gateway call does.

## Known Limits

- The confidence threshold is uncalibrated until manual test 40 runs.
- The spoken-letter map is English and heuristic.
- ElevenLabs keeps audio and transcripts by default on non-Enterprise plans
  (accepted; PRD section 7.1).

## Pointers

Start at `VoiceStage.prepare`. The integration cases in
`backend/tests/integration/test_voice_cases.py` drive every refusal path
through the real worker; the unit and contract cases are in
`backend/tests/unit/test_voice_unit_cases.py`.
