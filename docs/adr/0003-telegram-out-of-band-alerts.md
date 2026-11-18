---
type: adr
id: 0003
status: accepted
supersedes: null
related_feature: event-backbone
created: 2026-11-17
---

# 0003. Telegram bot for out-of-band alerts

> **Amended 2026-11-18 by ADR 0005.** Telegram is now the primary channel, so a Telegram alert no longer satisfies the independence this ADR was written to provide. The alert path moves to **email via a transactional provider**, which was option C below and was rejected at the time for reasons that no longer apply. The decision section records the amended position. Everything else here is retained because the reasoning about independence is what makes the amendment necessary.

## Context

PRD section 6.1 notes that the Unipile WhatsApp link is a session established by QR code, in the same manner as WhatsApp Web, and that it can drop. Requirement M14 of the Phase 1 plan requires that a dropped session raises an alert.

The alert cannot travel over WhatsApp, because WhatsApp is the component that has failed. This is the whole difficulty: the system needs a notification path that is independent of its only user-facing channel. This was PRD open item 11.2.2.

A related case shares the same requirement. ADR 0002 introduces a scheduler watchdog whose failure condition, a stalled timer tick, is also something the user needs to learn about without checking a dashboard.

## Options Considered

### A. Telegram bot

A single HTTP call to the Bot API. No cost, no deliverability concerns, and it pushes directly to the phone. Setup is creating a bot through BotFather and storing one token.

### B. ntfy push notification

A single HTTP POST to a topic URL with no account required, and self-hostable later. The public instance is explicitly best-effort, which is an uncomfortable property for an alert whose entire purpose is to fire when things are broken.

### C. Email via a transactional provider

Resend, Postmark, or SES. Reliable delivery and a durable record, but it requires an account, an API key, and sender verification to support one alert type, and the user may not see it for hours.

### D. Dashboard banner only

The health endpoint reports session status and the dashboard renders a banner. No new dependency at all, but the user only learns of the failure when they next look, which defeats the purpose and leaves the course silently stalled in the meantime.

## Decision

**Superseded in part. Original decision: option A, a Telegram bot. Amended decision as of 2026-11-18: option C, email via a transactional provider.**

The original reasoning is preserved below because it explains precisely why the amendment was required.

### Amended decision

ADR 0005 makes Telegram the primary channel. The decisive property claimed below, that the alert path shares no failure mode with the primary channel, is therefore no longer true. An unreachable Bot API or an invalid bot token would take out both the product and the means of reporting that the product is down, which is the exact silent failure M14 exists to prevent.

Alerts move to email through a transactional provider. Slower to notice than push, but an alert read an hour late is strictly better than an alert that cannot be sent. This is now the only component in the system with no dependency on Telegram.

The alert types are unchanged in kind, though their triggers shift with ADR 0005: webhook delivery failing or `pending_update_count` rising (replacing Unipile session drop), scheduler tick stalled, and dead letter created.

### Original decision, retained for the record

**Option A, a Telegram bot.**

Beyond the stated advantages, the decisive property is that it gives Wiser a second messaging channel that is wholly independent of WhatsApp and of Unipile. That is exactly the independence M14 requires, and it comes from a component that costs nothing and takes minutes to configure.

Scope for this phase is strictly outbound alerting. The bot sends; it does not receive commands, and it is not a second interface to the agent.

Alerts routed here in Phase 1:

1. Unipile WhatsApp session dropped, per M14.
2. Scheduler tick stalled beyond threshold, per ADR 0002.
3. An event or outbound message reaching the dead letter state, per C1.

## Consequences

**Positive**

- An alert path with no shared failure mode with the primary channel, which is the only property that actually matters here.
- Zero marginal cost and no account provisioning beyond a bot token.
- Push to the phone, so a dropped session is noticed in minutes rather than whenever the dashboard is next opened.

**Negative**

- A second messaging vendor in the system, which is one more token to hold and one more service that can itself be unavailable. The alert path is therefore best-effort, and the health endpoint remains the authoritative view.
- Telegram is reachable from the VPS today. If that ever changes, this decision needs revisiting. The alerting interface should be thin enough that swapping it is a small change, in the same spirit as the channel adapter in M13.

**Deliberately not done**

- No inbound Telegram handling. Accepting commands there would create a second control surface with its own authentication problem, for no benefit in this phase.
