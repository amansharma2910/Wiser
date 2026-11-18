# Infrastructure

Deployment configuration shared by every service.

| File | Purpose |
| :---- | :---- |
| `Caddyfile` | TLS termination and reverse proxy. Needed only for webhook mode and, from Phase 5, the dashboard |

`docker-compose.yml` stays at the repository root because it orchestrates
every service rather than belonging to one.
