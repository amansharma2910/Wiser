"""Keys in the system_state table.

ADR 0001 fixes four backbone tables. system_state is a fifth, and it exists
for operational cursors that have nowhere else to live:

* The polling offset cannot be derived from ``max(update_id)`` in events,
  because an update from a non-allowlisted sender is never written there
  (AC-5) and would be refetched from Telegram forever.
* The scheduler heartbeat has to survive a restart for the watchdog to mean
  anything.
* Alert transition state is what keeps AC-14 and AC-18 to one email each
  rather than one per check.

Collecting the keys here also keeps the four modules from importing one
another to share a string, which would breach AC-23.
"""

POLLING_OFFSET = "polling_offset"
SCHEDULER_HEARTBEAT = "scheduler_heartbeat"
WEBHOOK_HEALTH = "webhook_health"
WEBHOOK_UNHEALTHY_STREAK = "webhook_unhealthy_streak"
WEBHOOK_UNHEALTHY_ALERTED = "webhook_unhealthy_alerted"
SCHEDULER_STALLED_ALERTED = "scheduler_stalled_alerted"
CHANNEL_AUTH_FAILED_ALERTED = "channel_auth_failed"

# Phase 2. The daily spend alert uses the same transition mechanism as webhook
# health, keyed by the local calendar day so it fires once per day rather than
# once per call. The value stored is the day string that was alerted on, not a
# boolean, because the condition resets at midnight rather than recovering.
DAILY_SPEND_ALERTED_DAY = "daily_spend_alerted_day"
