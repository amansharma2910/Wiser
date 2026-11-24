---
type: adr
id: 0014
status: accepted
supersedes: null
related_feature: session-engine
created: 2026-11-21
---

# 0014. A conversation exemption from quiet hours for replies to the learner

## Context

PRD section 5.2 says every outbound message is checked against quiet hours
before it is sent. Phase 1 implements this at two points: at queue time,
where a message inside the window gets a `send_after` at the window's end
(plus 20 seconds per message already held, ADR 0006 parameter 7), and at send
time, where the sender defers anything due and asserts after sending that the
time was not quiet. Messages are held, never dropped. `MessageReason`
(reply, nudge, alert) exists but has no effect on the gate.

Phase 3 is the first phase where the learner holds a conversation that can
cross the window's start. A session begun at 21:40 with three questions and
two reviews can easily run past 22:00. Under the current rule, the learner's
answer at 22:05 is received and graded, and the feedback is held until 08:00.
The session stalls mid-question overnight while the learner is awake and
waiting for it.

Quiet hours exist to avoid interrupting the learner. A reply they are
actively waiting for does not interrupt them.

## Options Considered

### A. A conversation exemption

A reply to the learner's own message, queued within a short window of that
message, is sent even inside quiet hours. Anything Wiser starts, such as a
check-in, the closing message of a session left idle, or a Phase 4 nudge, is
still held.

- **Risk:** a deviation from the PRD's literal wording, and the first message
  class the gate treats differently.

### B. Strict hold

Every message is held, as PRD section 5.2 reads.

- **Risk:** late sessions stall overnight mid-question.

### C. Cutoff at quiet hours

No new question is sent after the window starts. An answer already given is
still graded, and the session resumes the next day.

- **Risk:** still needs an exemption for the feedback on that last answer, so
  it is a narrower version of A with an abrupt stop.

## Decision

**Option A**, chosen by the user on 2026-11-21.

1. A message is exempt when it is a reply caused by an inbound message from
   the learner and is queued within **15 minutes** of that message's arrival
   (ADR 0006 parameter 35). The inbound event's arrival time is the
   reference, not the time the reply was generated.
2. The exemption is decided at queue time and recorded on the outbox row as
   its own flag. The sender honours the flag at send time. The sender's
   post-send assertion is relaxed for exempt rows only.
3. A reply that misses the window, for example grading delayed past 15
   minutes by a model outage, is held as normal and reaches the learner at
   08:00.
4. Check-ins, session timers, spend pause notices, the calendar reconnect
   message and every Phase 4 nudge are never exempt.
5. `WISER_QUIET_HOURS_ENABLED=false` keeps its existing meaning and is
   independent of this exemption.

## Consequences

**Positive**

- A late session finishes when the learner finishes it.
- The rule is mechanical and testable: it depends on an inbound timestamp and
  a message's cause, not on any judgement about the conversation.

**Negative**

- The PRD's absolute statement is no longer literally true. PRD section 5.2
  should be read with this ADR beside it, as the decisions log already is
  for other sections.
- A learner who sends a message at 23:00 gets an answer at 23:00. That is the
  intent, but it is a behaviour change from Phase 1 that the manual tests
  must cover.

**Obligations this creates**

- The quiet hours acceptance criteria from Phase 1 are extended, not
  replaced: an exempt reply sent at 22:05 passes, a check-in at 22:05 is
  held, and a reply queued 16 minutes after its inbound message is held.
- The outbox gains a column and a migration. Existing rows read as not
  exempt.

## Amendment, 2026-11-25: dashboard link code

Chosen by the user on 2026-11-25 (ADR 0022 decision 8). A Telegram link code
requested from the dashboard is treated as a reply to the learner's own
action: it is exempt from quiet hours within the same 15-minute window,
measured from the request. Nothing else the dashboard causes is exempt,
including the optional settings confirmation (dashboard S5).
