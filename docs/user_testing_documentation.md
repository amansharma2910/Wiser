# User Testing Documentation

Manual test instructions for Wiser. Written for a tester who has not seen the codebase.

Last updated: 2026-11-25, with tests 48 to 50 for the Phase 5 Should and Could items built after the Musts (health strip, settings preview, course log, search counter and short circuit, least busy days and calendar choice). Earlier the same day, Phase 5 tests 37 to 47 (voice answers, the dashboard, the Composio calendar connection and the Octen fallback), and test 16's connection steps and prerequisites 10 and 11 superseded by test 44. Previously 2026-11-24, with Phase 4 tests 29 to 36 (nudges, the weekly re-plan and the material verifier) and the approved end date wording in tests 19 and 20 amended for re-plans. Previously 2026-11-21, after the Phase 3 build, with exact queries for Phase 3 state. Tests 1 to 10 cover the event-backbone feature (Phase 1) on the Telegram Bot API per ADR 0005. Tests 11 to 15 cover Phase 2: the model gateway, the course planner and the material researcher. Tests 16 to 27 cover Phase 3, the learning loop: sessions, quizzes, learner memory and calendar slot picking. Tests 26 and 27 were added later on 2026-11-21, with session-engine v2 and the slot picker's fire-time re-check. Test 28 covers course-planner v2 (active days per week), a Phase 2 feature built ahead of Phase 3. Sections are added as each later phase ships.

**Phase 2 tests spend real money.** Every run calls OpenRouter and Exa. The amounts are small, cents rather than dollars. Tests 11, 12 and 13 each plan at least one real course. Test 14 drives spend to a deliberately lowered ceiling, so it is cheap, and test 15 can be run against the fake gateway for nothing.

## Before You Start

You need:

1. The bot's username, and a Telegram account that has sent it `/start` at least once. A bot cannot message you until you have opened the conversation.
2. The bot token, for the API calls in test 10. It lives in `.env` as `WISER_TELEGRAM_BOT_TOKEN` and must never be pasted anywhere else.
3. A second Telegram account that is **not** allowlisted, for the rejection test.
4. Access to the inbox receiving Wiser's email alerts.
5. Shell access to wherever Wiser is running. In polling mode this may be your own laptop; in webhook mode it is the VPS.
6. The health URL. Locally this is `http://localhost:8000/health`; deployed it is `https://<your-domain>/health`.

For tests 11 to 15 you additionally need:

7. An OpenRouter API key with credit on the account, in `.env`. Without it the process refuses to start in production and silently uses a fake in development, so check the startup log before concluding a test passed.
8. An Exa API key, in `.env`.
9. Two concepts to learn, prepared in advance: one genuinely narrow, for example "CSS grid layout", and one deliberately too large, for example "machine learning". Test 12 depends on the second being large enough that the agent estimates it above three weeks.

For tests 16 to 27 you additionally need:

10. **Superseded from Phase 5 by prerequisite 24 (Composio, ADR 0023).** A Google Cloud project with an OAuth client of the **Desktop app** type, owned by the personal Gmail account whose calendar Wiser reads (ADR 0015 amendment), created with the **Personal** user type if your account offers it, otherwise External and moved to **In production**. Never leave it in Testing: its sign-ins expire after seven days and test 16 step 9 will catch it. The client ID and secret go in `.env`.
11. **Superseded from Phase 5; the setting no longer exists.** `WISER_TOKEN_ENCRYPTION_KEY` in `.env`, generated once and kept. Losing it means connecting the calendar again.
12. A mem0 API key in `.env`, from an account created at least a day before you test, so that a real memory can be searched. If the account is past mem0's 30 day free period and mem0 requires your own model key, that key must be set up in the mem0 account as the memory-layer plan records, with a spend limit at its provider (ADR 0013 amendment).
13. A Google Calendar you can edit, so you can create and delete busy blocks during test 16.
14. The hand-labelled grading set checked into the repository for test 17, and a second person if possible, because a labeller checking their own labels against a grader is weaker evidence.
15. A third concept, small enough that the agent plans it in **three study days**, for example "reading a nutrition label". Tests 18 to 24 run on this compressed course.

**Phase 3 tests also spend real money**, a few cents per session. The compressed course in test 18 is the main cost. Tests 20 and 21 reuse it.

**The clock offset.** Tests 20 and 22 use `WISER_CLOCK_OFFSET_HOURS`, which makes Wiser behave as if it were that many hours later. Set it in `.env` and restart, exactly as with `WISER_FAULT_INJECTION`. An offset process logs a CRITICAL line at startup, and a production process refuses to start with one set. **Unset it and restart when you finish.**

**Querying Phase 3 state.** Run each query below as `docker compose exec db psql -U wiser -c "<query>"`. Sessions are rows in `learning_sessions` and learner facts are rows in `learner_facts`. Find the course id with `select id, status from courses order by id desc limit 1;`. A forgotten fact keeps its row as the record, with `forgotten_at` set; only rows where `forgotten_at` is null are live.

Commands assume you are at the repository root, which is the directory holding `docker-compose.yml`. "Run on the host" means type it in that shell. This is a monorepo: the backend lives in `backend/`, so commands that are not run through Docker use `uv run --directory backend`, which runs them from inside that project.

For tests 29 to 36 (Phase 4) you additionally need:

16. A fresh compressed course for tests 29, 30 and 32, and a normal two-week course (for example "CSS grid layout") for test 31, because a re-plan needs at least 3 study days left at the weekly mark.
17. `wiser dev-seed-progress`, the dev-only aid that marks sessions completed on past days and back-dates the course's approval, so a weekly message falls due without waiting a week. It refuses to run in production and logs a CRITICAL line when it runs.
18. The confirmed labelled sets `backend/evals/source_set.json` and `backend/evals/approval_set.json` for test 35, ideally confirmed by a second person.

**Phase 4 queries.** Nudges are rows in `nudges`, re-plan proposals are rows in `replan_proposals`, and verdicts are columns on `read_list_items`. The course's pause reason is `courses.paused_reason`.

Three notes before you begin:

- **Never judge a test by the Telegram message alone.** Every test names a second place to look, because the failures that matter here are the silent ones.
- **Tests 1 to 9 must be run twice: once in polling mode and once in webhook mode.** The two transports are the main new risk in this design, and running the suite once proves only half of it. Test 10 is webhook-only.
- **Run the assisted harness first.** `docker compose exec app wiser verify-live` validates the bot token, then asks you to send one message and asserts the whole chain automatically: the event, the run, the delivered reply, a ten times replay that must change nothing, and a live timer. It covers tests 1 and 2 in polling mode and tells you exactly what it has not covered. It is a shortcut through the mechanical parts, not a replacement for the rest of this document.

Added 2026-11-18: tests 6 and 7 use `WISER_FAULT_INJECTION`, which makes the process die at an exact point. Set it in `.env`, restart, run the test, then **unset it and restart again**. An armed process logs a CRITICAL line at startup, so if you see one you left it on.

## Switching Transport Mode

You will need this repeatedly. The two modes are mutually exclusive: Telegram returns `409 Conflict` if a webhook is set and you call `getUpdates`.

**To polling:** `curl -s "https://api.telegram.org/bot<TOKEN>/deleteWebhook"`, then set the transport environment variable to polling and run `docker compose up -d app`.

**To webhook:** set the transport variable to webhook and the public URL, run `docker compose up -d app`, then confirm with `curl -s "https://api.telegram.org/bot<TOKEN>/getWebhookInfo"`.

**Do not pass `drop_pending_updates` when deleting the webhook** unless a test tells you to. It silently discards queued updates, which will make several tests below pass for the wrong reason.

---

## Test 1: Basic Message Round Trip

**Proves:** AC-1. The whole chain works end to end.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | In Telegram, send `hello` to the bot | The message sends normally |
| 2 | Wait up to 30 seconds | A reply arrives from the bot |
| 3 | Open the health URL | `last_run` is within the last minute. `inbox_depth` and `outbox_depth` are both 0 |
| 4 | Run `docker compose logs app --tail 50` | One log group with a single correlation ID covers ingestion, the run, and the send |

**Fails if:** no reply arrives, OR a reply arrives but `last_run` is stale, OR the log shows more than one run for the single message.

---

## Test 2: Duplicate Update Protection

**Proves:** AC-2. A repeated update cannot produce a repeated message.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Run `docker compose logs app \| grep update_id \| tail -1` and copy the most recent update payload | You have a JSON payload including an `update_id` |
| 2 | In webhook mode, post that exact payload to the webhook endpoint 10 times with `curl`. In polling mode, run `docker compose exec app wiser inject-update '<the payload>' --times 10` | Every response succeeds. The first prints `accepted`, the other nine print `duplicate` |
| 3 | Run `docker compose exec db psql -U wiser -c "select count(*) from events where update_id = <the id>;"` | The count is exactly `1` |
| 4 | Check Telegram | No new messages arrived from the replays |

**Fails if:** the count is above 1, OR a duplicate reply appears.

---

## Test 3: Unknown Sender Is Rejected

**Proves:** AC-5. Only the allowlisted Telegram user is served.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | From the non-allowlisted account, send `hello` to the bot | It sends normally from the sender's side |
| 2 | Wait 60 seconds | No reply ever arrives |
| 3 | Run `docker compose logs app \| grep -i "not allowlisted" \| tail -5` | A log line records the rejection and names a reason |
| 4 | Run `select count(*) from events where created_at > now() - interval '5 minutes';` | The count does not include the rejected message |

**Fails if:** a reply is sent, OR the message appears in events, OR nothing is logged. A silent drop is a failure, because it is indistinguishable from a bug.

---

## Test 4: Quiet Hours Are Respected

**Proves:** AC-15 and AC-16. This is the test that protects the product from being muted.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Set quiet hours to cover the current time, then `docker compose up -d app` | The container restarts |
| 2 | Send `hello` | **No reply arrives.** This is correct, not a failure |
| 3 | Open the health URL | `outbox_depth` is 1 or more |
| 4 | Run `select status, send_after from outbox order by id desc limit 1;` | Status is `queued` and `send_after` is the end of the quiet window |
| 5 | Set quiet hours back to a window not covering now, and restart | The container restarts |
| 6 | Wait up to 2 minutes | The held reply arrives |

**Fails if:** the reply arrives during step 2, OR it is never delivered after step 5. Held is correct; lost is not.

---

## Test 5: Timer Accuracy Soak

**Proves:** AC-12 under real conditions. The automated test uses a compressed clock; this uses the real one. Run over a full day before the first release.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Run `docker compose exec app wiser seed-timers --count 50 --hours 24` | It prints `{"seeded": 50, "pending_timers": 50}` |
| 2 | Leave it running for 24 hours. Do not restart | Normal operation |
| 3 | Run `docker compose exec app wiser timer-report` | `max_lateness_s` is **under 300**, `pending` is 0, `fired` is 50, and `passes` is true. It exits non-zero if not, so it can be scripted |
| 4 | Cross-check in SQL: `select max(extract(epoch from (fired_at - due_at))), count(*) from timers where status = 'fired';` | Agrees with step 3 |

**Fails if:** maximum lateness is 300 or more, OR any timer never fired, OR any fired twice.

---

## Test 6: Crash Recovery and Lock Release

**Proves:** AC-7, AC-8, and the known gap in QA section 12.5. **Mandatory before the first release**, because it is the only test that proves the advisory lock releases when the process dies. The automated suite cannot prove this.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Set `WISER_FAULT_INJECTION=crash_before_commit` in `.env` and run `docker compose up -d app` | The container restarts. A CRITICAL log line says fault injection is armed |
| 2 | Send 3 messages in quick succession | The app kills itself after claiming the batch and before committing the outcome. `docker compose kill -s SIGKILL app` also works, but hand timing a kill into a sub-second window usually misses, and a test that passes because the crash landed elsewhere proves nothing |
| 3 | Run `select count(*) from pg_locks where locktype = 'advisory';` | The count is `0`. **This is the critical assertion.** Non-zero means the lock survived the crash and the system is deadlocked |
| 4 | Remove `WISER_FAULT_INJECTION` from `.env`, then run `docker compose up -d app` | The container starts with no CRITICAL line. Do this before the 5 minute lease has expired more than a few times: the container restarts itself still armed, each reclaim consumes an attempt, and after `WISER_EVENT_MAX_ATTEMPTS` reclaims the batch dead letters by design, which looks like a failure but is the C1 budget working |
| 5 | Wait up to 6 minutes, check Telegram | **Exactly three replies, one per message.** Not two, not four, and none repeated. The lease is 5 minutes, so the batch is not recovered before then. Corrected 2026-11-18: this step previously said one reply covering the batch, which contradicted test 10 step 9 |
| 6 | Run `select status, count(*) from events group by status;` | No event left claimed. All `done` |

**Fails if:** an advisory lock remains, OR any reply is duplicated, OR any message goes unanswered, OR any event is stuck claimed.

One reply per inbound message is the handler's rule, and test 10 step 9 depends on it. Batching applies to runs, not to replies: all three messages are handled in a single run, which is what step 6 of test 1 and AC-6 check.

Repeat after any change to database connection handling or pooling. Pooling is the most likely way to break lock release without noticing.

---

## Test 7: Ambiguous Send Policy

**Proves:** AC-10. **Read this before running it, because the expected result is counter-intuitive.**

The Bot API gives no way for a bot to read back its own sent messages, so a crash between sending and recording the result leaves an outcome nobody can determine. ADR 0005 chose redelivery over silent loss. **A duplicate message here is a pass, not a failure.**

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Set `WISER_FAULT_INJECTION=crash_after_send` in `.env` and run `docker compose up -d app` | The container restarts. A CRITICAL log line says fault injection is armed |
| 2 | Trigger a reply by sending a message | The message is delivered to Telegram, and the process dies before recording that it was. This is the window nobody can observe from the outside |
| 3 | Remove `WISER_FAULT_INJECTION` from `.env`, then run `docker compose up -d app`, **within 60 seconds of the crash** | It starts with no CRITICAL line. The container restarts itself automatically and comes back still armed, so if you take longer than the 60 second recovery threshold it will re-send and crash again, delivering one extra copy per cycle until you disarm it |
| 4 | Wait up to 2 minutes, then check Telegram | The message arrives. With this fault point it will arrive **twice**, and that is the intended behaviour, not a failure |
| 5 | Run `select status from outbox order by id desc limit 1;` | Status is `sent`, not stuck in `sending`. The recovery threshold is 60 seconds in `sending` |
| 6 | Check the `ambiguous_send_resent` metric | It incremented by 1 |

**Fails if:** the message never arrives at all, OR the row stays in `sending` indefinitely. A duplicate is the designed trade-off: a missed session gets escalated against the user by the nudge policy, which is worse than seeing a lesson twice.

---

## Test 8: Backup and Restore Drill

**Proves:** AC-20. Required by S3, which specifies a restore that has actually been executed.

**Rewritten 2026-11-20 and must be re-run before Phase 2 ships.** ADR 0010 adds a second backed-up artifact, the markdown course files on their own volume. The Phase 1 claim that a `pg_dump` restore recovers everything needed to operate is therefore no longer true, and the previous version of this test would pass while the course narrative was silently lost. Run this after test 11 has created a real course, so there is something in the volume worth restoring.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Note `select count(*) from events;`, `select count(*) from outbox;` and `select count(*) from courses;` | Write all three down |
| 2 | List the markdown course files and note their names and sizes | At least one file, from the course created in test 11 |
| 3 | Run `./backend/scripts/backup.sh` | Two archives are produced, the database dump and the file archive. Neither is empty. The script fails loudly rather than producing an empty archive |
| 4 | Note the timestamps on both archives | They are from the same run. A database restored against files from a different run is the failure this step exists to catch |
| 5 | Restore both into a clean environment, not the live one | Completes without errors, and `restore.sh` still refuses if you point it at the live database |
| 6 | Run the same three counts against the restored database | All three match step 1 |
| 7 | List the restored markdown files | Names and sizes match step 2 |
| 8 | Open the restored course file and compare it against the restored `courses` and `topics` rows | They agree on every shared fact. This is CP-AC-5 verified after a restore rather than only after a write |
| 9 | Point a test instance at the restored environment and start it | It starts and processes normally |
| 10 | Send a test message through the test instance | A reply arrives, and no previously delivered message is resent |

**Fails if:** counts do not match, OR any markdown file is missing or truncated, OR the database and the files disagree, OR the restored instance resends already-delivered messages.

---

## Test 9: Secret Leakage Check

**Proves:** AC-21.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Run `uv run --directory backend python scripts/secret_scan.py` | It prints `secret scan: clean` and exits 0. This is the same check pre-commit and CI run |
| 2 | Run `docker compose logs app \| grep -iE "(token\|key\|password)"` | No real secret appears. Redacted markers are fine |
| 3 | Read the last few rows of `runs` | No secret in any stored payload |
| 4 | Run `git check-ignore -v .env` | Confirms it is ignored |
| 5 | Added 2026-11-20. Run `docker compose logs app \| grep -iE "sk-or-"` | Nothing. The scanner has a named pattern for OpenRouter keys; this checks the running process as well as the repository |
| 6 | Added 2026-11-20, proves MG-AC-13. After a planning session, run `docker compose logs app \| grep -iE "(prompt\|completion\|syllabus)"` and read the stored telemetry properties | No prompt text and no model completion text appears in logs or in any emitted property. The syllabus itself lives in the database and the markdown file, which is where it belongs |

**Fails if:** any real credential appears anywhere. A single occurrence requires rotating that credential. **The bot token is especially sensitive: anyone holding it controls the bot completely.**

---

## Test 10: Webhook Failure and Drain

**Proves:** AC-11, AC-18 and the S5 procedure. **Webhook mode only.** This is the recovery path that justifies implementing both transports, and an untested recovery path is not a recovery path.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Confirm webhook mode: `curl -s "https://api.telegram.org/bot<TOKEN>/getWebhookInfo"` | `url` is set, `pending_update_count` is 0 |
| 2 | Break delivery: stop the app container with `docker compose stop app`, leaving the webhook registered | The endpoint stops responding |
| 3 | Send 5 messages to the bot | They send from your side. No replies |
| 4 | Wait 2 minutes, then run `getWebhookInfo` again | `pending_update_count` is now 5, and `last_error_message` is populated. **Nothing has been lost**: Telegram holds updates for 24 hours |
| 5 | Check the alert inbox | An **email** alert has arrived about webhook delivery failure. It must not be a Telegram message, since Telegram is the failing path |
| 6 | Run `docker compose up -d app` | The container starts |
| 7 | Run the drain: `docker compose exec app wiser drain-webhook`. It performs the whole S5 sequence: getWebhookInfo, deleteWebhook with **no** `drop_pending_updates`, drain through getUpdates, then setWebhook | It prints `pending_before`, `drained`, `accepted` and `duplicates`. Here `drained` is 5 and `duplicates` is 0 |
| 8 | Run `select count(*) from events where created_at > now() - interval '10 minutes';` | Exactly 5 new events. Not fewer, not more |
| 9 | Check Telegram | Exactly 5 replies, one per message |
| 10 | Re-register the webhook and confirm `pending_update_count` is 0 | Back to normal operation |

**Fails if:** fewer than 5 events are recovered, OR any is duplicated, OR the alert arrived over Telegram instead of email, OR no alert arrived at all.

**The 24 hour limit is real.** If a webhook stays broken for more than a day, pending updates are discarded by Telegram and are genuinely unrecoverable. That is why step 5 exists.

---

# Phase 2: Planning a Course

Tests 11 to 15 cover the model gateway, the course planner and the material
researcher. Run them in order. Test 11 creates the course that test 8, the
rewritten backup and restore drill, depends on, so run test 8 after it rather
than before.

Tests 11, 12 and 13 plan real courses and have a bill attached. Test 14 lowers
the ceiling first so it stops early. Test 15 can be run against the fake
gateway and cost nothing, except for its step 7, and the steps say so.

---

## Test 11: Course Setup, End to End

**Proves:** CP-AC-1, CP-AC-4, CP-AC-5, CP-AC-8, CP-AC-9, CP-AC-10, MG-AC-1, MG-AC-3, MR-AC-10. The single most important manual test in this phase.

Use your narrow concept, the one you expect to plan inside two weeks.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Confirm the real keys are loaded: `docker compose logs app \| grep -i critical` | Nothing about a fake gateway or a fake search adapter. If you see one, the test is measuring a fake and will pass for the wrong reason |
| 2 | Start setup from Telegram with the documented command | The agent replies asking for the first thing it needs. One question, not four |
| 3 | Answer it | It asks the next question |
| 4 | **Before answering the third question, restart the app:** `docker compose restart app` | Wait for it to come back |
| 5 | Answer the third question as if nothing happened | It accepts the answer and asks the fourth. It does **not** start over. This is CP-AC-1 |
| 6 | Answer the fourth | The agent says it is planning, and work begins |
| 7 | While it is planning, send an unrelated message such as "how long will this take" | You get an answer **before** the syllabus arrives. This is CP-AC-9, and it is the whole justification for the step machine |
| 8 | Wait for the syllabus | It arrives with a timeline, topics, subtopics and a read list |
| 9 | Open three links from the read list | All three resolve and are on the topic. A dead link here is MR-AC-1 failing |
| 10 | Check whether any topic is named as having no material | If so, that is correct behaviour, not a failure. Note which ones |
| 11 | Reply `/approve` | The agent confirms the course is set |
| 12 | Run `select id, status, duration_ms from runs order by started_at desc limit 20;` | Every `duration_ms` is under 120000. This is CP-AC-8 |
| 13 | From the same rows, compute the gap between each run finishing and the next starting | The median gap is under 10 seconds. This is CP-AC-10. A median near 30 seconds means handoff fell back to the scheduler tick |
| 14 | Run `select model, tokens_in, tokens_out, cost_usd from runs where cost_usd is not null;` | Rows are present, the model is the one you configured, and the costs are small but non-zero. This is MG-AC-1 and MG-AC-3 |
| 15 | Read the markdown course file and compare it against the `courses` and `topics` rows | They agree on every fact they share. This is CP-AC-5 |
| 16 | Note the total cost of the whole session | Write it down. It is the first real data point for whether the 2 USD ceiling is sensible |

**Fails if:** intake restarts after the restart in step 4, OR your message in step 7 is answered only after the syllabus, OR any run exceeds 120 seconds, OR any read list link is dead, OR the two stores disagree, OR the cost columns are null.

---

## Test 12: The Three Week Warning

**Proves:** CP-AC-2, CP-AC-3, and the band calibration recorded in section 12.5 of the material-researcher plan.

Use your deliberately oversized concept. You will run setup three times, once per path, abandoning between runs.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Start setup with the oversized concept and complete intake | The agent warns that it estimates more than three weeks and offers three choices |
| 2 | Read the warning | It names an estimate and offers narrowing, splitting and proceeding. A warning that does not offer all three is a partial implementation |
| 3 | Choose **narrow** | It proposes a concrete narrower concept, not a request that you narrow it yourself |
| 4 | Accept the narrowed concept and let it plan | A syllabus arrives that plausibly fits two weeks |
| 5 | Abandon the course | State is cleared. Confirm with `select count(*) from courses where status = 'active';` returning 0 |
| 6 | Repeat steps 1 and 2, then choose **split** | It proposes a sequence of shorter courses and plans only the first |
| 7 | Confirm the rest are recorded as suggestions, not scheduled | No timers exist for the later courses |
| 8 | Abandon, repeat steps 1 and 2, then choose **proceed anyway** | Planning continues on the full concept |
| 9 | Run `select * from courses order by created_at desc limit 1;` and look for the acknowledgement | It is recorded. This is CP-AC-3, and it is what lets a later review tell a deliberate override from a missing estimate |
| 10 | **Band calibration.** For one topic, pull the research rows and read the scores, decisions and reasons | Compare the accepts and rejects against your own judgement of the links |
| 11 | Record your verdict | If the bands disagree with a sensible human reading, the four values in ADR 0006 parameter 19 move and that ADR is amended. Until this step has been done, treat the bands as provisional |

**Fails if:** the warning does not appear for a concept you know is large, OR any of the three paths is missing or does nothing, OR proceeding is not recorded, OR splitting schedules more than the first course.

---

## Test 13: Approval, Revision and Abandonment

**Proves:** CP-AC-6, CP-AC-7, CP-AC-13, CP-AC-14, CP-AC-17 (advisory).

Run this against a fresh setup. It costs one syllabus plus three revisions.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Plan a course and wait for the syllabus | It arrives, and the message documents `/approve` and `/revise` |
| 2 | Reply with plain text: `looks good` | It is treated as approval. This is CP-AC-6 |
| 3 | Abandon, plan again, and this time reply `yes but can we go deeper on the second topic` | It does **not** silently approve. It either asks a clarifying question or treats it as a revision. Either is a pass; a silent approval is a failure |
| 4 | Send `/revise add more practical exercises` | A revised syllabus arrives as a new version |
| 5 | Run `select version, status from syllabus_versions order by version;` | The previous version is marked superseded and is still present. Nothing was edited in place |
| 6 | Revise twice more | Both succeed |
| 7 | Revise a fourth time | Refused, with an ask to approve what exists or start over. This is CP-AC-7 |
| 8 | Abandon the course | Confirm no active course, no pending timers for it, and no pending continuation event in `events` |
| 9 | Start two course setups without finishing the first | The second is refused with an explanation. This is CP-AC-14 |
| 10 | **Advisory.** Plan a course, present the syllabus, and leave it unanswered for 24 hours | One reminder arrives. At 72 hours it expires. A failure here does not block the release |

**Fails if:** an ambiguous reply is treated as approval, OR a revision edits in place rather than superseding, OR the cap is not enforced, OR abandoning leaves an active course or a pending timer, OR a second concurrent course is allowed.

---

## Test 14: Spend Ceiling, Pause and Resume

**Proves:** MG-AC-6, MG-AC-7, MG-AC-8.

This path will almost never execute in production at a 2 USD ceiling, which is exactly why it must be exercised deliberately. Lower the ceiling first so the test is cheap.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Set the per-course ceiling to a few cents in `.env` and restart | The health endpoint reports the new ceiling |
| 2 | Start a course setup and let it plan | Planning stops partway |
| 3 | Read the Telegram message | It says the budget was reached, and it says what has been built so far. A bare error message is a failure |
| 4 | Check the health endpoint | It reports the refusal and today's spend |
| 5 | Confirm nothing was sent to the provider after the refusal: `docker compose logs app \| grep -ic "openrouter"` before and after | The count does not increase. The refusal happens before dispatch, not after. This is MG-AC-6 |
| 6 | Issue the resume | The ceiling for that course is raised, and planning continues **from the step that was refused**, not from the beginning |
| 7 | Confirm the syllabus completes | It arrives, and the course is intact |
| 8 | Issue resume again on a course that is not paused | Refused with an explanation, not a silent ceiling raise |
| 9 | Lower the daily alert threshold below today's spend and restart | Exactly one email arrives, and no more however many calls follow. This is MG-AC-8 |
| 10 | **Restore the real values in `.env` and restart** | Confirm the health endpoint shows 2 USD and 5 USD again |

**Fails if:** the refusal happens after dispatch, OR resume restarts planning from the beginning, OR more than one daily alert arrives, OR you leave the test values in `.env`.

---

## Test 15: Crash Recovery During Planning

**Proves:** CP-AC-11, CP-AC-12, MG-AC-5.

Uses `WISER_FAULT_INJECTION`, exactly as tests 6 and 7 do. **Set it, run the test, then unset it and restart.** An armed process logs a CRITICAL line at startup.

This test can run against the fake gateway and cost nothing, except for step 7, which needs a real call to produce a real cost.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Set `WISER_FAULT_INJECTION=crash_mid_step` and restart | A CRITICAL line appears at startup |
| 2 | Start a course setup and let it reach planning | The process dies partway through a step |
| 3 | Run `docker compose up -d app` | It restarts |
| 4 | Wait for planning to complete | The syllabus arrives |
| 5 | Run `select count(*) from courses;` and count the syllabus messages in Telegram | Exactly one course and exactly one syllabus message. Not two, and not zero. This is CP-AC-11 |
| 6 | Check for duplicate topic rows | None |
| 7 | With the real gateway, repeat steps 1 to 3 and then query the spend rows | The call made before the crash **is recorded**, even though its run never committed. This is MG-AC-5, and it is what stops a crash loop from spending past the ceiling invisibly |
| 8 | Set `WISER_FAULT_INJECTION=crash_after_markdown` and restart | A CRITICAL line appears |
| 9 | Start a setup, let it die after a markdown write | Note the file on disk and its contents |
| 10 | Restart and let planning finish | The file is overwritten by the retry. Its earlier contents are gone, and nothing ever read them as authoritative. This is CP-AC-12 |
| 11 | Compare the final file against the database rows | They agree |
| 12 | **Unset `WISER_FAULT_INJECTION` and restart** | No CRITICAL line at startup |

**Fails if:** two courses or two syllabus messages result, OR the pre-crash spend is not recorded, OR an orphaned markdown file survives as authoritative, OR you leave fault injection armed.

---

## Test 16: Calendar Connection and Slot Picking

**From Phase 5, steps 2 to 4 and 8 to 11 are superseded by test 44**, which connects through the dashboard and Composio (ADR 0023). Steps 1 and 5 to 7 still describe slot picking and are repeated in test 44.

**Proves:** SP-AC-1, SP-AC-2, SP-AC-3, SP-AC-5, SP-AC-10, SP-AC-11, SP-AC-13, and the token lifetime decision in ADR 0015.

Run this on your laptop or wherever a browser can reach `127.0.0.1` on the machine running the command.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | With no calendar connected, run `docker compose exec app wiser next-slots` | Seven picks, each at 19:00 and each marked as the fixed slot. This is SP-AC-1 |
| 2 | Run `uv run --directory backend wiser connect-calendar` | A browser opens on Google's consent screen |
| 3 | Read the permission Google is asking for | It asks only to see your availability (free and busy). It does **not** ask to see, edit or download events. This is SP-AC-11. Anything broader is a failure |
| 4 | Grant it | The command prints that the calendar is connected and exits |
| 5 | Run `next-slots` again with nothing booked between 18:00 and 21:00 tomorrow | Tomorrow's pick is 18:00, marked as from the calendar |
| 6 | Create a busy event tomorrow from 18:00 to 19:00, then run `next-slots` | Tomorrow's pick is 19:00. This is SP-AC-2 |
| 7 | Change the event to cover 18:00 to 21:00, then run `next-slots` | Tomorrow's pick is 19:00 and marked as the fixed slot, because nothing in the window is free. This is SP-AC-3 |
| 8 | Query the calendar connection row in Postgres | The stored token is unreadable ciphertext. Search the app logs for the first ten characters of anything resembling a token: nothing. This is SP-AC-10 |
| 9 | Eight days after step 4, run `next-slots` again | Picks still come from the calendar. If they fall back with a reconnect message, the OAuth app was left in Testing status, which ADR 0015 forbids |
| 10 | Revoke Wiser's access from your Google account's security page, then run `next-slots` on each of three days | Picks fall back to the fixed slot. Over the three days you receive **exactly one** Telegram message asking you to reconnect, and one alert email. This is SP-AC-5 |
| 11 | Reconnect, then run `wiser disconnect-calendar` | The command confirms. Wiser no longer appears in your Google account's connected apps, and `next-slots` shows the fixed slot again. This is SP-AC-13 |

**Fails if:** the consent screen asks for more than availability, OR any pick ignores a busy block, OR the token is readable in the database or a log, OR you receive more than one reconnect message, OR picks stop using the calendar within eight days of connecting.

---

## Test 17: Grader Agreement Gate

**Proves:** QE-AC-12, PRD section 8.2. **Release blocking.**

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Confirm the real gateway is loaded: `docker compose logs app \| grep -i critical` | Nothing about a fake gateway |
| 2 | Open the hand-labelled set and confirm it has 20 answers, about 7 correct, 7 partial and 6 wrong, across both free-text formats and at least three topics | The labels were written before the grader ever saw them |
| 3 | Run `docker compose exec app wiser grade-eval` | It prints each answer's human label beside the grader's band and feedback, then a summary |
| 4 | Read the summary | Agreement on at least **17 of 20**. Note the agreement per band too |
| 5 | Read every disagreement | For each, decide whether the grader or the label was wrong. If the label was wrong, fix it and rerun. Never fix a label to make the number pass |
| 6 | Read three feedback texts at random | Each says what was right, what was missing and gives a short explanation, in plain language |
| 7 | Note the cost printed by the command | Write it down |

**Fails if:** fewer than 17 of 20 agree after honest label review, OR any grader output is a band without feedback, OR the run used a fake gateway.

---

## Test 18: A Compressed Course, End to End

**Proves:** SE-AC-1 to SE-AC-4, SE-AC-13, SE-AC-14, SE-AC-17, SE-AC-18, SE-AC-25 (advisory), QE-AC-1, QE-AC-2, QE-AC-4, ML-AC-1, ML-AC-3, ML-AC-4, and the per-session cost estimate in ADR 0012. The single most important manual test in this phase.

Use your three-study-day concept. With the calendar disconnected, check-ins land at 19:00. To avoid waiting for evenings, the clock offset may be used between days; within a session, use real time.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Confirm no fakes are loaded: `docker compose logs app \| grep -i critical` | Nothing about a fake gateway, fake search or fake memory adapter |
| 2 | Plan the course from Telegram and `/approve` it | The approval confirms the course. Note the time |
| 3 | Check the scheduled check-in | Exactly one, on the next study day in your local timezone, at 19:00. Not in the past. This is SE-AC-1 |
| 4 | When the check-in arrives, read it | It names the day (1 of 3), the topic and about how long it takes, and asks if you are ready. Nothing else follows |
| 5 | Reply "hmm" | Nothing more is sent. The session waits. This is SE-AC-2 |
| 6 | Reply "ready" | A short lesson arrives, with a link. Open the link: it is the read list source for this topic. This is SE-AC-3 |
| 7 | Read the first question | Multiple choice with lettered options |
| 8 | Answer with the lowercase letter of the right option | Feedback marks it correct, then the next question arrives. The feedback arrives before the next question, never after. This is SE-AC-4 and QE-AC-4 |
| 9 | For the explain-it-back question, send your answer as **two messages, the second within 3 seconds of the first** (type both, then send them back to back) | One piece of feedback that grades both messages together. This is SE-AC-13. A second message sent more than 3 seconds later is handled separately by design |
| 10 | For the applied question, give a deliberately half-right answer | Feedback says partly correct, names what was missing, and explains |
| 11 | Note the time between each free-text answer and its feedback | Write the times down. Under 30 seconds is the target. This is SE-AC-25, advisory |
| 12 | After the session closes, ask "what is the difference between X and Y?" about the topic | An answer drawn from the reading. Then `/status` shows the session as completed and the next check-in unchanged. This is SE-AC-17 |
| 13 | Open the markdown course file | One session block and one reported block for day 1, each with a marker. Their scores and dates match the database. This is ML-AC-1 and ML-AC-3 |
| 14 | Run `select kind, fact from learner_facts where course_id = <course id> and forgotten_at is null;` | One misconception row from the partial answer in step 10 |
| 15 | Complete days 2 and 3 the same way | On day 2, the lesson or the feedback takes account of day 1's misconception without being asked. One review of day 1's topic follows day 2's three questions. On day 3, up to two reviews follow: day 2's topic, plus day 1's again only if its review on day 2 was answered wrong |
| 16 | After day 3 | Exactly one closing message: 3 of 3 sessions completed, the average score, and how each topic stands. This is SE-AC-18 |
| 17 | Query `runs` for the whole course | Every duration is under 120000 ms. This is SE-AC-14 |
| 18 | Total the run budget spend and divide by three | Write down the cost per session. ADR 0012 estimated 0.10 to 0.14 USD uncached. A figure far above that is a finding for the ADR, not a test failure |

**Fails if:** a check-in is scheduled in the past, OR anything follows a check-in before "ready", OR a question arrives before the previous feedback, OR two quick messages are graded separately, OR any run exceeds 120 seconds, OR the course file and database disagree, OR the course closes more than once.

---

## Test 19: Commands and Routing During a Course

**Proves:** SE-AC-7 to SE-AC-12, SE-AC-24 (advisory).

Needs a live course with sessions remaining. A fresh compressed course is fine.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | While a quiz question is open, send `/status` | A status reply naming the study day, the open session, the next check-in, and projected against approved end dates. The question stays open, and `/status` was **not** graded as an answer. This is SE-AC-11 |
| 2 | Still with the question open, send "no, actually let me start over" | Graded as an answer to the open question. The course, the session and your earlier answers are all still there. This is SE-AC-12 |
| 3 | Send `/stop` | Not an abandon. You get the list of course commands, which names `/endcourse`, and the course is unchanged |
| 4 | Send `/timer 1` | The Phase 1 timer behaviour, unchanged |
| 5 | Send `/skip` | The session closes as skipped, and no more of its questions arrive. This is SE-AC-9 |
| 6 | When the next check-in arrives, send `/later` before replying ready | A new time is confirmed, later today or on the next study day. At that time the check-in arrives again. This is SE-AC-8 |
| 7 | Send `/pause` | Pause is confirmed |
| 8 | Set the clock offset forward 48 hours and restart | No check-in arrives during the paused interval. This is SE-AC-7 |
| 9 | Send `/resume` | Resume is confirmed with the next check-in time. `/status` shows the projected end date moved by the pause length, while the approved end date is unchanged (a pause never moves it; only an approved re-plan does, from Phase 4) |
| 10 | Unset the clock offset and restart | No CRITICAL line at startup |

**Fails if:** a command is graded as an answer, OR any reply clears or rewinds the course, OR `/stop` abandons the course, OR a check-in arrives while paused, OR the approved end date changes without an approved re-plan.

---

## Test 20: Holds, Slides and Reviews Over Time

**Proves:** SE-AC-6, SE-AC-27, QE-AC-8, QE-AC-9.

Uses the clock offset. Needs a course with at least two sessions left and at least one topic already completed.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Let a check-in arrive and do **not** reply | The session stays open |
| 2 | Set the clock offset forward 24 hours and restart | No second check-in arrives. The open session is still the one waiting. `/status` shows the projected end date one day later and the approved end date unchanged. This is SE-AC-6 |
| 3 | Reply "ready" and complete the session | It completes normally. The next check-in is scheduled for the next study day after today, not after the original date |
| 4 | In the next session, count the reviews after the three new questions | At most two. If more topics were due, the rest appear in the following session, oldest first. This is QE-AC-9 |
| 5 | Answer one review wrong and one right | Feedback for each |
| 6 | Advance the offset by one day and restart | The topic answered wrong is reviewed again in the next session |
| 7 | Advance the offset by two days and restart | The topic answered right is reviewed now, not before. This is the Leitner interval in QE-AC-8 |
| 8 | Run `select session_index, status, started_at, missed from learning_sessions where course_id = <course id> order by session_index;` | The session left unanswered in step 1 and started in step 3 has `missed` true. Every session started on the day its check-in first arrived has `missed` false. A session still open and never started has no value. Nothing else about the course changed because of the flag. This is SE-AC-27 |
| 9 | Unset the offset and restart | No CRITICAL line |

**Fails if:** a second check-in arrives while one is open, OR the approved end date moves without an approved re-plan, OR more than two reviews appear in one session, OR a review arrives earlier or later than its interval, OR the missed flag disagrees with the day each session was started.

---

## Test 21: Quiet Hours During a Session

**Proves:** SE-AC-16, ADR 0014.

To avoid waiting until 22:00, temporarily set `WISER_QUIET_HOURS_START` to about 20 minutes from now and restart. Restore it at the end.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Start a session so that a quiz question is open when quiet hours begin | The question is open |
| 2 | Two minutes after quiet hours start, answer the question | Feedback arrives within a minute, inside quiet hours. In the outbox, that row is flagged exempt |
| 3 | Make grading late: set `WISER_OPENROUTER_BASE_URL` to an unreachable address and restart, answer the next free-text question, wait 16 minutes, then restore the real address and restart | Grading completes after the 15 minute window has passed, so its feedback is **held** until quiet hours end. In the outbox, that row is held and not flagged exempt |
| 4 | Arrange for a check-in timer to fall due inside quiet hours (offset or a scheduled check-in) | The check-in is held until the window ends. This is never exempt |
| 5 | Restore `WISER_QUIET_HOURS_START` and restart | Startup shows the normal window |

**Fails if:** feedback to a fresh answer is held overnight, OR a check-in is delivered inside quiet hours, OR any non-exempt row is sent inside the window.

---

## Test 22: Learner Memory and mem0 Outage

**Proves:** ML-AC-4, ML-AC-5, ML-AC-6, ML-AC-7, ML-AC-11, ML-AC-12 (advisory).

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | During a session, send "please use more worked examples" | Acknowledged. `select id, fact from learner_facts where kind = 'preference' and forgotten_at is null;` shows the new row |
| 2 | In the mem0 dashboard, find the memory for that preference | Present, with Wiser's fact id in its metadata |
| 3 | Send `/memory` | A list of what Wiser remembers, by kind. Advisory |
| 4 | Set the mem0 key in `.env` to an invalid value and restart | Startup succeeds. An invalid key cannot be detected until the first call. (An **empty** key would log a CRITICAL line at startup instead, which is ML-AC-9) |
| 5 | Complete a session with one wrong answer | The session completes normally. The log shows a memory authorisation error at the first mem0 call, and a new `misconception` row exists in `learner_facts` with `synced_at` empty |
| 6 | Restore the real key and restart, then wait two minutes | The fact's `synced_at` is now set, and it appears in the mem0 dashboard exactly once. This is ML-AC-7 |
| 7 | Check the request log for one mem0 add | It carries `infer: false`. This is ML-AC-5 |
| 8 | Send `/forget` for the preference from step 1 | Its `learner_facts` row now has `forgotten_at` set (the row is kept), the drain then sets `mem0_deleted_at`, and it is gone from the mem0 dashboard. `/memory` no longer lists it. Later lessons no longer reflect it. This is ML-AC-11 |

**Fails if:** a session waits on or fails because of mem0, OR a fact is lost or appears twice in mem0, OR any add is sent without `infer: false`, OR a forgotten fact is still live in `learner_facts` or present in mem0.

---

## Test 23: Run Budget Pause and Resume

**Proves:** SE-AC-15, ADR 0012.

Lower `WISER_COURSE_RUN_CEILING_USD` (the setting is named at implementation) to a value just above what the course has already spent, and restart.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Start a session | Within a step or two the ceiling is reached |
| 2 | Read Telegram | One message says the course is paused because of its running budget, and how to resume |
| 3 | Check the course row | Status paused, pause reason `spend` |
| 4 | Query the spend ledger | Every Phase 3 call carries the run scope. None carries the planning scope, and planning spend is unchanged |
| 5 | Send `/resume` | Resume is confirmed. The raised ceiling is stored on the course, and the session continues where it stopped |
| 6 | Restore the ceiling setting and restart | Normal startup |

**Fails if:** spend continues past the ceiling, OR any session call lands on the planning scope, OR the session restarts from the beginning after `/resume`.

---

## Test 24: Crash Recovery During a Session

**Proves:** SE-AC-5, QE-AC-7, ML-AC-1, ML-AC-7.

Uses `WISER_FAULT_INJECTION`, exactly as tests 6, 7 and 15 do. **Set it, run the test, then unset it and restart.**

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Set `WISER_FAULT_INJECTION=crash_mid_step` and restart | CRITICAL at startup |
| 2 | Reply "ready" to a check-in | The process dies while writing the lesson |
| 3 | `docker compose up -d app` and wait | Exactly one lesson arrives. Not two |
| 4 | Answer a free-text question | The process dies during grading |
| 5 | Restart and wait | Exactly one feedback message. In the database, the answer has exactly one grade. This is QE-AC-7 |
| 6 | Set `WISER_FAULT_INJECTION=crash_after_markdown`, restart, and finish the session | The process dies after writing the course file |
| 7 | Restart and wait | The course file has exactly one block for this session, not two. This is ML-AC-1 |
| 8 | Set `WISER_FAULT_INJECTION=crash_after_memory_sync`, restart, and give a wrong answer | The process dies just after mem0 accepts the fact |
| 9 | Restart and wait two minutes | The fact appears in the mem0 dashboard **once**, and is marked synced. This is ML-AC-7 |
| 10 | **Unset `WISER_FAULT_INJECTION` and restart** | No CRITICAL line |

**Fails if:** any message, grade, course file block or mem0 memory is duplicated or lost, OR you leave fault injection armed.

---

## Test 25: Backup and Restore After Phase 3

**Proves:** ML-AC-13, and the restore obligations in ADRs 0010, 0013 and 0015.

Follow test 8's procedure on a course that has completed at least one session and has a calendar connected, then check the extra items below.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Run test 8 steps 1 to the restore | The database and the course file archive restore from the same run |
| 2 | Compare `select count(*) from learner_facts;` before and after | Identical |
| 3 | Open the restored course file | Its session blocks match the restored `learning_sessions` rows |
| 4 | Run `wiser next-slots` | Picks come from the calendar, so the restored token decrypts with the production key. **From Phase 5 there is no token; this step is superseded by test 47 step 4** |

**Fails if:** facts are missing, OR the course file and database disagree after restore, OR the restored token will not decrypt.

---

## Test 26: Ending a Course Early

**Proves:** SE-AC-26, ML-AC-14 (advisory). **Ends the course, so run it last on a course you no longer need.**

Needs a live compressed course with at least one session left, the real gateway, and a preference recorded during the course (send "please use more worked examples" during any session if test 22 removed the earlier one).

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | With a quiz question open, send `/endcourse` | Wiser says what will end and asks you to reply "yes" within 10 minutes to confirm. The question stays open |
| 2 | Answer the open question normally | The answer is graded as usual. The end request is cancelled, and `/status` shows the course still live |
| 3 | Between sessions (no question open), send `/endcourse`, wait 11 minutes, then send "yes" | Nothing ends. `/status` shows the course still live. The late "yes" is treated as ordinary chat |
| 4 | Send `/stop`, then `/abandon` | Each returns the list of course commands, naming `/endcourse`. The course is unchanged |
| 5 | Make grading slow: set `WISER_OPENROUTER_BASE_URL` to an unreachable address and restart. In the next session, answer a free-text question | You are told feedback is delayed |
| 6 | Send `/endcourse`, then "yes" | Exactly one closing message, reporting sessions completed against planned and saying a new course can be started |
| 7 | Restore the real address, restart, and wait two minutes | No feedback for the answer from step 5 ever arrives. No grade row exists for it, and the course file has no entry for it |
| 8 | Run `select status from courses where id = <course id>;`, `select session_index, status from learning_sessions where course_id = <course id> order by session_index;` and `select count(*) from timers where kind = 'session' and status = 'pending' and payload->>'course_id' = '<course id>';` | The course is abandoned. The session from step 5 is abandoned, neither completed nor skipped. No pending `session` timer remains for this course. The course file ends with one closing entry |
| 9 | Send `/status`, then `/endcourse` | No course is running, and there is nothing to end |
| 10 | Run `select kind, fact from learner_facts where kind = 'preference' and forgotten_at is null;` | The preference rows from this course are still there |
| 11 | Plan and approve a new small course, then start its first session | Planning works normally, so the ended course no longer blocks a new one. The first lesson reflects the earlier preference (for example, it leads with a worked example). The previous course's misconceptions are not mentioned. This is ML-AC-14, advisory |

**Fails if:** anything ends without the "yes" reply, OR a "yes" after the window ends the course, OR `/stop` or `/abandon` ends the course, OR feedback, a grade or a course file entry appears for the in-flight answer after the ending, OR a `session` timer survives for the ended course, OR a new course cannot be planned afterwards.

---

## Test 27: Fire-Time Re-Check of a Picked Slot

**Proves:** SP-AC-15. **Release blocking** since 2026-11-21, when the re-check became a Must.

Needs a live course with the calendar connected, and a check-in already scheduled for this evening from the calendar (check with `/status` in the morning). Uses real time, not the clock offset, because the calendar's busy times are real.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | In the morning, send `/status` and note this evening's check-in time, for example 18:00 | The time is inside 18:00 to 21:00 |
| 2 | Create a busy event covering that time and the next hour (for example 18:00 to 19:00), leaving later time in the window free | Nothing changes yet. The pick was made earlier, so it still names 18:00 |
| 3 | Wait until the noted time | No check-in arrives at the busy time |
| 4 | Wait until the busy event ends | The check-in arrives at the first free fit after it, 19:00 in the example. The log shows a re-check pick that moved the check-in |
| 5 | On the next study day, after the morning pick, create a busy event covering the whole 18:00 to 21:00 window | No free fit exists, so the check-in arrives at its planned time, as specified. It is never moved past 21:00 or into quiet hours |
| 6 | Delete both test events | Later picks return to normal |

**Fails if:** the check-in arrives inside a busy block that existed when it fired while a later free fit was available, OR a re-check moves a check-in outside the window or into quiet hours, OR the check-in never arrives.

---

## Test 28: Active Days Per Week in Intake

**Proves:** course-planner v2 CP-AC-18, CP-AC-20, CP-AC-22, CP-AC-23, CP-AC-25 and CP-AC-26 against the real model. A Phase 2 test, numbered here because it was added after Phase 3's tests.

Needs the real OpenRouter key, as tests 11 to 15 do. Each setup costs a few cents.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Send `/setup CSS grid layout`, answer "beginner", then answer the goal with "build a page layout, weekdays only" | The minutes question is asked next. Nothing about days is asked |
| 2 | Answer "1 hour a day" | Planning starts |
| 3 | Read the syllabus header | It says "5 days a week, about 60 minutes a day", and the weeks figure matches the dates. Each topic shows a study day and a date |
| 4 | `/approve`, then query `select estimated_days, active_days, start_date, estimated_end_date from courses` | `active_days` is 5. The end date is about 7/5 of the estimate later than the start, rounded up |
| 5 | Open the course file | "Time per day: 60 minutes, 5 days a week" and "N study days over M days" |
| 6 | `/cancel` is not possible on an approved course, so set up the next one after the course ends, or on a fresh database. Send `/setup CSS grid layout`, "beginner", "build a page layout", then "5 hours a week" | 43 minutes a day and 7 days a week, because no days were stated |
| 7 | Repeat with "5 hours a week, weekdays" at the minutes question | 60 minutes a day and 5 days a week |
| 8 | Repeat with "No days off, about an hour" at the minutes question | 60 minutes and 7 days, and no earlier answer is cleared |

**Fails if:** a question about days is asked, OR days stated in the goal reply are lost, OR a weekly total is refused, OR the syllabus, the course row and the file disagree about active days or the end date, OR a reply beginning "No" clears intake.

---

# Phase 4: Accountability

Tests 29 to 36 cover Phase 4: nudges and the automatic `missed` pause, the weekly summary and re-plan, and the material verifier. They spend real money only where a step says so: the nudge model line, the re-plan proposal, the classifiers and source grading, each a cent or less per call.

## Test 29: Nudges Over Three Days

**Proves:** NP-AC-1, NP-AC-6, NP-AC-7, NP-AC-16 (advisory).

Uses the clock offset on a fresh compressed course, with quiet hours at the default 22:00 to 08:00.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Let the first check-in arrive (note its time, for example 19:00) and do **not** reply | The session stays open |
| 2 | Set the clock offset forward 2 hours and restart | Nudge 1 arrives, naming the session number and topic, with one line about the topic. It is gentle |
| 3 | Run `select level, policy_id, sent_at, dropped_reason, model_line_used from nudges where course_id = <course id> order by id;` | One row: level 1, policy `escalating-daily-v1`, sent, `model_line_used` true |
| 4 | Set the offset so it is the next day, inside the 18:00 to 21:00 window, and restart | Nudge 2 arrives, firmer than nudge 1. No nudge arrived overnight |
| 5 | Do the same for the day after | Nudge 3 arrives, the firmest, and says the course will pause at the end of the day if the session is not picked up |
| 6 | Read the three nudges together | The model line is about the topic each time, and the firmness rises without hostility. This is NP-AC-16, advisory |
| 7 | Unset the offset and restart. On a new course, wait for a check-in that arrives at 21:30 or later (use `/later` if needed), do not reply, and check the `nudges` table after 22:00 | Nudge 1 is not sent. Its row records a drop reason. This is NP-AC-6 |

**Fails if:** a nudge arrives inside quiet hours, OR a fourth nudge arrives, OR a nudge arrives on the wrong day, OR the log disagrees with what arrived, OR a dropped nudge 1 is sent anyway.

---

## Test 30: The Missed Pause and Resume

**Proves:** NP-AC-2, NP-AC-3, NP-AC-12, WR-AC-13.

Continues from test 29 step 5, or repeats steps 1 to 5 on a fresh compressed course.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Set the offset to just after midnight at the end of day 3 and restart | Nothing arrives during quiet hours |
| 2 | Set the offset to 08:05 the same morning and restart | One message: the course is paused because three days passed without progress, and `/resume` restarts it |
| 3 | Run `select paused_reason from courses where id = <course id>;` and `select kind, count(*) from timers where status = 'pending' and payload->>'course_id' = '<course id>' group by kind;` | `missed`. No pending `session`, `nudge` or `replan` timer |
| 4 | Send `/status` | The course is paused, and the approved end date has not moved |
| 5 | Send `/resume` | Resume is confirmed. At the next slot the waiting check-in is sent again |
| 6 | Shortly after, read the next message | A re-plan proposal fitted to the remaining days, naming `/approve`. The course is already running; nothing waits on approval |
| 7 | Reply "ready" to the check-in, then answer the first question | The session proceeds. Over the next 2 hours (offset forward), no nudge arrives, because progress stopped the cadence. This is NP-AC-3 |
| 8 | On another course, `/pause` and then `/resume` | No check-in is re-sent and no re-plan is proposed. A learner resume is unchanged |
| 9 | Unset the offset and restart | No CRITICAL line |

**Fails if:** the pause notice arrives inside quiet hours, OR a timer survives the pause, OR `/resume` from `missed` does not re-send the waiting step, OR the course waits on approval before resuming, OR a nudge follows progress, OR a learner resume proposes a re-plan.

---

## Test 31: The Weekly Summary and Re-plan

**Proves:** WR-AC-1, WR-AC-3, WR-AC-7, WR-AC-11, WR-AC-12, WR-AC-19, WR-AC-21 (advisory).

Needs a normal two-week course and the real gateway. Costs a few cents.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Run `docker compose exec app wiser dev-seed-progress --course <course id> --sessions 7 --band wrong` | A CRITICAL line, then the command reports seven sessions seeded and the approval back-dated. The weekly message falls due |
| 2 | Wait for the next slot (at most a few minutes if inside the window) | One message: the summary (sessions completed against planned, the score this week, weak topics, days missed) and a proposed re-plan naming `/approve` |
| 3 | Read the proposal | It moves only remaining topics, names only topics the summary called weak, and moves the end date by at most 3 days. Its explanation matches the change. This is WR-AC-21, advisory |
| 4 | Set the offset forward 25 hours and restart | One reminder, naming `/approve`. Forward another day: no second reminder |
| 5 | Send `/approve` | A message listing exactly what changed |
| 6 | Run `select estimated_days, estimated_end_date, first_estimated_days, first_end_date, syllabus_version, review_cap from courses where id = <course id>;` | The latest values changed, the first values did not, the end date is at most 3 days past the first, and `review_cap` is 3 |
| 7 | Open the course file | One new entry recording the re-plan |
| 8 | In the next session, count the reviews | Up to three, and the weak topics come back first |
| 9 | Set `WISER_ENVIRONMENT=production`, restart, and run the seed command again | It refuses to run. Restore the environment and restart |

**Fails if:** the summary and proposal arrive separately, OR more than one reminder is sent, OR the end date moves more than 3 days past the first approval, OR the first values change, OR the seed command runs in production.

---

## Test 32: Re-plan Approval Routing

**Proves:** WR-AC-8, WR-AC-9, P4-AC-2.

Needs a course with a re-plan proposal pending (seed as in test 31, or follow test 30) and the real gateway.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | With a proposal pending and a check-in waiting, reply "yes" | The session starts. The proposal is still pending |
| 2 | With a quiz question open, reply "sounds good" | Graded as an answer to the question. The proposal is still pending |
| 3 | Between sessions, reply "sounds good" | The re-plan is applied, with the list of changes |
| 4 | Seed a second proposal. Between sessions, reply "no thanks, keep it as it is" | The proposal is declined and nothing changes |
| 5 | Between sessions, reply "how did I do this week?" | Answered as a normal question or chat. Nothing is approved |
| 6 | With nothing pending, send `/approve` | Wiser says there is nothing to approve |
| 7 | Run `select trigger, status from replan_proposals where course_id = <course id> order by id;` | One `approved`, and one `lapsed` (the declined one). None `pending` |

**Fails if:** "yes" at a check-in approves a re-plan, OR an answer to a quiz question approves a re-plan, OR an unrelated message is read as approval.

---

## Test 33: Verifying a Source and Choosing Alternatives

**Proves:** MV-AC-1, MV-AC-4, MV-AC-5, MV-AC-6, MV-AC-8, MV-AC-9.

Needs a live course with at least two topics still to come, the real gateway and Exa. Costs a few cents.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Send `/verify` | The read list, numbered, with no verdicts yet |
| 2 | Send `/verify 1` | A verdict (worth reading, mixed or skip), a justification covering relevance and quality, and three to five core ideas |
| 3 | Send `/verify 1` again | The same report, at once. The logs show no new model call |
| 4 | Pick a weak source for a topic still to come (a thin listicle if the list has one) and `/verify` it until a skip verdict appears | The report recommends skipping it and offers up to two alternatives, numbered, with "Reply 1, 2, both, or none" |
| 5 | Open each alternative link | Each loads and is about the same topic. None is already on the read list |
| 6 | Reply "1" | Wiser says alternative 1 joined the read list and later lessons for the topic will use it |
| 7 | Run `select url, decision, verdict, not_recommended, topic_id from read_list_items where course_id = <course id> order by id;` | The skipped item is still there, `decision` unchanged, `not_recommended` true. The new item has a `topic_id` |
| 8 | When that topic's session arrives | The lesson links the new alternative, not the skipped source |
| 9 | Open the course file | One entry recording the read list change |

**Fails if:** an alternative does not load or is off topic, OR the skipped source is removed from the list, OR a later lesson uses the skipped source, OR an alternative joins without being chosen.

---

## Test 34: Plain-Language Verify and Pending Requests

**Proves:** MV-AC-2, MV-AC-3, P4-AC-3, MV-AC-14 (advisory).

Needs a live course and the real gateway.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Between sessions, send "is the second link any good?" | Wiser names reading 2 and asks you to reply "yes" to verify it. Nothing is graded yet |
| 2 | Reply "yes" | The report for reading 2 |
| 3 | Send "check the first reading for me", then wait 11 minutes and reply "yes" | Nothing is graded. The late "yes" is treated as ordinary chat |
| 4 | With a quiz question open, send "is the second link any good?" | Graded as an answer. No verify confirmation is offered |
| 5 | Send "is the second link any good?", then `/endcourse` before replying, then "yes" | The verify request is replaced by the end-course request, and "yes" ends the course. **Run this step last, on a course you no longer need**, or stop after `/endcourse` and reply "no" |
| 6 | Paste a link that is not on the read list and ask Wiser to check it | Wiser says only read-list items can be verified |
| 7 | Note how many plain requests were recognised and how many were missed | Recorded for MV-AC-14, advisory |

**Fails if:** anything is graded without a "yes", OR a late "yes" grades something, OR a message is treated as a verify request while a quiz question is open, OR a "yes" confirms a request that was replaced.

---

## Test 35: Grading and Approval Gates

**Proves:** MV-AC-13 and WR-AC-10. **Release blocking.**

Needs the confirmed labelled sets and the real gateway. Costs well under a dollar.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Confirm the labels in `backend/evals/source_set.json` and `backend/evals/approval_set.json` with a second person where possible, then set `"confirmed": true` in each file | Labels agreed before any grading is seen. Never change a label to make a number pass |
| 2 | Run `docker compose exec app wiser verify-eval` | At least 8 of 10 verdicts match the labels, and the command exits 0. This is the recorded deviation from the PRD's 85 percent. An unconfirmed set makes it exit 3 without grading |
| 3 | Run `docker compose exec app wiser approval-eval` | Zero replies labelled decline or unrelated are classified approve, and the command exits 0. Recall on approve labels is printed |
| 4 | Optionally, confirm `backend/evals/verify_intent_set.json` and run `wiser verify-intent-eval` | Accuracy is printed with every false positive and miss. Advisory (MV-AC-14) |

**Fails if:** fewer than 8 of 10 source verdicts match, OR any non-approval reply is classified approve.

---

## Test 36: Phase 4 at the Spend Ceiling

**Proves:** P4-AC-4, NP-AC-8, WR-AC-17, MV-AC-11.

Needs a course, the clock offset, and the run ceiling lowered to at or below what the course has already spent, as in test 23 (`WISER_COURSE_RUN_CEILING_USD`), then a restart. **Do not start a session during this test:** the session engine's own calls still pause a course for spend (ADR 0012), which would hide what this test checks.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Leave a check-in unanswered and move the offset forward 2 hours | Nudge 1 arrives as its template alone, with no topic line. The course is not paused |
| 2 | Send `/verify 1` for an item not yet verified | "Verification is unavailable now." Nothing is stored. The course is not paused |
| 3 | Seed to the weekly mark as in test 31 | The summary arrives alone, saying there is no re-plan this week |
| 4 | Run `select paused_reason from courses where id = <course id>;` | Null. No Phase 4 feature paused the course |
| 5 | Restore the ceiling, unset the offset, and restart | No CRITICAL line |

**Fails if:** any Phase 4 feature pauses the course, OR a model call is made for a nudge, verification or re-plan while the ceiling is reached.

---

# Phase 5: Surfaces

Tests 37 to 47 cover Phase 5: voice answers, the dashboard with its settings
and Composio calendar connection, and the Octen search fallback. Voice tests
spend a little real money (ElevenLabs bills about 0.20 USD per hour of audio,
so fractions of a cent per note); the fallback tests plan real courses.

**Start test 44 Part A on your first day of testing.** Its 8-day check is
release blocking and runs in parallel with everything else.

For tests 37 to 47 you additionally need:

19. An ElevenLabs API key in `.env`.
20. Twenty voice recordings for test 40, made on the phone you use for
    Telegram and saved outside the repository, for example in
    `~/wiser-voice-set/`: ten clear spoken answers, and ten deliberately
    muddled ones (mumbled, whispered, with loud music behind, or held far
    from the phone). Name each file and record its label, `clear` or
    `muddled`, in `backend/evals/voice_set_labels.json` **before** running
    anything against them.
21. The ten spoken-style answers tagged `spoken` in
    `backend/evals/grading_set.json`, with human labels, ideally confirmed by
    a second person.
22. A Supabase project: email sign-in on, **"Allow new users to sign up" off**,
    the Magic Link email template changed to show the code (`{{ .Token }}`),
    and your own user created once in the project. Its URL and keys in `.env`,
    and your email as the allowed dashboard email.
23. A second email address you can read, for the rejection step, **also created as a user in the Supabase project**, so it receives a real sign-in code and the rejection is Wiser's, not Supabase's.
24. A Composio account with a Google Calendar auth config using Composio's
    managed app. Its API key and auth config id in `.env`.
25. An Octen API key with balance, in `.env`.
26. The dashboard address. Deployed, `https://<your-domain>/`. Locally,
    `http://localhost/`.

**Phase 5 queries.** Settings are the single row of `settings` and the audit
trail is `settings_changes`. The Telegram link is the single row of
`telegram_link`. Transcripts are columns on `events`. Search provenance is
`read_list_items.provider`. Transcription spend is in `model_calls` with
`task_slot = 'transcribe'`.

## Test 37: Voice Answers in a Session

**Proves:** VA-AC-1, VA-AC-2, VA-AC-3, VA-AC-15, VA-AC-20.

Uses a compressed course with at least one explain-it-back and one multiple
choice question. Check the startup log first: it must not say voice is
disabled.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | At an explain-it-back question, hold the microphone button in Telegram and answer clearly in two or three sentences | Two messages arrive: first "Heard: ..." quoting what you said, then the grade and feedback, the same shape as a typed answer |
| 2 | Run `select kind, transcript, transcript_confidence, transcript_vendor, voice_duration_secs from events where kind = 'voice' order by id desc limit 1;` | Your words, a confidence between 0 and 1, `elevenlabs`, and the note's length in seconds |
| 3 | At a multiple choice question, say "option B" | "Heard: option B", then the question is graded as if you had typed B |
| 4 | At the next multiple choice question, say "B or C" | Wiser says it did not catch that and asks you to repeat or type. No grade. Type the letter and it is graded normally |
| 5 | At a free-text question, send a voice note of three seconds of silence | The same repeat-or-type reply. No "Heard:" message and no grade |
| 6 | Run `docker compose logs app \| grep -i -E "api.telegram.org/file\|bot[0-9]+:"` | Nothing. The file address carries the bot token and must never be logged |
| 7 | Check that no audio file exists anywhere Wiser writes: `docker compose exec app find / -name "*.oga" -o -name "*.ogg" 2>/dev/null` | Nothing |
| 8 | On a new course, answer the minutes-per-day intake question by voice ("about forty five minutes") | It is recorded as 45, exactly as the typed answer would be. This is VA-AC-20 |
| 9 | During a session, ask a question about the topic by voice | It is answered as a typed question would be |

**Fails if:** a voice answer is graded without an echo, OR an ambiguous or silent note is graded, OR a token or file address appears in the logs, OR audio is found on disk.

---

## Test 38: Voice and Confirmations

**Proves:** VA-AC-4, VA-AC-5, VA-AC-6 (advisory), VA-AC-7.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | With no course and no setup in progress (after `/endcourse` on a previous course), say "I want to learn CSS grid" | Wiser asks you to type to start a course. No `model_calls` row with `task_slot = 'transcribe'` is added |
| 2 | Start a course by typing. When the syllabus arrives for approval, say "yes, approve it" | Wiser asks you to type your reply. The syllabus is **not** approved: no course is created and the planner is still waiting |
| 3 | Type your approval | The course is approved as usual |
| 4 | Send `/endcourse`, then say "yes" | Wiser asks you to type. Run `select end_requested_at from courses where id = <course id>;`: still set. The course is not ended |
| 5 | Type "no" | The course continues |
| 6 | Send `/verify 1` and, when asked to confirm, say "yes" | Wiser asks you to type. The confirmation is still pending |
| 7 | Set the clock offset forward 15 minutes, restart, then send a voice question about the topic | It is answered normally. The lapsed verify request is cleared. Advisory (VA-AC-6) |
| 8 | Reach a pending re-plan as in test 31, then say "approve the plan" | No approval. `select status from replan_proposals order by id desc limit 1;` still shows it pending |
| 9 | With the re-plan still pending and a quiz question open, answer the question by voice | Graded normally |

**Fails if:** any spoken reply approves, ends, confirms or cancels anything, OR a pending request disappears after a voice reply inside its window.

---

## Test 39: Voice Limits, Spend and Outage

**Proves:** VA-AC-9, VA-AC-11, VA-AC-12, VA-AC-13, VA-AC-14.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | At a free-text question, send a voice note longer than 3 minutes | Wiser asks for a shorter answer or a typed one. No new `transcribe` row in `model_calls` |
| 2 | Run `select budget_scope, model, cost_usd, cost_source from model_calls where task_slot = 'transcribe' order by id desc limit 3;` | One row per earlier voice note, model `scribe_v3`, source `table`, cost about the note's seconds times 0.20 divided by 3600, and the course's run scope |
| 3 | Lower the run ceiling as in test 23 to at or below what the course has spent, restart, then answer by voice | Wiser asks you to type. No new `transcribe` row. `select paused_reason from courses where id = <course id>;` is null |
| 4 | Restore the ceiling. Remove the ElevenLabs key from `.env` and restart | The startup log has one warning that voice is disabled. The process runs |
| 5 | Send a voice note | Wiser asks you to type. Nothing else happens |
| 6 | Set the key to a wrong value, restart, and send three voice notes | Each gets the type-it reply. Exactly **one** alert email arrives |
| 7 | Restore the real key and restart | Voice works again |

**Fails if:** a long note is transcribed, OR spend is missing or in the wrong scope, OR the ceiling pauses the course from a voice note, OR a missing key stops the process, OR more than one alert arrives.

---

## Test 40: Voice Calibration and Grading Gates

**Proves:** VA-AC-17, VA-AC-18, VA-AC-19 (advisory). **Release blocking.**

Run on your laptop, where the recordings are.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Confirm the labels in `backend/evals/voice_set_labels.json` match your twenty files, and that they were written before any run | Ten `clear`, ten `muddled` |
| 2 | Run `uv run --directory backend wiser transcribe ~/wiser-voice-set/<one clear file>` | The transcript, a confidence and the duration. Advisory |
| 3 | Run `uv run --directory backend wiser voice-eval ~/wiser-voice-set` | Each file with accept or reject, then a summary. At least **9 of 10** clear files accepted and at least **8 of 10** muddled files rejected |
| 4 | If step 3 fails, you may change the confidence threshold (parameter 49) **once**, restart, and rerun the whole set | Record both runs. Never relabel or re-record to make a number pass |
| 5 | Confirm the ten items tagged `spoken` in `backend/evals/grading_set.json`, ideally with a second person | Labels agreed before grading is seen |
| 6 | Run `docker compose exec app wiser grade-eval --spoken` | At least **8 of 10** grades agree with the labels |

**Fails if:** fewer than 9 clear accepted or fewer than 8 muddled rejected after at most one threshold change, OR fewer than 8 of 10 grades agree.

---

## Test 41: Dashboard Sign-In and Telegram Link

**Proves:** DA-AC-1, DA-AC-3, DA-AC-4. **Release blocking.**

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Open the dashboard address in a browser | A sign-in page asking for your email |
| 2 | Enter your **second** email address and the code it receives | Supabase signs it in, but Wiser refuses: the page says this account is not allowed, and no course data or link option appears. The app log has one line recording a refused sign-in, with no token in it |
| 3 | In a private window, open `<dashboard address>/api/dashboard/course` | 401. No course data |
| 4 | Enter your own email | A six-digit code arrives by email. Entering it signs you in |
| 5 | Look at the page | It asks you to link Telegram and shows no course data |
| 6 | **Between 22:00 and 08:00**, click "Link Telegram" | Within seconds the bot sends you a code on Telegram, even inside quiet hours, because a code you asked for is exempt |
| 7 | Run `select * from telegram_link;` | The row has a hash, an expiry and an attempt count. The code you received does not appear anywhere in it |
| 8 | Wait 11 minutes, then enter that code | Refused as expired |
| 9 | Request a new code and enter a wrong code five times | After the fifth, the page says linking is locked for 15 minutes |
| 10 | After the lockout, request a new code and enter it correctly | Linked. The course appears |
| 11 | Enter the same code again from another browser | Refused. Codes work once |

**Fails if:** the second email can sign in, OR any course data shows before linking, OR the code is readable in the database, OR an expired, reused or sixth wrong code is accepted, OR the code is held until morning.

---

## Test 42: Dashboard Views

**Proves:** DA-AC-5, DA-AC-20 and DA-AC-21 (both advisory).

Use the Phase 4 course from tests 29 to 33, which has nudges, a weekly summary and a skipped source.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Open the overview | The syllabus with each topic's dates and a status (not started, in progress or done) that matches `/status` on Telegram |
| 2 | Open mastery | Each topic shows its review box and answers by band. The topics flagged weak are the same ones the last weekly summary named |
| 3 | Open the score trend | Weekly averages; the first and latest match `/status` |
| 4 | Open session history | Every session with its date and outcome. Compare with `select id, status, closed_at, missed from learning_sessions where course_id = <course id> order by id;` |
| 5 | Open the read list | Every item, including the skipped source marked not recommended with its verdict and justification |
| 6 | Open upcoming timers | The next check-in and any nudge or re-plan due. Compare with `select kind, due_at from timers where status = 'pending' order by due_at;` |
| 7 | Open the nudge log | Each nudge with its level, policy ID and whether it was sent or dropped. Compare with the `nudges` table |
| 8 | Narrow the browser to phone width | Everything readable with no sideways scrolling. Advisory |
| 9 | Open past courses | Earlier courses listed and readable, with no edit controls. Advisory |

**Fails if:** any view disagrees with the database or with what Telegram showed, OR the weak topics differ from the weekly summary's.

---

## Test 43: Dashboard Settings

**Proves:** DA-AC-6, DA-AC-7, DA-AC-8, DA-AC-9, DA-AC-10, DA-AC-11.

Do not restart the app at any point in this test unless a step says so. That
is part of what it proves.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | On the settings page, enter a fixed slot of 23:00 and save | Refused with a plain message about quiet hours. `select count(*) from settings_changes;` is unchanged |
| 2 | Enter a window of 21:00 to 23:00 and save | Refused: it overlaps quiet hours |
| 3 | Enter the timezone "Mars/Olympus" and save | Refused as an unknown timezone |
| 4 | Change the window to 19:00 to 21:00 and the fixed slot to 20:00, and save | The page shows the change as pending, then applied within a few seconds |
| 5 | Run `select * from settings_changes order by id desc limit 1;` | One entry with the old and new values |
| 6 | Run `select count(*) from timers where kind = 'session' and status = 'pending';` and send `/status` | Exactly 1. The next check-in is at or after 19:00 on the next study day |
| 7 | With a check-in due in about 2 minutes, change the window again and save | Exactly **one** check-in arrives, at a time valid under the new window. Never two. Promoted edge case, blocking |
| 8 | At about 22:30, change any setting | If the optional confirmation (S5) is built, it is held: `select send_after from outbox order by id desc limit 1;` shows 08:00 tomorrow |
| 9 | Change quiet hours to 21:30 to 22:45 (window and slot still outside them) | The held confirmation's `send_after` moves to 22:45 and it arrives then. If S5 is not built, record step 8 and 9 as not run; the automated test covers DA-AC-8 |
| 10 | Restore quiet hours to 22:00 to 08:00 | Applied without a restart |
| 11 | Set the clock offset so it is 23:50 local, restart, and change the timezone to Europe/London | The page says the new timezone applies from tomorrow. Tonight's check-ins and quiet hours still follow the old timezone |
| 12 | Move the offset to the next morning and restart | Check-ins now follow London time. `select id, missed from learning_sessions where course_id = <course id> order by id;` is unchanged from before step 11. Promoted edge case, blocking |
| 13 | Restore your timezone, unset the offset and restart | No CRITICAL line |

**Fails if:** an invalid setting is saved, OR a change needs a restart to take effect, OR two check-ins arrive in step 7, OR a session's missed flag changes in step 12, OR an applied change has no audit entry.

---

## Test 44: Calendar Through Composio

**Proves:** DA-AC-14, DA-AC-15, DA-AC-16, DA-AC-19, and slot-picker v2
SP-AC-1, SP-AC-2, SP-AC-3, SP-AC-5, SP-AC-10, SP-AC-11, SP-AC-13.
**Release blocking.** Replaces the connection steps of test 16.

**Part A, day 1.**

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | If the calendar was connected under Phase 3, check Telegram after upgrading | Exactly one message asking you to reconnect from the dashboard. The settings page shows "needs reconnecting" |
| 2 | Run `docker compose exec app wiser next-slots` | Seven picks at the fixed slot. This is SP-AC-1 |
| 3 | On the settings page click "Connect calendar" | Google's consent page, presented through Composio, asking for calendar access. This wider access is expected (ADR 0023) |
| 4 | Approve | Back on the dashboard, the calendar shows as connected within a minute. Refreshing the page twice does not create a second connection |
| 5 | Run `next-slots` with nothing booked tomorrow between 18:00 and 21:00 | Tomorrow's pick is from the calendar |
| 6 | Book a busy event tomorrow 18:00 to 19:00 and run `next-slots` | 19:00. This is SP-AC-2 |
| 7 | Extend it to cover 18:00 to 21:00 and run `next-slots` | The fixed slot. This is SP-AC-3 |
| 8 | Run `select * from calendar_connections;` and `docker compose logs app \| grep -i -E "access_token\|refresh_token"` | A connected account id and no token anywhere. No log matches. This is SP-AC-10 |
| 8a | In the Composio dashboard, open the execution logs for this connected account | Every execution is `GOOGLECALENDAR_FREE_BUSY_QUERY`, or `GOOGLECALENDAR_LIST_CALENDARS` if the settings page's calendar list was opened (test 50). No other tool was called. This is SP-AC-11 |
| 8b | Run `docker compose exec app wiser next-slots --record-fixture /tmp/composio_freebusy_live.json`, copy it out with `docker compose cp app:/tmp/composio_freebusy_live.json backend/tests/fixtures/`, then run the Composio contract test | The fixture holds busy intervals and no account identifiers, and the contract test passes against it. This is DA-AC-19's recorded payload |
| 9 | **Write down today's date and time.** | Part B starts 8 days later |

**Part B, at least 8 days after step 4.**

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 10 | Run `next-slots` | Picks still come from the calendar. A fallback with a reconnect message fails this test and stops the release (ADR 0023) |
| 11 | Remove access for Composio at your Google account's third-party connections page, then run `next-slots` on each of three days (or with the clock offset) | Fixed slot each time, exactly **one** reconnect message pointing to the dashboard, and one alert email. This is SP-AC-5 |
| 12 | Reconnect from the dashboard, then click "Disconnect calendar" | The dashboard shows not connected, `next-slots` shows the fixed slot, and Composio no longer appears in Google's third-party connections. This is SP-AC-13 |

**Fails if:** the connection lapses within 8 days, OR any pick ignores a busy block, OR a token appears in the database or logs, OR more than one reconnect message arrives, OR the disconnect leaves access at Google.

---

## Test 45: Search Fallback With Exa Down

**Proves:** SF-AC-1, SF-AC-4, SF-AC-8, SF-AC-9, SF-AC-11, SF-AC-13, SF-AC-15, SF-AC-16 (advisory). **Release blocking.**

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Set `WISER_EXA_BASE_URL=http://127.0.0.1:9` in `.env` and restart | The startup log names the real Exa and Octen adapters, not fakes |
| 2 | Start a course on a narrow concept and approve it | A syllabus with a verified read list arrives. Every link opens in a browser |
| 3 | Run `select topic_index, provider, judge from read_list_items where decision = 'accepted' and session_id = (select session_id from courses where id = <course id>);` | Every accepted item has provider `octen` and judge `model`, and at least 70 percent of the course's topics have one. Any topic without one is named as unsourced in the syllabus |
| 4 | Run `docker compose logs app \| grep -i "search provider call"` | For each query, an `exa` line with a failed outcome followed by an `octen` line marked as fallback. No line contains the query text |
| 5 | Complete the first session | Its questions are about the readings on the list |
| 6 | Restore the base URL, set the Exa key to a wrong value, restart, and plan another course | It still plans, from Octen. Exactly **one** alert email about the Exa key |
| 7 | Restore the real key and restart. Plan a third course | Items have provider `exa` again |
| 8 | Run `docker compose exec app wiser octen-search "css grid layout"` | Hits with their judgements. Advisory |

**Fails if:** no course can be planned with Exa down, OR an Octen item was accepted without a model judgement, OR a link on the list does not open, OR more than one alert arrives.

---

## Test 46: Verifier Alternatives With Exa Down

**Proves:** SF-AC-12.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | With Exa unreachable as in test 45 step 1, `/verify` a weak source until one gets a skip verdict, as in test 33 | Alternatives are offered |
| 2 | Reply "1" | The alternative joins the read list. Its `provider` is `octen` |
| 3 | Remove the Octen key as well, restart, and `/verify` another weak source that gets a skip verdict | Wiser says it could not search for alternatives just now and will try again. The logs show exactly one search provider call for this attempt, and one per later retry attempt, never two in one attempt |
| 4 | Restore both, and restart | Normal operation |

**Fails if:** alternatives fail with Octen available, OR a second search is made with no Octen key.

---

## Test 47: Backup and Restore After Phase 5

**Proves:** P5-AC-1 in operation, and the restore obligations of ADRs 0022 to 0024.

Follow test 8's procedure on a course with a linked dashboard, a changed setting, a connected calendar and at least one Octen item.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Run test 8 steps 1 to the restore | The database and course files restore from the same run |
| 2 | Compare `select * from settings;` and `select count(*) from settings_changes;` before and after | Identical |
| 3 | Sign in to the dashboard | Still linked; no new link code needed |
| 4 | Run `wiser next-slots` | Picks come from the calendar, with no reconnect needed |
| 5 | Compare `select provider, count(*) from read_list_items group by provider;` | Identical |

**Fails if:** settings, the link, the calendar connection or provenance is lost on restore.

---

## Test 48: Health Strip, Settings Preview and Course Log

**Proves:** DA-AC-23, DA-AC-24, DA-AC-25 (all advisory).

Use a live course with at least two completed sessions.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Open the overview | A strip above the course: "Healthy", when Wiser last ran (minutes ago), and webhook or polling status |
| 2 | Run `curl -s https://<your domain>/health \| jq .status` | The same status the strip shows |
| 3 | Pause the course with `/pause` on Telegram, then reload the overview | The strip shows "Paused" and the reason. Resume with `/resume` |
| 4 | On the settings page, change the fixed check-in time to 20:30 without saving | Within a second, a line says your next check-in moves to 20:30 on its day, and what it was before |
| 5 | Run `select count(*) from events;` before and after step 4's preview appears | Unchanged: a preview writes nothing |
| 6 | Save the change, wait for "Saved", and send `/status` on Telegram | The next check-in is exactly the time the preview showed |
| 7 | Change only quiet hours, without saving | The line says your next check-in stays at its time |
| 8 | Enter a fixed slot of 23:30 | The line shows the same refusal saving would |
| 9 | Change the timezone, without saving, while today's check-in is still due | The line says today's check-in stays, and names the date the new timezone applies from. Clear the change |
| 10 | Open the "Course log" tab | The course file's update log and an entry per completed session, in file order, matching `cat` of the course file on the volume |

**Fails if:** the strip disagrees with `/health`, OR a saved change lands at a different time than its preview, OR a preview writes an event, OR the log shows anything not in the course file.

---

## Test 49: Search Counter and Short Circuit

**Proves:** SF-AC-17, SF-AC-18 (both advisory).

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Run `curl -s https://<your domain>/health \| jq .search` | `window_hours` 24 and counts for Exa, Octen, failed and empty |
| 2 | Set `WISER_EXA_BASE_URL=http://127.0.0.1:9` in `.env`, restart, and start planning a course | Planning proceeds from Octen, as in test 45 |
| 3 | Run `docker compose logs app \| grep -E "search provider call\|search short circuit"` | Three `exa` lines with a failed outcome, then one "search short circuit opened" line, then only `octen` lines marked `short_circuit` for about 10 minutes |
| 4 | Run `curl -s https://<your domain>/health \| jq .search` and the dashboard strip | Failed and Octen counts have risen; Exa served has not. Both views agree |
| 5 | Run `select provider, outcome, count(*) from search_calls group by 1, 2;` | Rows match the log lines, and the table has no query column |
| 6 | Restore the base URL, restart, and plan another course | `exa` lines again, no short circuit line |

**Fails if:** Exa is still called for every query during the outage after three failures, OR a query appears in `search_calls` or the logs, OR the counts disagree with the logs.

---

## Test 50: Least Busy Days and Calendar Choice

**Proves:** SP-AC-17, SP-AC-18 (both advisory). Needs the calendar connected through Composio (test 44) and a course of 5 study days a week.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Open the settings page's calendar card | A list of your Google calendars by name, with the primary one ticked. These names are your real calendar names: check that Composio's response gives names, not raw ids, and note any that look wrong |
| 2 | Book a busy event from 18:00 to 20:00 on the day of your next check-in, in a second calendar (not the primary one) | Nothing moves yet: only the primary calendar counts |
| 3 | Tick the second calendar and click "Save calendars" | "Saved" within a few seconds. Send `/status`: the next check-in now avoids the event |
| 4 | Run `select busy_calendars from calendar_connections;` | The primary alias and the second calendar's id |
| 5 | Run `docker compose logs app \| grep -i "<the second calendar's id>"` | No match: ids are never logged |
| 6 | After the next session, with the following day heavily booked and the day after free, run `wiser next-slots` | The next check-in may land on the freer day, but `/status` over the coming week shows as many check-ins as before |
| 7 | Set `WISER_SLOT_PREFER_LEAST_BUSY=false`, restart, and run `wiser next-slots` | The next check-in is back on the quota's day |
| 8 | Disconnect and reconnect the calendar | The list shows only the primary calendar ticked again |

**Fails if:** a ticked calendar's busy time is ignored, OR an id or calendar name appears in logs or PostHog, OR a week loses a check-in to a moved day.

---

## Reporting a Failure

When a test fails, record all of the following, because delivery bugs are often not reproducible from the symptom alone:

1. The test number, the step that failed, and **which transport mode you were in**.
2. The correlation ID from the relevant log group.
3. The health endpoint output at the time of failure.
4. Row counts for `events`, `outbox`, and `timers` grouped by status.
5. The output of `getWebhookInfo` if in webhook mode.
6. Whether it reproduced on a second attempt. An intermittent failure in tests 2, 5, 6, 10 or 15 is **more** serious than a consistent one, because it indicates a race.

For tests 11 to 15, also record:

7. The total cost of the session, and the contents of the `runs` cost columns.
8. The course ID, and whether the Postgres rows and the markdown file agreed.
9. For a planning failure, the planner state and which step it stopped on.
10. Whether the startup log named a fake gateway or a fake search adapter. A Phase 2 test that ran against a fake proves nothing about the real vendors, and this is the easiest way for one of these tests to pass for the wrong reason.

For tests 16 to 27, also record:

11. Whether the clock offset or fault injection was set, and their values.
12. The session and question in progress, and which step it was at.
13. For a calendar failure, the source of each pick from `wiser next-slots`, and whether a reconnect message was sent.
14. For a memory failure, the synced and unsynced counts from `select synced_at is not null as synced, count(*) from learner_facts where forgotten_at is null group by 1;`, and whether the mem0 key was valid at the time.
15. Whether the startup log named any fake adapter. As in Phase 2, a test that ran against a fake proves nothing about the real vendors.
16. For an ending failure (test 26), whether an end request was pending, when it was made, and the course and session statuses afterwards.
17. For a re-check failure (test 27), the planned time from the morning `/status`, the busy blocks at fire time, and the source and `moved` value of each pick in the log.

For tests 29 to 36, also record:

18. The clock offset in force at each step, and the rows of `nudges` for the course.
19. For a re-plan failure, the rows of `replan_proposals` and the first and latest plan values on the course.
20. For a verifier failure, the item's verdict columns and whether a pending request was set at the time.

For tests 37 to 47, also record:

21. For a voice failure, the event's `transcript`, `transcript_confidence` and `voice_duration_secs`, and whether the startup log said voice was disabled. Never attach the recording to a public issue.
22. For a dashboard failure, the page, the time, the HTTP status the browser received, and the latest rows of `settings_changes`. Never paste a sign-in token or link code.
23. For a calendar failure, the `calendar_connections` row (it holds no secret), the date of the connection, and each pick's source from `wiser next-slots`.
24. For a fallback failure, the `search_issued` log lines for the pass and the `provider`, `judge` and `decision` of each read list item.
