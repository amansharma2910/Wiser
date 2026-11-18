"""Identifier derivation.

Automated test case 3 fixes the contract: an idempotency key is deterministic
for the same logical message and distinct across runs. A logical message is
the tuple (run, position in the run, target, body). Distinctness across runs
is safe because M8 commits the outbox write, the timer write and the event
completion together, so a run that dies before committing leaves no outbox row
to collide with.
"""

from __future__ import annotations

import hashlib
import uuid


def new_run_id() -> uuid.UUID:
    return uuid.uuid4()


def idempotency_key(run_id: uuid.UUID | str, sequence: int, target: str, body: str) -> str:
    digest = hashlib.sha256()
    digest.update(str(run_id).encode())
    digest.update(b"\x1f")
    digest.update(str(sequence).encode())
    digest.update(b"\x1f")
    digest.update(target.encode())
    digest.update(b"\x1f")
    digest.update(body.encode())
    return digest.hexdigest()
