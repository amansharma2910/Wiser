# Dashboard

The Next.js progress and settings view (docs/plans/implementation_plan_dashboard_1.md,
ADRs 0022 and 0023; feature doc docs/features/dashboard_doc.md).

It is a static export in plain JavaScript, served by Caddy on the same origin
as the API (`infra/caddy/Dockerfile`). It holds no database credentials and
calls only `/api/dashboard/*`; settings and calendar changes go through the
event inbox and are applied by the worker.

What it shows: the overview with a health strip and completion, mastery, the
score trend, session history, the read list with verdicts, upcoming timers,
the nudge log, the course file's log, past courses, and the settings page
(schedule with a preview of the next check-in, Google Calendar through
Composio, and the calendars that count as busy).

## Build

`npm ci && npm run build` writes `out/`. The Supabase project URL and anon
key are baked in at build time from `NEXT_PUBLIC_SUPABASE_URL` and
`NEXT_PUBLIC_SUPABASE_ANON_KEY`; Docker Compose passes them from
`WISER_SUPABASE_URL` and `WISER_SUPABASE_ANON_KEY`.

## Local development without Supabase (plan M17)

1. Start the backend with `WISER_DASHBOARD_FAKES=true` (refused in
   production). The API then accepts the fixed token `wiser-dev-token` for
   the dashboard email, and with no Composio key the calendar is a fake that
   connects at once.
2. Run `NEXT_PUBLIC_WISER_DEV_TOKEN=wiser-dev-token npm run dev` here, with a
   proxy or same-origin setup that sends `/api/*` to the backend.
3. Link Telegram once as usual: the code arrives from the bot.
