---
type: adr
id: 0005
status: accepted
supersedes: null
related_feature: event-backbone
created: 2026-11-18
---

# 0005. Telegram Bot API as the primary channel

Supersedes the channel decision in PRD section 10 and the Unipile integration described in PRD section 6.1, for version 1.

## Context

PRD section 6.1 selected WhatsApp through Unipile, and recorded three consequences: the agent needs its own WhatsApp account on a separate number, the QR-linked session can drop, and automating a personal account carries a risk of restriction because this is not Meta's official business API. PRD section 7.3 lists that last point as a live regulatory concern.

Those consequences produced four external dependencies that block M1 entirely: a second physical SIM, a Unipile account and subscription, a linked session, and a public HTTPS endpoint with TLS.

On 2026-11-18 the user asked whether Telegram would remove the phone number requirement. It does, completely. A Telegram bot is created through BotFather from an existing personal account and receives a token and a username. There is no second account, no SIM, and nothing to procure.

The decisive counter-argument was PRD 6.2's principle that the user learns inside an app already used daily, because the accountability loop depends on nudges actually being seen. The user assessed this and confirmed Telegram is a daily app for them.

M13 already required a channel adapter, written specifically so the channel could be replaced. This decision exercises that abstraction rather than working around it.

## Options Considered

### A. Telegram Bot API for v1, WhatsApp deferred

Removes the SIM, the Unipile subscription, the session-drop failure mode, and the terms-of-service risk. The Bot API is the official, sanctioned mechanism for exactly this use case. WhatsApp remains available behind the M13 adapter.

Risk: if the user does not read Telegram daily, the nudge loop fails and the product's main differentiator with it. This risk was assessed and accepted by the user.

### B. Stay on WhatsApp through Unipile

Preserves PRD 6.2's principle, which is the strongest guarantee that nudges are seen. Costs the SIM, the subscription, the session fragility, and an account-restriction risk that no abstraction removes, because the abstraction enables migration after a ban rather than preventing one.

### C. Both channels in v1

Unblocks implementation while the SIM and Unipile account are arranged, without giving up the daily-app advantage. Rejected: it doubles the adapter work and the contract tests, and introduces two delivery models in the one phase whose entire purpose is getting delivery right.

## Decision

**Option A.** Telegram Bot API is the channel for version 1. WhatsApp is deferred and stays registered on the roadmap behind the M13 adapter.

### Transport

**Both transports are implemented behind one transport interface: long polling via `getUpdates` in development, webhooks via `setWebhook` in production.** Chosen by the user over a single-transport approach.

The concern raised against it was that the thing you test is not the thing you ship. Investigation turned up a stronger argument in its favour that outweighs the concern, and it is the reason this is recorded as a deliberate choice rather than a concession:

> Updates are retained server-side for up to 24 hours regardless of transport. While a webhook is failing they accumulate, visible as `pending_update_count` on `getWebhookInfo`. Calling `deleteWebhook` without `drop_pending_updates` then allows them to be drained through `getUpdates`.

Supporting both transports is therefore not redundancy, it is **the recovery path for a failed webhook**. A webhook-only system has no way to drain that backlog. This becomes a required operational procedure, not an incidental capability.

The test-divergence concern is mitigated structurally: the transport layer is a thin shim whose only job is to produce a normalised internal update. Everything downstream of it, deduplication, persistence, batching, and processing, is one code path exercised identically by both transports. An acceptance criterion asserts that the same update delivered by either transport produces identical rows.

### The read-back limitation

**The Bot API provides no method for a bot to read its own previously sent messages or fetch chat history.** This is a genuine regression against the Unipile design, where ADR 0001 resolved an ambiguous send by reading the chat back before retrying.

M11 as written in plan v3 cannot be satisfied on Telegram. A crash between dispatching `sendMessage` and recording the returned `message_id` leaves an outcome that is permanently unknowable through the API.

The policy, recorded here so it is a decision rather than an accident: **prefer redelivery over silent loss.** An outbox row stuck in `sending` past a recovery threshold is re-sent.

The reasoning is asymmetric harm. A duplicated lesson is mildly annoying. A lost lesson is a missed session, which the nudge policy then escalates against the user and which counts against the course completion metric. Being nudged for failing to answer a message that was never delivered is the worse outcome by a wide margin.

The window is narrowed by committing the `sending` state immediately before the API call and recording the returned `message_id` immediately after, so it spans a single network round trip.

## Consequences

**Positive**

- Four external dependencies removed: the SIM, the Unipile account, the linked session, and public HTTPS for M1. M1 becomes buildable on a laptop.
- The terms-of-service risk in PRD 7.3 is eliminated rather than mitigated. The Bot API is the sanctioned path.
- M14 changes character entirely. There is no QR session to drop and bot tokens do not expire, so session health monitoring is replaced by the much narrower concern of webhook health.
- S5, the reconciliation poll added in plan v2, loses its rationale. The 24 hour server-side retention plus webhook drain covers what S5 was added to cover.
- Cost falls: the Unipile subscription disappears and the Bot API is free.

**Negative**

- **M11 weakens from a guarantee to a policy.** Exactly-once outbound delivery is no longer achievable in the crash-during-send case. This is the single thing the Unipile design did better, and it must be stated in the plan rather than glossed.
- PRD 6.2's "no new app is installed" principle no longer holds. The product's reach now depends on a personal habit rather than on a near-universal one.
- Two transports mean two things to configure and a switch that can be set wrongly. The drain procedure must be documented and rehearsed, not merely available.

**Obligations**

- The webhook drain procedure (`getWebhookInfo`, `deleteWebhook`, drain, `setWebhook`) is documented in the manual test documentation and executed once before release.
- `pending_update_count` and `last_error_date` are monitored and alerted on. They are the replacement for session health.
- An acceptance criterion asserts transport equivalence.
