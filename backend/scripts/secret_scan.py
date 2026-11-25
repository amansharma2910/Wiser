#!/usr/bin/env python3
"""Secret scanner (automated test case 25, AC-21).

Scans every file git is tracking for anything that looks like a live
credential. Run by pre-commit before a commit exists and by CI on push, which
is the two-layer arrangement ADR 0006 chose because a solo project has no
reviewer to catch a skipped check.

The bot token is the most sensitive value in the system: anyone holding it
controls the bot completely. A single hit means rotating that credential, not
editing the file and moving on.

A line may be exempted with the marker ``secret-scan:allow``. Use it only for
values that are provably not credentials, such as the fake token the test
suite drives its in-memory Bot API with.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ALLOW_MARKER = "secret-scan:allow"

# Values that are obviously placeholders rather than credentials.
PLACEHOLDER_HINTS = (
    "example",
    "changeme",
    "change-me",
    "your-",
    "your_",
    "placeholder",
    "redacted",
    "xxxx",
    "<",
    "dummy",
    "not-a-real",
    "test-key",
)

PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("telegram bot token", re.compile(r"\d{6,12}:[A-Za-z0-9_-]{30,}")),
    ("resend api key", re.compile(r"\bre_[A-Za-z0-9]{8,}_[A-Za-z0-9]{10,}\b")),
    ("posthog project key", re.compile(r"\bphc_[A-Za-z0-9]{20,}\b")),
    # ADR 0006's Phase 2 amendment. An OpenRouter key would otherwise be
    # caught only by the generic quoted-assignment rule below, which is
    # weaker. Exa keys have no distinctive prefix and still rely on that rule.
    ("openrouter api key", re.compile(r"\bsk-or-v1-[A-Za-z0-9]{32,}\b")),
    # Phase 3 (ADRs 0013 and 0015). The Google client secret and a mem0 key
    # have distinctive prefixes; the Fernet token key does not and relies on
    # the generic rule.
    ("google oauth client secret", re.compile(r"\bGOCSPX-[A-Za-z0-9_-]{20,}\b")),
    ("mem0 api key", re.compile(r"\bm0-[A-Za-z0-9]{30,}\b")),
    # Phase 5 (P5-AC-3). ElevenLabs keys carry an sk_ prefix; Composio and
    # Octen keys have no published prefix and rely on the generic rule below,
    # which matches any api_key assignment.
    ("elevenlabs api key", re.compile(r"\bsk_[a-f0-9]{40,}\b")),
    ("aws access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    # P5-AC-3. An unquoted environment assignment, as a .env line holds it.
    # The generic rule below needs a word boundary before "api_key", which
    # WISER_COMPOSIO_API_KEY has not, so a real Composio or Octen key in a
    # .env-style line was missed. A ${VAR} reference is not a value.
    (
        "environment credential",
        re.compile(r"\b[A-Z][A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD)\s*=\s*([^\s\"'#$]{16,})"),
    ),
    ("private key block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    (
        "assigned credential",
        re.compile(
            # (?:\b|_) so a prefixed name such as composio_api_key matches:
            # an underscore is a word character, so \b alone missed it.
            r"(?i)(?:\b|_)(?:password|passwd|secret|api[_-]?key|access[_-]?token|bot[_-]?token)"
            r"\b\s*[:=]\s*[\"']([^\"'\s]{8,})[\"']"
        ),
    ),
]

SKIP_SUFFIXES = {".lock", ".png", ".jpg", ".jpeg", ".gif", ".pdf", ".ico", ".woff", ".woff2"}
SKIP_NAMES = {"uv.lock", "package-lock.json", "pnpm-lock.yaml"}


def repo_root() -> Path:
    """The git toplevel, so the scan covers the whole monorepo.

    This runs from three different working directories: pre-commit at the
    repo root, pytest from backend, and CI from the root. Anchoring on git
    rather than on the cwd means all three scan the same thing.
    """
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True
    )
    return Path(result.stdout.strip())


def tracked_files(root: Path) -> list[Path]:
    """Tracked files, plus untracked files that are not gitignored.

    AC-21 asks for a scan of tracked files. Including files that are merely
    staged for existence catches a credential before it is ever committed,
    which is the only time the catch is cheap.
    """
    result = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root,
        capture_output=True,
        check=True,
    )
    names = [n for n in result.stdout.decode().split("\0") if n]
    return [root / name for name in names]


def is_placeholder(value: str) -> bool:
    lowered = value.lower()
    return any(hint in lowered for hint in PLACEHOLDER_HINTS)


def scan_line(line: str) -> list[str]:
    if ALLOW_MARKER in line:
        return []
    findings = []
    for label, pattern in PATTERNS:
        match = pattern.search(line)
        if not match:
            continue
        captured = match.group(1) if match.groups() else match.group(0)
        if is_placeholder(captured):
            continue
        findings.append(label)
    return findings


def scan(root: Path) -> list[tuple[Path, int, str]]:
    hits: list[tuple[Path, int, str]] = []
    for path in tracked_files(root):
        if path.suffix in SKIP_SUFFIXES or path.name in SKIP_NAMES:
            continue
        if path.name == "secret_scan.py":
            # The scanner holds the patterns it is looking for.
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError, IsADirectoryError):
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            for label in scan_line(line):
                hits.append((path.relative_to(root), number, label))
    return hits


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="scan tracked files for credentials")
    parser.add_argument("--root", default=None, help="repository root (default: git toplevel)")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve() if args.root else repo_root()

    hits = scan(root)
    if not hits:
        print("secret scan: clean")
        return 0
    for path, number, label in hits:
        print(f"{path}:{number}: possible {label}", file=sys.stderr)
    print(
        f"\nsecret scan found {len(hits)} candidate credential(s). "
        "If any is real, rotate it before anything else.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
