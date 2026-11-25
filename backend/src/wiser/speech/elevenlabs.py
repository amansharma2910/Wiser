"""ElevenLabs speech to text, hand-rolled on httpx (ADR 0021 decision 2).

``POST /v1/speech-to-text`` with the ``xi-api-key`` header and a multipart
body: the Telegram OGG/Opus bytes as received, the model, the fixed language
and word timestamps, which is what returns the per-word ``logprob`` the
confidence rule reads. The audio is held in memory for the call and never
written anywhere.
"""

from __future__ import annotations

from typing import Any

import httpx

from wiser.speech.base import (
    SpeechAuthError,
    SpeechError,
    SpeechTransientError,
    Transcript,
    confidence_from_words,
)


class ElevenLabsSpeechToText:
    name = "elevenlabs"

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://api.elevenlabs.io",
        model: str = "scribe_v3",
        language: str = "en",
        timeout: float = 30.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("an ElevenLabs API key is required")
        self._key = api_key
        self._url = f"{base_url.rstrip('/')}/v1/speech-to-text"
        self._model = model
        self._language = language
        self._timeout = timeout
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def transcribe(self, audio: bytes, *, filename: str = "voice.ogg") -> Transcript:
        data = {
            "model_id": self._model,
            "language_code": self._language,
            "timestamps_granularity": "word",
            "tag_audio_events": "false",
        }
        files = {"file": (filename, audio, "audio/ogg")}
        try:
            response = await self._client.post(
                self._url,
                headers={"xi-api-key": self._key},
                data=data,
                files=files,
                timeout=self._timeout,
            )
        except httpx.TimeoutException as exc:
            raise SpeechTransientError("speech to text timed out") from exc
        except httpx.HTTPError as exc:
            raise SpeechTransientError(f"speech to text failed: {type(exc).__name__}") from exc

        if response.status_code in (401, 403):
            raise SpeechAuthError(f"ElevenLabs rejected the API key ({response.status_code})")
        if response.status_code == 429 or 500 <= response.status_code < 600:
            raise SpeechTransientError(f"speech to text returned {response.status_code}")
        if response.status_code >= 400:
            raise SpeechError(f"speech to text returned {response.status_code}")
        try:
            body: Any = response.json()
        except ValueError as exc:
            raise SpeechError("speech to text returned a non-JSON body") from exc
        if not isinstance(body, dict):
            raise SpeechError("speech to text returned a non-object body")

        text = body.get("text")
        words = body.get("words") or []
        duration = body.get("audio_duration_secs")
        return Transcript(
            text=text.strip() if isinstance(text, str) else "",
            confidence=confidence_from_words(words if isinstance(words, list) else []),
            duration_secs=float(duration) if isinstance(duration, int | float) else None,
            vendor=self.name,
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
