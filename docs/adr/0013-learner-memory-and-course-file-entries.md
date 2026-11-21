---
type: adr
id: 0013
status: accepted
supersedes: null
related_feature: memory-layer
created: 2026-11-21
---

# 0013. Learner memory in Postgres with mem0 as the recall index, and marker-keyed course file entries

## Context

PRD section 5.3 gives the agent two kinds of memory: markdown files for the
instructions, the course plan, progress and a log of what was reported, and
hosted mem0 for learner facts (misconceptions, preferences, explanations that
worked). docs/plans/implementation_plan_memory-layer_1.md turns that into
requirements. Three questions remained open: how mem0 is integrated, how the
course file is written after approval, and how PRD section 7.2's
version-control requirement is met.

Research on 2026-11-21 changed the mem0 question.

- mem0's add endpoint runs a language model call on mem0's side to extract
  and organise facts (`infer: true`, the default). With `infer: false` the
  call is synchronous and does no extraction.
- mem0's pricing changed on 2026-10-26. The free plan covers model costs for
  30 days; after that the account must connect its own model key or new adds
  fail.
- The model-gateway tracking plan targets a 100 percent accounted-call rate.
  Extraction on mem0's side would be model spend outside the ledger and
  outside the ceiling.
- mem0 latency is not documented.

The repository survey established the course file's constraints.

- `render_course_markdown` renders the whole file from planner state, is never
  appended to in place, and includes a date stamp, so a re-render on another
  day is not byte-identical.
- `CourseFiles.write` is atomic (temp file, fsync, replace) and is called only
  from the planner's commit step, before the domain write, per ADR 0010.
- Nothing writes the file after approval, and the planner session that
  supplies the log is closed by then.
- A true append has no idempotency: a retried step would write its entry
  twice.

## Options Considered

### Memory store

- **A. mem0 with `infer: false`, extraction through our gateway, Postgres as
  the record.** Facts are extracted by our own model calls, mostly from the
  grader's existing output. Each fact is written to a Postgres table first,
  then sent to mem0 finished, for embedding and semantic search. Every model
  call stays in the ledger. Unconfirmed: whether `infer: false` adds also
  require the account's own model key after the 30 day period.
- **B. mem0 with `infer: true` and the account's own model key.** Least code.
  mem0's extraction calls fall outside the ledger and the ceiling.
- **C. No mem0.** Facts in Postgres, recalled by topic plus all preferences.
  At 30 to 60 facts per two-week course, semantic search adds little over a
  topic lookup. One vendor and one key fewer. Deviates from PRD section 5.3.

### Course file writes

- **A. Upsert by marker.** Each entry carries a hidden marker. The writer
  replaces the block with the same marker or appends a new one, through the
  existing atomic write. Narrative stays only in the file.
- **B. Render from Postgres.** Narrative entries in a Postgres table, the file
  re-rendered whole on each write, as the planner's log is today. Duplicates
  narrative in Postgres, against ADR 0010's no-duplication rule.
- **C. A separate progress file.** Cleaner separation, but a complete restore
  becomes three artifacts.

### Version control of memory files (PRD section 7.2)

- **A. The marker-keyed, append-only log plus daily backups as the review
  trail**, with the deviation recorded.
- **B. A git repository inside the volume**, one commit per write inside the
  step. Meets the PRD as written, adds git to the image and a new crash point.

## Decision

**Memory store A, course file A, version control A**, chosen by the user on
2026-11-21.

1. **Postgres is the record of learner facts; mem0 is a recall index over
   it.** A `learner_facts` table holds every fact with its kind
   (misconception, worked explanation, preference), course, topic, source
   answer and the mem0 id once synced. This is the S1 mirror in the plan,
   promoted to the record. It does not breach ADR 0010's rule, because a fact
   is something the system queries and branches on, so Postgres is its home
   under that rule. mem0 holds a searchable copy.
2. **mem0 is called with `infer: false` only.** All extraction happens through
   the gateway on the run budget from ADR 0012. Misconceptions and worked
   explanations come from fields the grader's schema already returns.
   Preferences come from the routing step that recognises a statement of
   preference.
3. **mem0 writes are queued and retried from the table**, not made inside the
   step that created the fact. An unsynced fact is still recalled from
   Postgres by topic. mem0 being down, slow, or out of quota degrades recall
   from semantic to topic-keyed; it never blocks a session or loses a fact.
4. **Recall** asks mem0 for facts relevant to the current topic, bounded by
   ADR 0006 parameters 33 and 34, and falls back to a topic-keyed Postgres
   query on timeout or error.
5. **The adapter is hand-rolled on `httpx`**, behind a memory port with a fake,
   enforced by an import-linter contract, as for every other vendor.
6. **Course file entries are upserted by marker.** Each entry is a block that
   begins with an HTML comment marker naming its kind and id (for example a
   session entry and a reported entry for session 12). The writer reads the
   file, replaces the block with the same marker or appends it under the
   right section, and writes atomically. A retried step overwrites its own
   entry. ADR 0010's write order holds: file first, then the Postgres commit.
7. **PRD section 7.2 is met by the log and backups, not by git.** This is a
   recorded deviation: changes to the agent's notes are reviewable as dated
   entries in the course file and through the daily backups, but individual
   edits are not diffable commits.

## Consequences

**Positive**

- The 100 percent accounted-call target survives Phase 3.
- Learner facts survive the loss of the mem0 account, are covered by the
  existing backup and restore drill, and support `/memory` and `/forget`
  directly.
- The course file gains a post-approval writer that is idempotent under
  retry without moving narrative into Postgres.

**Negative**

- mem0 does less than it could. With extraction done locally, it is a vector
  index, and option C remains a credible simplification if mem0's pricing or
  key requirement becomes a burden.
- Fact text is held in two places, Postgres and mem0. A `/forget` must delete
  from both, and a failed mem0 delete must be retried like a failed write.
- Marker parsing is new code with its own failure mode: a hand-edited file
  with a damaged marker. The writer must refuse rather than guess, and fail
  the step loudly.

**Obligations this creates**

- Before implementation, confirm against a real mem0 account whether
  `infer: false` adds still need the account's own model key after 30 days.
  If they do, decide between providing one and option C. **Decided on
  2026-11-21: provide one.** See the amendment at the end.
- The S3 restore drill obligation from ADR 0010 now also covers
  `learner_facts` and a course file containing session entries.
- A crash test for the marker writer: crash after the file write and before
  the commit, then retry, and assert exactly one block per marker.

## Amendment, 2026-11-21: the mem0 key rule

The user settled the contingency in the obligation above: **if mem0 needs the
account's own model key once the free period ends, one is supplied, and mem0
stays.** This was chosen over the recommendation, which was to fall back to
option C (topic-keyed recall from Postgres) in that case.

- **The fact is still checked first**, when the mem0 account is created and
  before memory-layer implementation begins. How mem0 accepts the key
  (dashboard, API or another route) is confirmed at that point and recorded
  in the memory-layer plan. This ADR does not assume a mechanism.
- **The key's spend sits outside the OpenRouter ledger.** With `infer: false`
  the remaining model work on mem0's side is embedding, paid on the
  supplied key. That is a recorded deviation from ADR 0008's principle that
  every model call is metered in one ledger. Extraction is unaffected:
  decision 2 still keeps every extraction call on the gateway and the run
  budget. Embedding volume is small (tens of adds and searches per course),
  but it is unmeasured. A spend limit is set at the key's provider, and the
  review in the memory-layer tracking plan compares the actual figure.
- **Option C remains the fallback** if mem0 is dropped for any other reason,
  such as an outage pattern or a further pricing change.
