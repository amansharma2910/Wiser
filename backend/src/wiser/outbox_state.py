"""The outbox state machine.

M10 and M11 describe the outbox as a state machine, and automated test case 4
requires that every illegal transition is rejected. Writing the legal set down
in one place means the rule is enforced rather than implied by whichever SQL
statement happens to run next.

    queued  -> sending                 a sender claimed it
    sending -> sent                    the channel returned a message id
    sending -> queued                  a retryable failure, or the ADR 0005
                                       ambiguous-send redelivery policy
    sending -> dead                    the attempt budget is exhausted
    sent    -> (nothing)               terminal
    dead    -> (nothing)               terminal

Note what is absent: queued cannot go straight to sent, because that would
mean sending without recording the attempt, and sent cannot go back to
sending, because that is what a duplicate looks like.
"""

from __future__ import annotations

from wiser.models import OutboxStatus

LEGAL_TRANSITIONS: dict[OutboxStatus, frozenset[OutboxStatus]] = {
    OutboxStatus.QUEUED: frozenset({OutboxStatus.SENDING}),
    OutboxStatus.SENDING: frozenset({OutboxStatus.SENT, OutboxStatus.QUEUED, OutboxStatus.DEAD}),
    OutboxStatus.SENT: frozenset(),
    OutboxStatus.DEAD: frozenset(),
}


class IllegalTransition(RuntimeError):
    """A transition the outbox state machine does not allow."""


def can_transition(current: OutboxStatus, target: OutboxStatus) -> bool:
    return target in LEGAL_TRANSITIONS[current]


def assert_transition(current: OutboxStatus, target: OutboxStatus) -> None:
    if not can_transition(current, target):
        raise IllegalTransition(f"{current} cannot become {target}")
