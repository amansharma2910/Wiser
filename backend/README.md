# Backend

The Python application: the always-on agent and its API.

Phase 1 implements the event backbone. See
`docs/features/event-backbone_doc.md` for what is built and
`docs/Wiser/DOCUMENTATION.md` for how to operate it.

Run everything from the repository root:

```bash
uv run --directory backend alembic upgrade head
uv run --directory backend wiser run
```

Or let Compose do it: `docker compose up -d`.
