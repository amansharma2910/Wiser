"""Deliberate crash points, for the manual test suite.

Two manual procedures need the process to die at an exact moment, and neither
is reachable by hand:

* Manual test 7 needs death between ``sendMessage`` returning and the result
  being recorded. That window is one network round trip, so timing a SIGKILL
  into it is not feasible.
* Manual test 6 needs death between the claim committing and the outcome
  committing. Hand timing works there occasionally, which is worse than not
  working: a test that passes because the crash landed somewhere else proves
  nothing.

``os._exit`` is used on purpose. It skips atexit handlers, buffer flushing and
connection teardown, which is what makes it a fair stand-in for SIGKILL rather
than a graceful shutdown wearing a disguise.

This is off unless explicitly configured, it logs loudly when armed, and
``test_fault_injection_is_disabled_by_default`` asserts the default.
"""

from __future__ import annotations

import os
from enum import StrEnum

from wiser.logging import get_logger

log = get_logger(__name__)


class FaultPoint(StrEnum):
    """Points at which the process can be told to die."""

    CRASH_AFTER_SEND = "crash_after_send"
    CRASH_BEFORE_COMMIT = "crash_before_commit"
    # Phase 2. crash_before_commit cannot prove what these two prove.
    # crash_mid_step fires between a model call returning and the step
    # committing, which is the window ADR 0008's separately committed spend
    # row creates. crash_after_markdown fires between the course file being
    # written and the commit, which is the window ADR 0010's write ordering
    # creates.
    CRASH_MID_STEP = "crash_mid_step"
    CRASH_AFTER_MARKDOWN = "crash_after_markdown"
    # Phase 3, memory-layer QA. Fires between mem0 confirming an add and the
    # fact's synced mark committing: the window where a retry adds the same
    # fact to mem0 twice, which recall de-duplicates by the fact id.
    CRASH_AFTER_MEMORY_SYNC = "crash_after_memory_sync"


def armed(configured: str, point: FaultPoint) -> bool:
    return configured.strip().lower() == point.value


def crash_if_armed(configured: str, point: FaultPoint) -> None:
    """Die here if this fault point is the configured one."""
    if not armed(configured, point):
        return
    log.critical(
        "fault injection armed, terminating the process now",
        extra={"fault_point": point.value},
    )
    # Bypass every cleanup path, exactly as SIGKILL would.
    os._exit(1)


def warn_if_configured(configured: str) -> None:
    """Called at startup. Nobody should discover this by accident."""
    if configured.strip():
        log.critical(
            "FAULT INJECTION IS ARMED. This process will deliberately die. "
            "Unset WISER_FAULT_INJECTION for normal operation.",
            extra={"fault_point": configured.strip()},
        )
