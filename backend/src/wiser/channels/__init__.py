"""Channel adapters. M13: no channel specific type crosses this boundary."""

from wiser.channels.base import (
    ChannelAdapter,
    ChannelAuthError,
    ChannelConflictError,
    ChannelError,
    ChannelTransientError,
)

__all__ = [
    "ChannelAdapter",
    "ChannelAuthError",
    "ChannelConflictError",
    "ChannelError",
    "ChannelTransientError",
]
