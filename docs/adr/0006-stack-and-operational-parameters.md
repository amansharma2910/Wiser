---
type: adr
id: 0006
status: accepted
supersedes: null
related_feature: event-backbone
created: 2026-11-18
---

# 0006. Stack selections and operational parameters

## Context

An audit on 2026-11-18 found that five acceptance criteria in plan v4 could not be executed, because each tested against a threshold that no document defined: AC-6 (debounce window), AC-9 (lease window), AC-14 (watchdog threshold), AC-17 (release rate), and AC-19 (attempt budget). Two further parameters were described in prose without values: the ambiguous-send recovery threshold in ADR 0005 and the outbox backoff schedule.

Four stack choices were also unmade: no email provider was named despite ADR 0003 depending on one, no Python version or package manager existed despite the repository having no manifest at all, no CI platform was chosen despite QA mandating checks that run in CI, and the PostHog region was unselected despite being irreversible once a project exists.

This ADR closes all eleven. The stack choices were taken by the user; the parameter values are proposed engineering defaults.

## Options Considered

The four stack choices were each presented with alternatives and trade-offs, and are recorded under Decision with the reasoning that selected them. The seven parameters have no meaningful discrete alternatives: the question is what number, not which approach, so the reasoning for each value is given inline rather than as a options list.

## Decision

### Part 1: Stack and vendor selections

| Choice | Decision | Reasoning |
| :---- | :---- | :---- |
| Email provider | **Resend** | Free tier of 3,000 messages a month against an expected volume near zero. Simplest API of the candidates, and sending from their onboarding domain works before a custom domain is verified, so M14 is not blocked waiting on DNS. AWS SES was rejected because its sandbox requires a support request before it can mail an unverified address, which would sit between the project and a working alert path. Postmark was rejected on cost: its paid tier exceeds the VPS bill to deliver a handful of alerts a year. |
| Runtime | **Python 3.13** | Mature with complete ecosystem support across FastAPI, LangGraph, asyncpg, and Alembic. |
| Package manager | **uv** | Manages the interpreter as well as dependencies, so it replaces pyenv and makes the Dockerfile and local environment agree by construction rather than by discipline. Produces a real lockfile, which matters because a rebuild resolving different versions months later is precisely the kind of drift that makes a delivery bug unreproducible. |
| CI | **GitHub Actions, with pre-commit hooks** | The remote is already GitHub, so no new account and free at this scale. Two layers rather than one: pre-commit catches formatting and the ADR 0002 import check before a commit exists, Actions runs the full suite on push. On a solo project there is no reviewer to catch a skipped check, which is the same reasoning that rejected a review checklist for the module boundary. |
| PostHog region | **US Cloud** | PostHog's default and largest region. There is no EU nexus: one user, data the PRD classifies as low sensitivity, and multi-user is an explicit non-goal. Selecting EU would hedge against a scenario the current scope rules out. Revisit only if PRD section 7.3's condition is met and Wiser opens to other users. |

### Part 2: Operational parameters

Every value below is configurable. These are the defaults, and they are what the acceptance criteria assert against.

| # | Parameter | Value | Reasoning |
| :---- | :---- | :---- | :---- |
| 1 | Debounce window (AC-6) | **3 seconds** after the newest pending event | Long enough to coalesce the common case of a user sending two or three messages in quick succession, short enough that a single message does not feel abandoned. The cost is that every message waits 3 seconds before processing, which is acceptable for a learning agent and would not be for a chat product. |
| 2 | Claim lease timeout (AC-9) | **5 minutes** | Must exceed the worst-case run duration. Phase 1 runs are sub-second; Phase 3 adds model calls that may reach a minute or two. **This value is not safety-critical**, because the advisory lock, not the lease, prevents concurrent runs. A lease expiring under a live run cannot cause double processing, since no second run can acquire the lock. It only controls how quickly work is recovered after a crash. Revisit in Phase 3 if real run durations approach it. |
| 3 | Ambiguous-send recovery threshold | **60 seconds** in `sending` | A live send completes in a few seconds, so 60 gives roughly an order of magnitude of headroom before concluding the process died. On startup and periodically, rows older than this have the ADR 0005 redelivery policy applied. |
| 4 | Outbox attempt budget (AC-19) | **5 attempts**, then dead letter | Enough to ride out a transient outage; beyond this the system is hammering something that is genuinely broken, and a dead letter plus an alert is more useful than a sixth retry. |
| 5 | Outbox backoff schedule | **10s, 30s, 90s, 270s, 300s** (exponential, factor 3, capped at 300s), with full jitter | Spans roughly 12 minutes in total, which covers a restart, a brief network failure, or a short Telegram incident without extending so long that a dead letter arrives hours after the fact. Jitter prevents retries falling into lockstep with the scheduler tick. |
| 6 | Scheduler watchdog threshold (AC-14) | **3 minutes** without a completed tick | The tick is 60 seconds, so one missed tick is noise and three consecutive misses is a fault. **The value is chosen to sit inside the 5 minute timer accuracy target**, so the alert fires before the commitment is breached rather than after. That relationship is the point of the number, and if the accuracy target changes this must change with it. |
| 7 | Quiet hours release rate (AC-17) | **One message per 20 seconds** until the backlog clears | A normal overnight hold is one to three messages, so this is usually invisible. It matters after an outage, where it is the difference between a paced catch-up and waking to a wall of notifications, which is how an accountability agent gets muted. |

Two supporting values, recorded for completeness: webhook health is polled via `getWebhookInfo` on the same 60 second tick as the scheduler, and PostHog usage alerts at 10% of the free tier, as already stated in the tracking plan.

## Consequences

**Positive**

- The five blocked acceptance criteria become executable. AC-6, AC-9, AC-14, AC-17 and AC-19 now have concrete values to assert against.
- No external dependency remains unnamed. Every account needed for Phase 1 is now identified: a Telegram bot, a Resend account, a PostHog US project, and the existing GitHub remote.
- uv managing the interpreter removes an entire class of environment mismatch between local development and the container.

**Negative**

- Seven numbers chosen from reasoning rather than measurement. Each is defensible, and none is validated. Parameters 1, 5 and 7 shape user-visible behaviour and are the most likely to want adjusting once a real course runs.
- Resend, Telegram, PostHog and GitHub are now four external accounts for a single-user tool. Each is free at this scale, but each is a credential to hold and rotate.

**Obligations**

- Every value in Part 2 is read from configuration, never hard-coded. The acceptance criteria assert the configured value, not a literal, so tests do not need rewriting when a value is tuned.
- Parameter 6 is coupled to the 5 minute timer accuracy target. If that target moves, the watchdog threshold moves with it, and a comment in the configuration should say so.
- Parameter 2 is revisited in Phase 3 when real model-call run durations exist.

## Amendment, 2026-11-20: Phase 2 parameters

Phase 2 introduces model and search calls inside the worker run, and ADRs 0007, 0008, 0009 and 0010 each defer their numbers here, so that every operational threshold in the system stays in one document. The format of Part 2 is continued: every value is configuration, never a literal, and the acceptance criteria assert the configured value.

The stack selections in Part 1 are unchanged. Two new vendors are added, both hand-rolled on `httpx` with no SDK, per ADRs 0008 and 0009: **OpenRouter** as the model gateway and **Exa** as the search provider. The model slots are named in the ADR 0008 amendment of 2026-11-20: Claude Sonnet as the default covering planning, drafting and research judgement, with a Claude Haiku override for reply classification. The exact OpenRouter slugs are confirmed against its live model list at implementation rather than guessed here, because a wrong identifier is a configuration error that ADR 0008 requires to fail loudly within one run.

### Part 3: Phase 2 parameters

| # | Parameter | Value | Reasoning |
| :---- | :---- | :---- | :---- |
| 8 | Planner step budget | **120 seconds** | The ceiling on how long one run holds the advisory lock. Comfortably accommodates one model call plus retrieval, and leaves the 5 minute claim lease a wide margin. It is the number that makes ADR 0007's claim of responsiveness during planning testable rather than aspirational. |
| 9 | Model call timeout | **60 seconds** | Half the step budget, so a hung provider cannot consume a whole step and a single retry still fits. |
| 10 | Model retry schedule | **3 attempts, 2s / 8s / 20s**, full jitter | Deliberately shorter and shallower than the outbox schedule, because these retries happen inside a step budget rather than inside a background sender with twelve minutes to play with. Transient classes only: 429, 5xx, connection errors and timeouts. |
| 11 | Schema re-ask budget | **1** | One re-ask carrying the validation error, then the call fails. A model that violates a strict schema twice is not going to succeed on a third attempt, and each attempt is paid for. |
| 12 | Per-course spend ceiling | **2 USD** | Chosen by the user. Roughly an order of magnitude above the expected cost of planning one two-week course, so a breach indicates a loop rather than a large course. Enforced before dispatch; a breach pauses the course for explicit resume, per ADR 0008. |
| 13 | Daily spend alert threshold | **5 USD** | Chosen by the user. A warning rather than a control, raised once per day by email through the ADR 0003 path. |
| 14 | Worker event retry backoff | **Reuses parameter 5**: 10s / 30s / 90s / 270s / 300s, full jitter, against the existing 5 attempt budget | Phase 1's event retry path has no backoff at all: a failed run releases its events untouched and the 1 second poll reclaims them immediately, so five failures consume the attempt budget in about five seconds. Harmless with a pure handler, dangerous with a vendor call inside one. Reusing the outbox schedule rather than inventing a second one keeps the system to one retry shape. |
| 15 | Planner step retry bound | **3** | After three failed attempts at the same step, the user is told planning failed rather than being left watching a silent loop. Independent of parameter 14, which protects the event; this protects the user's attention. |
| 16 | Syllabus revision cap | **3** | Enough for genuine refinement, few enough that an unproductive loop ends and the user is asked to approve or start over. Each revision is a full redraft and is paid for. |
| 17 | Draft expiry | **72 hours**, with one reminder at **24 hours** | A presented syllabus that is never answered closes rather than pending forever. Three days spans a weekend, which is the realistic gap for a personal tool. |
| 18 | Research budget per course | **2 searches per topic, 20 searches, 40 retrievals and 10 escalated judgements per course** | Four separate caps because they fail differently: searches bound the vendor bill, retrievals bound time, and escalated judgements bound model spend. The per-topic allocation exists so that every topic gets material rather than the first few consuming the pool. |
| 19 | Relevance bands, relative to the result set | Accept at or above **best score minus 0.10**, reject below **best score minus 0.30** or below an absolute floor of **0.30**, escalate between | Exa's score is query-dependent, so the bands are anchored to the best result in the same query rather than to a constant. The absolute floor exists because a query that returns nothing good still has a best result, and a relative rule alone would accept the best of a bad set. These four numbers are the least measured in this table and are calibrated against the first real pass, per ADR 0009. |
| 20 | Research retry schedule | **3 retries at 60s / 300s / 900s** | Slower and longer than the model schedule, because a research failure pauses a step rather than a user-visible exchange, and a search outage is worth waiting out for fifteen minutes before presenting a thinner syllabus. |
| 21 | Domain cap | **2 items per domain per course** | Stops a read list becoming one site's blog without being so tight that a genuinely good source of several readings is excluded. |
| 22 | Extract size cap | **20,000 characters per item** | Large enough to generate quiz questions from, small enough that a course cannot grow without bound. Extracts are stored in Postgres per ADR 0009. |

### Parameter 2 revisited, as that entry required

Part 2's entry for the claim lease carries an obligation to revisit it in Phase 3 once real model-call durations exist. Those durations arrive in Phase 2 instead, so the revisit happens here. **The lease stays at 5 minutes.** Parameter 8 caps a run at 120 seconds, which leaves the existing value a margin of more than double, and parameter 2's own reasoning still holds: the lease is not safety-critical, because the advisory lock rather than the lease is what prevents concurrent runs. The obligation is discharged, not deferred again.

### Two supporting changes recorded here for completeness

**The secret scanner gains a named OpenRouter pattern.** Its existing named patterns cover Telegram, Resend, PostHog, AWS and PEM blocks; an OpenRouter key would otherwise be caught only by the weaker generic quoted-assignment rule. Exa keys have no distinctive prefix and continue to rely on the generic rule.

**The telemetry scrub list gains `prompt`, `completion`, `query`, `syllabus` and `extract`.** The existing list strips message and identity fields. ADR 0008 forbids prompts and completions leaving the process, and a backstop that does not name them enforces nothing.

### Consequences of this amendment

Fifteen further numbers chosen from reasoning rather than measurement, on top of the seven in Part 2. The honest ranking of how exposed each is: parameter 19's four band values are the least grounded and are explicitly scheduled for calibration; parameters 12, 16, 17 and 18 shape user-visible behaviour and will want tuning once a real course runs; parameters 8, 9, 10 and 14 are structural and should hold.

Parameter 14 is a change to Phase 1 behaviour rather than a new Phase 2 value. It fixes a defect that was latent rather than observed, and the acceptance criteria for it belong to Phase 2 because that is the phase that makes it reachable.

## Amendment, 2026-11-21: Phase 3 parameters

Phase 3 adds sessions, quizzes, learner memory and calendar slot picking. ADRs 0011 to 0015 defer their numbers here, so every operational threshold stays in one document. The format of Parts 2 and 3 is continued: every value is configuration, never a literal, and the acceptance criteria assert the configured value. All values below were accepted by the user as one set on 2026-11-21.

Two new vendors are added, both hand-rolled on `httpx` with no SDK: **hosted mem0** as a recall index (ADR 0013) and the **Google Calendar API** for free and busy times (ADR 0015). One new library is added: **`cryptography`**, for the encrypted refresh token.

### Part 4: Phase 3 parameters

| # | Parameter | Value | Reasoning |
| :---- | :---- | :---- | :---- |
| 23 | Run spend ceiling per course | **3 USD** | ADR 0012. About 1.5 times the upper uncached estimate of 1.9 USD for fourteen sessions, so a breach still indicates a loop. Separate from parameter 12, which stays at 2 USD for planning. |
| 24 | Fixed check-in slot | **19:00 local** | PRD decision 4's fallback. Evening, after a working day, and three hours clear of quiet hours. |
| 25 | Preferred window | **18:00 to 21:00 local** | Contains the fixed slot and ends an hour before quiet hours, so a 60 minute session started at the window's end still finishes outside them. |
| 26 | Study days from a count | **Rolling 7-day quota** | ADR 0015. Course-planner v2 stores a count and implies no weekdays. The next study day is the next calendar day unless the trailing seven days already hold that many check-ins. Works with a sliding schedule and needs no weekday names. |
| 27 | Session to topic mapping | **Session N covers the topic whose study-day span contains N**, its subtopics taken in order across that span | Uses `scheduled_day` as a study-day index, which is what it is today. The course-planner v2 conflict recorded in ADR 0011 was resolved on 2026-11-21: v2 keeps the study-day index. |
| 28 | Review cap per session | **2** | Keeps a session inside a short day. Overflow carries forward, oldest due first. |
| 29 | Leitner intervals | **1, 2, 4 and 8 calendar days** | Settled in discovery. Correct moves up one box, wrong returns to the first, partial stays. |
| 30 | Review unit and entry | **Per topic, entering the first box when the topic's last session completes** | A topic is not reviewed while it is still being taught. Reviews are written from the topic's stored extract, which is linked per topic, never per subtopic. |
| 31 | Calendar call timeout | **5 seconds**, then the fixed slot | Well inside the step budget. A slow calendar never holds a step. |
| 32 | Question writing and rubric | **One model call at lesson time for all three questions. Each free-text rubric has 2 to 4 expected points; partial means at least one point but not all** | One call keeps the step count low and writes questions against the reading the learner has just seen. Bands score 1, 0.5 and 0. |
| 33 | mem0 recall bound | **Up to 8 facts per call** | Enough to carry a topic's misconceptions and the standing preferences without crowding the prompt. |
| 34 | mem0 recall timeout | **3 seconds**, then topic-keyed recall from Postgres | ADR 0013. Recall degrades, it never blocks. |
| 35 | Quiet hours conversation exemption | **15 minutes** from the learner's inbound message | ADR 0014. Long enough for grading through one retry, short enough that a reply to an old message is still held. |
| 36 | Missed cutoff | **The end of the local day on which a session's check-in was first delivered** | Added on 2026-11-21 with the ADR 0011 amendment. A snooze or a hold does not move the cutoff. Snoozes are recorded separately, so Phase 4 can exclude them if it chooses. Recorded only; nothing in Phase 3 acts on it. |
| 37 | End-course confirmation window | **10 minutes** | Added on 2026-11-21 with the ADR 0011 amendment. Long enough to read the warning and reply, short enough that a stray "yes" hours later cannot end a course. |

### Consequences of this amendment

Fifteen further values chosen from reasoning rather than measurement: thirteen accepted as one set, and parameters 36 and 37 added later the same day. The most exposed is parameter 23, which rests on a per-session cost estimate that no real course has tested. Parameters 24, 25, 28 and 37 shape what the learner experiences and will want tuning after the first course. Parameters 26, 27 and 30 are structural. Parameter 27's dependency on course-planner v2 is settled, since v2 keeps `scheduled_day` as the study-day index.

## Amendment, 2026-11-24: Phase 4 parameters

Phase 4 adds nudges, the weekly summary and re-plan, and the material verifier (ADRs 0017 to 0020). Their numbers are kept here, in the format of Parts 2 to 4: every value is configuration, never a literal, and the acceptance criteria assert the configured value. Parameters 38 to 48 were accepted by the user as one set on 2026-11-24. Parameter 41 was narrowed the same day from a cap per re-plan to a total cap measured from the first approval. No new vendor or library is added.

### Part 5: Phase 4 parameters

| # | Parameter | Value | Reasoning |
| :---- | :---- | :---- | :---- |
| 38 | Nudge 1 delay | **2 hours** after the anchor event | ADR 0018. A check-in at the 19:00 fixed slot gives a 21:00 nudge, an hour before quiet hours. A nudge 1 that would not land before quiet hours is dropped and logged. |
| 39 | Nudges 2 and 3 timing | **A slot picker slot on their day, not before the current time** | ADR 0018. Uses the preferred window and the fixed-slot fallback, so nudges arrive when check-ins would. `pick_on` gains `not_before`. |
| 40 | Default nudge policy | **`escalating-daily-v1`**: one nudge a day for three days at rising firmness, then a `missed` pause at the end of day 3 | ADR 0018. An unknown ID fails startup. |
| 41 | Maximum end-date shift | **3 days in total across all re-plans, measured from the first approval's end date** | ADR 0019. Bounds how far the re-based completion metric can move. Decided by the user on 2026-11-24 over a cap per re-plan. |
| 42 | Re-plan reminder delay | **24 hours** | PRD section 5.3 allows one reminder. A day leaves room for one check-in in between. |
| 43 | Resume merge window | **2 days** | ADR 0019. A weekly message due within 2 days of a `missed` resume carries the summary only, so two re-plans never land days apart. |
| 44 | Minimum runway for a re-plan | **3 study days** | ADR 0019. Below this a re-plan has nothing to re-time, and the closing message is close. |
| 45 | Alternatives per skip verdict | **2** | ADR 0020. A quick choice and few search and fetch calls. |
| 46 | Verifier confirmation window | **10 minutes** | ADR 0020. The same as parameter 37, for the same reason. Applies to verify-confirm and alternatives-pick. |
| 47 | Review cap after an approved re-plan | **3 per session** | ADR 0019. One more than parameter 28, for the rest of the course, so reinforced topics come back without crowding a short session. |
| 48 | Verifier research per request | **1 search and at most 6 candidate fetches** | ADR 0020. Separate from parameter 18's planning caps, which may already be spent. |

**Task slots added for per-task model configuration (ADR 0008):** `nudge_line`, `replan`, `approval_intent`, `verify_intent` and `verify_grade` (ADR 0017 decision 7).

### Consequences of this amendment

Eleven values chosen from reasoning rather than measurement. Parameters 38, 39 and 42 shape what the learner experiences and will want tuning after the first course with nudges. Parameter 41 is the most consequential, because the completion metric now moves with approved re-plans (ADR 0019). Parameters 45, 46 and 48 are cost bounds.

## Amendment, 2026-11-25: Phase 5 parameters

Phase 5 adds voice answers, the dashboard with its settings record and
Composio calendar connection, and the Octen search fallback (ADRs 0021 to
0024). Their numbers follow the format of Parts 2 to 5: every value is
configuration, never a literal, and the acceptance criteria assert the
configured value. Parameters 49 to 51 and 53 were accepted with the
voice-answers plan, and the changes to parameters 18 and 48 were chosen by
the user, all on 2026-11-25. Parameters 52 and 54 to 59 were accepted by the
user as one set the same day.
New vendors: ElevenLabs, Supabase Auth, Composio and Octen. New library:
`PyJWT` with its crypto extra (ADR 0022).

### Part 6: Phase 5 parameters

| # | Parameter | Value | Reasoning |
| :---- | :---- | :---- | :---- |
| 49 | Voice confidence threshold | **0.5**, the exponential of the mean word `logprob` | ADR 0021. A starting value, calibrated on real recordings before release (voice-answers S2). |
| 50 | Voice duration cap | **180 seconds** | Bounds cost and the step budget. A spoken explain-it-back answer fits comfortably. |
| 51 | Echo length | **200 characters** | Enough to show a mishearing without repeating a long answer back. |
| 52 | ElevenLabs timeout | **30 seconds** | ADR 0021 decision 12. A quarter of the 120 second step budget (parameter 8). |
| 53 | Transcription cost rate | **0.20 USD per audio hour** | ElevenLabs batch Scribe price on 2026-11-25. Configuration, so a price change is not a code change. |
| 54 | Telegram link code lifetime | **10 minutes** | ADR 0022. Short enough to be single-sitting, long enough to switch apps. |
| 55 | Link code wrong attempts | **5** | ADR 0022. Then a lockout. |
| 56 | Link code lockout | **15 minutes** | ADR 0022. Slows guessing without stranding the learner. |
| 57 | Supabase JWKS cache | **at most 600 seconds** | Supabase's edge caches its JWKS for 10 minutes and advises against caching longer. |
| 58 | Octen timeout | **15 seconds** | ADR 0024. Octen claims low latency; a fallback that waits as long as the primary would double a failed step. |
| 59 | Voice work per run | **60 seconds**, with at most 1 retry per transcription | ADR 0021 decision 12. Half the step budget, so a batch of voice notes cannot starve the rest of the run. |

**Changed values:**

- **Parameter 18:** escalated judgements rise from **10 to 30 per course**,
  shared by Exa and Octen (ADR 0024 decision 6, chosen by the user). The
  other three research caps are unchanged. Every provider call counts as a
  search against the 20-search course cap.
- **Parameter 48:** verifier research per request becomes **1 search plus 1
  call reserved for the fallback provider, and at most 6 candidate fetches**
  (ADR 0024 decision 7, chosen by the user). Judgements stay at 2.

**Task slot added (ADR 0008):** `transcribe`, used for the ledger row of each
transcription (ADR 0021 decision 6). It selects no model through OpenRouter.

### Consequences of this amendment

Eleven new values and two changed ones. Parameter 49 is the least measured and
gates release on calibration. Parameter 18's change raises normal-operation
judgement spend within the unchanged 2 USD planning ceiling. Parameters 54 to
56 are security bounds on the only credential the dashboard issues.

## Amendment, 2026-11-25: Phase 5 Should and Could parameters

The remaining Should and Could items of the Phase 5 plans were built on
2026-11-25, at the user's request that every Phase 5 item be implemented.
Three of them need numbers. The values below were chosen during
implementation and reviewed by the user the same day: 60 and 61 kept as
recommended, 62 set to off. Each is configuration, so changing one is not a
code change.

### Part 6, continued

| # | Parameter | Value | Reasoning |
| :---- | :---- | :---- | :---- |
| 60 | Search short circuit threshold | **3 consecutive Exa errors**; 0 turns it off | Search-fallback C1. One error is a blip and two can be a retry storm, three in a row is an outage. Empty answers never count. |
| 61 | Search short circuit period | **10 minutes** | Short enough that a recovered Exa is back within one planning pass, long enough to save a failed call per query during an outage. After the period one query tries Exa again. |
| 62 | Prefer the least busy day | **off** (user, 2026-11-25) | Slot-picker C1. Applies only with a calendar connected and fewer than 7 study days a week. Each move to a later day costs pace, and repeated moves compound (ADR 0015 amendment), so it is an opt-in trade of pace for convenience. |

### Consequences of this amendment

Parameters 60 and 61 apply only while Octen is configured, so without it
nothing changes. Parameter 62 is off; turned on, it can move a check-in up
to 7 minus the active days later than before, and the moves compound. Simulated over 28 days with the calendar always favouring the later day, a 5-day-a-week course gets 9 check-ins instead of 20.
