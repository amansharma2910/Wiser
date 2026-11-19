---
type: adr
id: 0010
status: accepted
supersedes: null
related_feature: course-planner
created: 2026-11-20
---

# 0010. Course state split across Postgres and markdown, with a backed-up volume

## Context

Requirements discovery settled that course state is split: Postgres holds the structured spine (course, topics, subtopics, metadata, status, timelines) and markdown holds the detailed information and the update context. PRD section 5.3 and section 9.2 go further than that and call the markdown files on the VPS the source of truth for course state and procedures, with mem0 used for recall of learner facts and explicitly not the system of record. The single-run-at-a-time constraint in ADR 0001 exists in part to keep those files free of write conflicts.

Phase 1 built none of it, and a survey established that the gap is larger than "the files are not backed up".

- **The `app` service declares no `volumes:` key at all**, so its filesystem is ephemeral. Markdown written today would not merely go unbacked-up, it would disappear on every container recreate.
- **Nothing in `src/wiser/` writes to the filesystem.** There is no path setting on `Settings`, and `tests/conftest.py` has no temporary-directory fixture to support one.
- **The daily backup covers exactly one thing:** a `pg_dump --clean --if-exists` of the single database, gzipped to a host bind mount, pruned at fourteen days, with an identical opt-in Compose service. `restore.sh` refuses to overwrite the live database and prints row counts for the five tables. The drill was executed on 2026-11-18 and AC-20 rests on it.
- Two other named volumes exist, `caddy_data` and `caddy_config`, and neither is covered by any backup. They hold TLS state rather than application data.

This decision therefore has to answer where the files live, not just how they are protected.

## Options Considered

### A. A named volume for markdown, with the backup extended

A Docker volume mounted on `app`, a path setting, an archive step in `backup.sh` and in the Compose backup service alongside the `pg_dump` pipeline, a matching extraction in `restore.sh`, a `.gitignore` entry, and the CI `docker compose config` check.

- **Blast radius:** seven touch points, none of them in application logic, plus the first filesystem code in `src/`.
- **Complexity:** low individually, and the aggregate is an operational surface that did not exist.
- **Risks:** the S3 restore drill and AC-20 currently assert that a `pg_dump` restore recovers everything needed to operate. That claim becomes false the moment a second artifact matters, so the drill has to be re-executed against both or the documentation is lying.

### B. Markdown content in Postgres, files materialised on demand

The content is a column; files are written to disk as a rebuildable cache.

- **Blast radius:** one table, no Compose change, no backup change, no restore change.
- **Complexity:** lowest.
- **Risks:** deviates from the PRD's wording by making the file a projection rather than the record. If later phases treat the file as authoritative, the two disagree.

### C. Defer markdown to Phase 3

Phase 2 writes only the structured spine; the markdown layer arrives with `memory-layer` in milestone M3.

- **Blast radius:** none.
- **Risks:** drops the hybrid split requested in discovery. The syllabus rationale and the update log have nowhere to live this phase, and the information is lost rather than deferred, because it exists only at the moment the plan is made.

## Decision

**Option A**, chosen by the user on 2026-11-20: a named volume for the markdown course files, with the backup and restore path extended to cover it.

Two further specifics form part of the decision.

**The split is normative, not advisory.** A fact the system queries or branches on lives in Postgres. A fact a human or a model reads as narrative lives in markdown. Nothing is duplicated except the course identifier and the syllabus version, which are the join. The full table is section 5 of docs/plans/implementation_plan_course-planner_1.md, and moving a fact across that line later costs a migration plus a file rewrite, which is why it is settled before the schema is written.

**Write ordering: the file is written before the Postgres commit, and Postgres is the point of record.** The file write happens inside the step, which ADR 0007 now permits; the commit follows. Three cases cover it. A failed file write fails the step before it commits, so the two can never disagree in the direction that matters. A crash between the file write and the commit leaves a file with no committed row, which is inert and is overwritten when the step retries. A retried step after a model call produces different prose, and that is acceptable precisely because the file is narrative: the committed row decides what the course is, and the file reflects the attempt that committed.

## Consequences

**Positive**

- The PRD's design survives contact with the deployment. Markdown files are real files that the agent reads and writes, as sections 5.3 and 9.2 describe, rather than a projection renamed to look like one.
- The ephemeral-filesystem defect is found and fixed before anything depends on it, rather than after a container recreate silently destroys a course.
- The single-run advisory lock already guarantees one writer, so the file-conflict problem the PRD worried about does not need solving separately.

**Negative**

- **This does the thing ADR 0001 refused to do.** When `system_state` was added, a file on disk was rejected on the stated grounds that it would break the claim that a `pg_dump` restore recovers everything, and would introduce a second thing to back up. Both objections apply here and are accepted this time, because the cases differ: `system_state` was three cursors with a perfectly good home in Postgres, whereas the markdown files are mandated by the PRD as the narrative record. The claim that one restore recovers everything is now false and must be restated wherever it appears.
- The recovery procedure has two artifacts that must be restored to the same point in time. A database restored from today against files from yesterday is a subtly broken course rather than an obviously broken one.
- First filesystem code in the project, which brings permissions, the non-root uid in the Dockerfile, and disk exhaustion into scope for the first time.
- The backup script gains a second failure mode. Today it fails loudly on an empty archive; the extended version needs the same treatment for the file archive or a silent half-backup becomes possible.

**Obligations this creates**

- The S3 restore drill is re-executed against both artifacts, and AC-20 and the documentation are restated to say what a restore now covers. Until that is done, the existing claim is stale.
- `restore.sh` keeps its refusal to write over live data, and gains the equivalent protection for the file tree.
- The markdown path is a configured setting, and the volume appears in `docker-compose.yml`, in `.gitignore` and in the CI `docker compose config` check.
- A temporary-directory fixture is added to the test suite, so file writes are exercised without touching a developer's real course directory.
