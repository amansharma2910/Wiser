---
type: adr
id: 0021
status: accepted
supersedes: null
related_feature: voice-answers
created: 2026-11-25
---

# 0021. Voice answers: a pre-routing transcription stage in the same run

## Context

docs/plans/implementation_plan_voice-answers_1.md requires a Telegram voice
message to be transcribed by ElevenLabs and routed exactly as if its
transcript had been typed, except where an approval or pending confirmation
is the expected reply.

The survey of 2026-11-25 found:

- The Telegram adapter sets `voice_file_id` only. The voice duration exists
  only inside the raw update in `events.payload`. The channel adapter
  protocol has no download method, and `_call` only POSTs JSON with the bot
  token in the URL.
- The worker's handler sends a fixed note for VOICE and returns
  (`worker/handler.py`). The handler is constructed in four places, none of
  which passes it a channel adapter.
- Routing reads `event.text`, never `event.kind`. Every owner's `takes` and
  `handle` strips `event.text or ""`.
- "A confirmation is expected" lives in five places: planner
  `AWAIT_APPROVAL` and `AWAIT_LENGTH_CHOICE`, `courses.pending_request`
  (verifier), `end_requested_at`, and a pending re-plan proposal. Two of them
  clear their state when the reply does not match.
- An empty answer is graded wrong (`is_non_answer`). Multiple choice accepts
  only a bare letter or the exact option text, re-asks once, then grades
  wrong. Free-text grading runs in a later run.
- There is no batch-level join. The session engine joins consecutive answers
  at grading (`quiz_answers.messages_joined`).
- Spend is the `model_calls` table, written by `insert_model_call` outside
  the run transaction (ADR 0008 amendment). Rows need a task slot and a
  model. Live-course calls carry the run scope (3 USD, ADR 0012), intake
  calls the planning scope (2 USD).
- `FORBIDDEN_PROPERTIES` in telemetry does not list `transcript` or `audio`.

## Options Considered

### A. A pre-routing voice stage in the same run

The handler transcribes each VOICE event before routing and substitutes the
transcript as the event's text in memory.

- **Blast radius:** the handler and its four construction sites, the channel
  adapter protocol (one method), a new speech to text package, new `events`
  columns, the session engine's multiple choice reader.
- **Complexity:** medium.
- **New dependencies:** none. `httpx` handles multipart.
- **Cost:** one transcription per message, about 0.20 USD per audio hour.
- **Risk:** a slow vendor call consumes the 120 second step budget.

### B. A second run through an internal event

A `voice` owner transcribes, then enqueues an internal text event for the
next run.

- **Blast radius:** a new owner, a new continuation, two events per message.
- **Complexity:** medium.
- **Risk:** an extra run of latency, and confirmation state can change
  between the two runs, so the guard must run twice.

## Decision

**Option A**, chosen by the user on 2026-11-25.

1. **Download.** `ChannelAdapter` gains `download_voice(file_id) -> bytes`.
   The Telegram implementation calls `getFile` and fetches the file path. The
   file URL contains the bot token and is never logged. An expired or
   missing file raises a typed `VoiceUnavailable` error.
2. **Adapter.** A new package `wiser.speech` with a `SpeechToText` protocol,
   errors (`SpeechError`, `SpeechTransientError`, `SpeechAuthError`), a fake
   in `src/`, and an ElevenLabs implementation hand-rolled on `httpx`:
   `POST /v1/speech-to-text`, header `xi-api-key`, multipart `file` with the
   OGG/Opus bytes as received, `model_id` `scribe_v3`, `language_code` from
   configuration (English by default), word timestamps on. It returns a
   `Transcript` (text, confidence, duration seconds, vendor). An
   import-linter contract fences `wiser.speech.elevenlabs` like the other
   vendor modules.
3. **Confidence.** The exponential of the mean `logprob` over `words` of type
   `word`. No words means confidence 0.
4. **The stage.** A `VoiceStage` runs in the handler before routing, for each
   VOICE event, in arrival order:
   1. If the duration (now parsed into `NormalisedUpdate` and `EventRecord`
      from `message.voice.duration`) exceeds parameter 50, reply with the
      shorter-or-type note. No vendor call.
   2. If a typed reply is expected (decision 5), reply with the type-it
      note and stop. Owner state is not touched, so nothing is cleared.
   3. Resolve the spend scope (decision 6). If there is none, because no
      course and no planner session exist, reply asking the learner to type
      to start a course. Check that scope's ceiling; at the ceiling, reply
      with the type-it note.
   4. Download, transcribe, record spend, store the transcript on the event.
   5. If confidence is below parameter 49, reply with the repeat-or-type
      note and stop. Nothing is routed, so nothing is graded.
   6. Otherwise emit a short echo message ("Heard: ..." truncated to
      parameter 51) and route a copy of the event whose `text` is the
      transcript. Its kind stays VOICE for telemetry and storage.
5. **Confirmation guard.** One function, `expects_typed_reply(state, now)`,
   true when any of these hold: planner `AWAIT_APPROVAL` or
   `AWAIT_LENGTH_CHOICE`; a `courses.pending_request` still inside its
   window (parameter 46); or an `end_requested_at` still inside its window
   (parameter 37). The windows are the ones the owners already apply to
   text, read through the same settings, so a lapsed request does not block
   voice: the transcript is routed and the owner clears the lapsed state
   exactly as it would for typed text. A pending re-plan proposal does not
   block voice, because it can stay pending for a day: the transcript is
   routed with the event marked spoken, and the re-plan approval gate never
   classifies a spoken event, so it passes to the session engine and can
   never approve. Slash commands are never read from a transcript.
6. **Spend.** A new task slot `transcribe`. Each transcription writes one
   `model_calls` row through `insert_model_call` with model `scribe_v3`,
   `cost_source` `table`, and cost equal to `audio_duration_secs` times
   parameter 53, under the scope in force: the planning scope during intake,
   the course run scope during a course. The ceiling check before the call
   uses the Telegram-reported duration. The row is written outside the run
   transaction like every gateway call, so a run that fails after
   transcribing and is retried records the spend twice. That is the true
   vendor charge, not double counting. A voice call never pauses the course
   itself; spend it adds can contribute to a later run-scope pause under
   ADR 0012, as any model call can.
7. **Storage.** `events` gains `transcript`, `transcript_confidence`,
   `transcript_vendor` and `voice_duration_secs` (migration 0006). Audio is
   never written anywhere.
8. **Multiple choice by voice.** Before the existing reader, a transcript is
   normalised: lowercase, punctuation stripped, a leading "option", "answer"
   or "it's" removed, and the spoken letter names ("ay", "bee", "see",
   "dee" and their common transcriptions) mapped to letters. A result that is
   still not exactly one option is treated as low confidence (decision 4.5),
   not as the existing re-ask-then-wrong path.
9. **Batches.** Each voice event is substituted in place. The session
   engine's existing join at grading combines consecutive answers, so plan S1
   needs no new join.
10. **Optional dependency.** With no ElevenLabs key the stage keeps today's
    type-it reply and logs one warning at startup. An auth error raises one
    deduplicated alert (new `AlertType.SPEECH_AUTH`) and the stage behaves
    as if no key were set until restart.
11. **Telemetry.** New events for received, transcribed, rejected for
    confidence, rejected for duration, refused for confirmation, and failed,
    with duration and confidence only. `transcript` and `audio` join
    `FORBIDDEN_PROPERTIES`.
12. **Time.** Each ElevenLabs call has its own timeout (parameter 52) and
    at most one retry on a transient error, and all voice work in one run
    shares a budget (parameter 59). A voice event not started within that
    budget gets a reply asking the learner to send it again or type, and is
    completed, so one batch can never exhaust the 120 second step.

## Consequences

**Positive**

- One run per voice message, and no new owner on the router.
- The guard sits before every owner, so a misheard reply can neither apply
  nor clear a confirmation.
- Spend control covers the new vendor through the existing ledger and
  ceilings, with no second budget.

**Negative**

- The echo is a separate message, because replies are emitted from many
  sites and prefixing each would touch every owner.
- The spoken-letter map is heuristic and English only.
- The confidence formula and threshold are untested against real
  recordings. qa-mode must gate release on a calibration run (plan S2).
- Tests that pin today's voice reply (`test_handler_characterisation.py`,
  `test_transport_cases.py`) change.
