"""The speech to text port.

ADR 0021 decision 2. No ElevenLabs type crosses this boundary: the worker's
voice stage sees a ``Transcript`` and an error taxonomy, the same arrangement
the channel, search and calendar adapters use, and an import-linter contract
keeps the vendor module out of the processing core.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


class SpeechError(Exception):
    """Any speech to text failure. The learner is asked to type."""


class SpeechTransientError(SpeechError):
    """Worth one retry: a timeout, a 5XX, a rate limit."""


class SpeechAuthError(SpeechError):
    """The key is wrong or revoked. Retrying cannot help (decision 10)."""


@dataclass(frozen=True)
class Transcript:
    text: str
    confidence: float
    duration_secs: float | None
    vendor: str


def confidence_from_words(words: Iterable[dict[str, Any]]) -> float:
    """ADR 0021 decision 3: the exponential of the mean ``logprob`` over the
    entries of type ``word``. No words means no confidence.

    Spacing and audio-event entries are ignored, because a pause or a laugh
    says nothing about whether the words were heard correctly.
    """
    logprobs = [
        float(word["logprob"])
        for word in words
        if isinstance(word, dict)
        and word.get("type", "word") == "word"
        and isinstance(word.get("logprob"), int | float)
    ]
    if not logprobs:
        return 0.0
    return math.exp(sum(logprobs) / len(logprobs))


@runtime_checkable
class SpeechToText(Protocol):
    name: str

    async def transcribe(self, audio: bytes, *, filename: str = "voice.ogg") -> Transcript:
        """Raises SpeechTransientError, SpeechAuthError or SpeechError."""
        ...

    async def close(self) -> None: ...
