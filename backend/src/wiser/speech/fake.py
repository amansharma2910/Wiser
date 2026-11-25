"""A scripted speech to text adapter for tests and keyless development."""

from __future__ import annotations

from collections import deque

from wiser.speech.base import SpeechError, Transcript


class FakeSpeechToText:
    name = "fake"

    def __init__(self) -> None:
        self._script: deque[Transcript | SpeechError] = deque()
        self.default = Transcript(
            text="a fake transcript", confidence=0.95, duration_secs=5.0, vendor="fake"
        )
        self.calls: list[int] = []

    def say(
        self, text: str, *, confidence: float = 0.95, duration_secs: float | None = 5.0
    ) -> None:
        """Queue the next transcript."""
        self._script.append(
            Transcript(text=text, confidence=confidence, duration_secs=duration_secs, vendor="fake")
        )

    def fail_with(self, error: SpeechError) -> None:
        self._script.append(error)

    async def transcribe(self, audio: bytes, *, filename: str = "voice.ogg") -> Transcript:
        self.calls.append(len(audio))
        item = self._script.popleft() if self._script else self.default
        if isinstance(item, SpeechError):
            raise item
        return item

    async def close(self) -> None:
        return None
