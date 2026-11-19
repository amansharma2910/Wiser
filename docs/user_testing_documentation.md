# User Testing Documentation

Manual test instructions for Wiser. Written for a tester who has not seen the codebase.

Last updated: 2026-11-20, after Phase 2 planning. Tests 1 to 10 cover the event-backbone feature (Phase 1) on the Telegram Bot API per ADR 0005. Tests 11 to 15 cover Phase 2: the model gateway, the course planner and the material researcher. Sections are added as each later phase ships.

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

Commands assume you are at the repository root, which is the directory holding `docker-compose.yml`. "Run on the host" means type it in that shell. This is a monorepo: the backend lives in `backend/`, so commands that are not run through Docker use `uv run --directory backend`, which runs them from inside that project.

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
