# Dashboard

Reserved for the Next.js progress and settings view. Not started.

Scope, from the roadmap milestone M5 and PRD section 5.6:

- Course progress and session history.
- Settings: quiet hours, check-in slot, nudge cadence.
- Supabase email OTP login, then a one-time Telegram account link verified by
  an OTP delivered through the bot.

It reads through the backend API rather than talking to Postgres directly, so
the single-writer constraint in ADR 0002 still holds when it arrives.

Nothing here yet. Phase 5 begins with interview-mode, not with a scaffold.
