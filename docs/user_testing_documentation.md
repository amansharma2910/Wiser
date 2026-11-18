# User Testing Documentation

Manual test instructions for Wiser. Written for a tester who has not seen the codebase.

Last updated: 2026-11-18. Covers the event-backbone feature (Phase 1) only, on the Telegram Bot API per ADR 0005. Sections are added as each later phase ships.

## Before You Start

You need:

1. The bot's username, and a Telegram account that has sent it `/start` at least once. A bot cannot message you until you have opened the conversation.
2. The bot token, for the API calls in tests 2 and 10.
3. A second Telegram account that is **not** allowlisted, for the rejection test.
4. Access to the inbox receiving Wiser's email alerts.
5. Shell access to wherever Wiser is running. In polling mode this may be your own laptop; in webhook mode it is the VPS.
6. The health URL. Locally this is `http://localhost:8000/health`; deployed it is `https://<your-domain>/health`.

Commands assume you are in the directory holding `docker-compose.yml`. "Run on the host" means type it in that shell.

Two notes before you begin:

- **Never judge a test by the Telegram message alone.** Every test names a second place to look, because the failures that matter here are the silent ones.
- **Tests 1 to 9 must be run twice: once in polling mode and once in webhook mode.** The two transports are the main new risk in this design, and running the suite once proves only half of it. Test 10 is webhook-only.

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
| 2 | In webhook mode, post that exact payload to the webhook endpoint 10 times with `curl`. In polling mode, insert it 10 times through the project's update-injection test command | Every response succeeds |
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
| 1 | Schedule 50 test timers across the next 24 hours with the project's timer seeding command | `select count(*) from timers where status = 'pending';` returns 50 |
| 2 | Leave it running for 24 hours. Do not restart | Normal operation |
| 3 | Run `select max(extract(epoch from (fired_at - due_at))) from timers where status = 'fired';` | **Under 300** |
| 4 | Run the same query with `count(*)` | Exactly 50. None still pending |

**Fails if:** maximum lateness is 300 or more, OR any timer never fired, OR any fired twice.

---

## Test 6: Crash Recovery and Lock Release

**Proves:** AC-7, AC-8, and the known gap in QA section 12.5. **Mandatory before the first release**, because it is the only test that proves the advisory lock releases when the process dies. The automated suite cannot prove this.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Send 3 messages in quick succession | They send normally |
| 2 | Immediately run `docker compose kill -s SIGKILL app`, aiming to kill mid-run | The container stops without clean shutdown |
| 3 | Run `select count(*) from pg_locks where locktype = 'advisory';` | The count is `0`. **This is the critical assertion.** Non-zero means the lock survived the crash and the system is deadlocked |
| 4 | Run `docker compose up -d app` | The container starts |
| 5 | Wait up to 2 minutes, check Telegram | Exactly one reply covering the batch. Not zero, not two |
| 6 | Run `select status, count(*) from events group by status;` | No event left claimed. All `done` |

**Fails if:** an advisory lock remains, OR a duplicate reply arrives, OR no reply arrives, OR any event is stuck claimed.

Repeat after any change to database connection handling or pooling. Pooling is the most likely way to break lock release without noticing.

---

## Test 7: Ambiguous Send Policy

**Proves:** AC-10. **Read this before running it, because the expected result is counter-intuitive.**

The Bot API gives no way for a bot to read back its own sent messages, so a crash between sending and recording the result leaves an outcome nobody can determine. ADR 0005 chose redelivery over silent loss. **A duplicate message here is a pass, not a failure.**

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Enable the test hook that kills the process inside the send window | Configured |
| 2 | Trigger a reply by sending a message | The process dies mid-send |
| 3 | Restart with `docker compose up -d app` | It starts |
| 4 | Check Telegram | The message arrives. It may arrive **twice**, and that is the intended behaviour |
| 5 | Run `select status from outbox order by id desc limit 1;` | Status is `sent`, not stuck in `sending` |
| 6 | Check the `ambiguous_send_resent` metric | It incremented by 1 |

**Fails if:** the message never arrives at all, OR the row stays in `sending` indefinitely. A duplicate is the designed trade-off: a missed session gets escalated against the user by the nudge policy, which is worse than seeing a lesson twice.

---

## Test 8: Backup and Restore Drill

**Proves:** AC-20. Required by S3, which specifies a restore that has actually been executed.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Note `select count(*) from events;` and `select count(*) from outbox;` | Write both down |
| 2 | `docker compose exec db pg_dump -U wiser wiser > backup.sql` | File created, not empty |
| 3 | Restore into a clean empty database, not the live one | Completes without errors |
| 4 | Run the same two counts against the restored database | Both match step 1 |
| 5 | Point a test instance at the restored database and start it | It starts and processes normally |
| 6 | Send a test message through the test instance | A reply arrives, and no previously delivered message is resent |

**Fails if:** counts do not match, OR the restored instance resends already-delivered messages.

---

## Test 9: Secret Leakage Check

**Proves:** AC-21.

| Step | Action | Expected result |
| :---- | :---- | :---- |
| 1 | Run `git grep -iE "(bot[_-]?token\|api[_-]?key\|password\|secret)[\"']?\s*[:=]" -- . ':!*.example'` | No real value exposed. Names and placeholders are fine |
| 2 | Run `docker compose logs app \| grep -iE "(token\|key\|password)"` | No real secret appears. Redacted markers are fine |
| 3 | Read the last few rows of `runs` | No secret in any stored payload |
| 4 | Run `git check-ignore -v .env` | Confirms it is ignored |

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
| 7 | Run the drain: `curl -s "https://api.telegram.org/bot<TOKEN>/deleteWebhook"` with **no** `drop_pending_updates`, switch to polling, and let it drain | The backlog is consumed |
| 8 | Run `select count(*) from events where created_at > now() - interval '10 minutes';` | Exactly 5 new events. Not fewer, not more |
| 9 | Check Telegram | Exactly 5 replies, one per message |
| 10 | Re-register the webhook and confirm `pending_update_count` is 0 | Back to normal operation |

**Fails if:** fewer than 5 events are recovered, OR any is duplicated, OR the alert arrived over Telegram instead of email, OR no alert arrived at all.

**The 24 hour limit is real.** If a webhook stays broken for more than a day, pending updates are discarded by Telegram and are genuinely unrecoverable. That is why step 5 exists.

---

## Reporting a Failure

When a test fails, record all of the following, because delivery bugs are often not reproducible from the symptom alone:

1. The test number, the step that failed, and **which transport mode you were in**.
2. The correlation ID from the relevant log group.
3. The health endpoint output at the time of failure.
4. Row counts for `events`, `outbox`, and `timers` grouped by status.
5. The output of `getWebhookInfo` if in webhook mode.
6. Whether it reproduced on a second attempt. An intermittent failure in tests 2, 5, 6, or 10 is **more** serious than a consistent one, because it indicates a race.
