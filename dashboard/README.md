# Dashboard

Reserved for the Next.js progress and settings view. Not started.

Scope, from docs/plans/implementation_plan_dashboard_1.md and ADRs 0022 and
0023:

- Every PRD section 5.4 view: syllabus and timeline, mastery per topic, score
  trend, session history, read list with source verdicts, upcoming timers,
  and the nudge log.
- Settings: timezone, quiet hours, the check-in window and the fixed slot.
  Nudge cadence is not a setting in this phase.
- Google Calendar connect and disconnect, through Composio.
- Supabase email OTP login, then a one-time Telegram account link verified by
  a code delivered through the bot.

It is built as a static export and served by Caddy on the same origin as the
API. It holds no database credentials and reads and writes only through the
FastAPI routes; settings changes go through the event inbox and are applied
by the worker (ADR 0022).

Nothing here yet. Building starts after qa-mode defines the acceptance
criteria for Phase 5.
