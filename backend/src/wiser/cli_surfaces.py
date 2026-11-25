"""Phase 5 commands: the voice calibration gate and its single-file probe.

* ``transcribe``: voice-answers S2. One local recording through the real
  adapter, printing the transcript, confidence and duration.
* ``voice-eval``: voice-answers M16 and VA-AC-17. A folder of labelled real
  recordings through the real adapter, accepted or rejected against
  parameter 49. The recordings are personal audio and stay outside the
  repository; only the labels file is checked in, and it must be confirmed
  by a person before the gate runs, as the Phase 4 eval sets are.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from wiser.config import get_settings
from wiser.factories import build_speech
from wiser.speech.base import SpeechError

VOICE_LABELS = Path(__file__).resolve().parents[2] / "evals" / "voice_set_labels.json"
CLEAR_GATE = 9
MUDDLED_GATE = 8
SET_SIZE = 10


def _read(path: Path) -> bytes:
    return path.read_bytes()


def _labels(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _exists(path: Path) -> bool:
    return path.is_file()


async def cmd_transcribe(args: argparse.Namespace) -> int:
    settings = get_settings()
    speech = build_speech(settings)
    if speech is None:
        print("No ElevenLabs key configured (WISER_ELEVENLABS_API_KEY).")
        return 2
    try:
        transcript = await speech.transcribe(_read(Path(args.file)))
    except SpeechError as exc:
        print(f"Transcription failed: {type(exc).__name__}: {exc}")
        return 1
    finally:
        await speech.close()
    threshold = settings.voice_confidence_threshold
    verdict = "accept" if transcript.text and transcript.confidence >= threshold else "reject"
    print(f"Transcript: {transcript.text}")
    print(f"Confidence: {transcript.confidence:.3f} (threshold {threshold}): {verdict}")
    print(f"Duration:   {transcript.duration_secs} seconds")
    return 0


async def cmd_voice_eval(args: argparse.Namespace) -> int:
    settings = get_settings()
    labels_path = Path(args.labels) if args.labels else VOICE_LABELS
    data = _labels(labels_path)
    if not data.get("confirmed"):
        print(f"{labels_path} is not confirmed. A person confirms the labels first.")
        return 3
    files: dict[str, str] = data.get("files", {})
    counts = {label: sum(1 for v in files.values() if v == label) for label in ("clear", "muddled")}
    if counts != {"clear": SET_SIZE, "muddled": SET_SIZE}:
        print(f"The set needs {SET_SIZE} clear and {SET_SIZE} muddled files, has {counts}.")
        return 3
    speech = build_speech(settings)
    if speech is None:
        print("No ElevenLabs key configured (WISER_ELEVENLABS_API_KEY).")
        return 2
    threshold = settings.voice_confidence_threshold
    directory = Path(args.directory)
    accepted = {"clear": 0, "muddled": 0}
    try:
        for name, label in sorted(files.items()):
            path = directory / name
            if not _exists(path):
                print(f"Missing recording: {path}")
                return 3
            try:
                transcript = await speech.transcribe(_read(path), filename=name)
            except SpeechError as exc:
                print(f"{name}: failed ({type(exc).__name__}); counted as rejected")
                continue
            ok = bool(transcript.text) and transcript.confidence >= threshold
            accepted[label] += int(ok)
            print(
                f"{name} [{label}] confidence {transcript.confidence:.3f}: "
                f"{'accept' if ok else 'reject'}"
            )
    finally:
        await speech.close()
    clear_ok = accepted["clear"]
    muddled_rejected = SET_SIZE - accepted["muddled"]
    print(
        f"\nClear accepted: {clear_ok} of {SET_SIZE} (gate {CLEAR_GATE}). "
        f"Muddled rejected: {muddled_rejected} of {SET_SIZE} (gate {MUDDLED_GATE}). "
        f"Threshold {threshold}."
    )
    return 0 if clear_ok >= CLEAR_GATE and muddled_rejected >= MUDDLED_GATE else 1


def register(sub) -> dict:
    transcribe = sub.add_parser("transcribe", help="transcribe one local recording (voice S2)")
    transcribe.add_argument("file")
    voice = sub.add_parser("voice-eval", help="the voice threshold calibration gate (VA-AC-17)")
    voice.add_argument("directory", help="the folder holding the labelled recordings")
    voice.add_argument("--labels", default=None, help=f"defaults to {VOICE_LABELS}")
    # Neither needs the database, so both run without a runtime.
    return {"transcribe": cmd_transcribe, "voice-eval": cmd_voice_eval}
