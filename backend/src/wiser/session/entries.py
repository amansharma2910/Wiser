"""Session entries in the markdown course file (ADR 0013 decision 6).

The planner renders the file whole, once, at approval. After that the file
gains entries, each a block bracketed by hidden markers naming its kind and
key. The writer replaces the block with the same marker or appends it under
its section, so a retried step overwrites its own entry rather than
duplicating it (ML-AC-1). A damaged marker, from a hand edit, is refused
rather than guessed at, and fails the step loudly (ML-AC-2).
"""

from __future__ import annotations

import re

SECTION_HEADING = "## Sessions"
# Memory-layer M2. What was reported to the learner, as PRD section 5.3 names.
REPORTED_HEADING = "## Reported to the learner"


class EntryError(Exception):
    """The file's markers are damaged. The step must fail before committing."""


def _open(kind: str, key: str) -> str:
    return f"<!-- wiser:{kind}:{key} -->"


def _close(kind: str, key: str) -> str:
    return f"<!-- /wiser:{kind}:{key} -->"


_ANY_OPEN = re.compile(r"<!-- wiser:([a-z]+):([\w-]+) -->")
_ANY_CLOSE = re.compile(r"<!-- /wiser:([a-z]+):([\w-]+) -->")


def check_markers(content: str) -> None:
    """Every opening marker has exactly one closing marker after it, and no
    marker appears twice."""
    opens = [m.groups() for m in _ANY_OPEN.finditer(content)]
    closes = [m.groups() for m in _ANY_CLOSE.finditer(content)]
    if len(set(opens)) != len(opens) or len(set(closes)) != len(closes):
        raise EntryError("a course file marker appears more than once")
    if set(opens) != set(closes):
        raise EntryError("a course file marker is missing its pair")
    for kind, key in opens:
        if content.index(_open(kind, key)) > content.index(_close(kind, key)):
            raise EntryError("a course file marker closes before it opens")


def upsert(content: str, *, kind: str, key: str, body: str, section: str = SECTION_HEADING) -> str:
    """The file with this entry replaced or appended. Pure, so the same
    inputs give byte-identical output, which is what makes a retry safe."""
    check_markers(content)
    block = f"{_open(kind, key)}\n{body.strip()}\n{_close(kind, key)}"
    start, end = _open(kind, key), _close(kind, key)
    if start in content:
        head, rest = content.split(start, 1)
        _, tail = rest.split(end, 1)
        return f"{head}{block}{tail}"
    if section in content:
        # Appended at the end of its own section, before the next heading.
        head, rest = content.split(section, 1)
        following = rest.find("\n## ")
        body_part, tail = (rest, "") if following < 0 else (rest[:following], rest[following:])
        return f"{head}{section}{body_part.rstrip()}\n\n{block}\n{tail}"
    base = content.rstrip("\n")
    return f"{base}\n\n{section}\n\n{block}\n"


def count_blocks(content: str, *, kind: str, key: str) -> int:
    return content.count(_open(kind, key))


UPDATE_LOG_HEADING = "## Update log"
_BLOCK = re.compile(r"<!-- wiser:([a-z]+):([\w-]+) -->\n(.*?)\n<!-- /wiser:\1:\2 -->", re.S)
_UPDATE = re.compile(r"^- \*\*(.+?)\*\*: (.*)$")


def log_entries(content: str) -> list[dict[str, str]]:
    """Dashboard C1. The file's append-only part, in file order: the
    planner's update log lines and every marked entry (sessions, re-plans,
    verifier notes, what was reported to the learner), each with the section
    it sits under. Read-only; nothing here is written back."""
    out: list[tuple[int, dict[str, str]]] = []
    headings = [(m.start(), m.group(0)) for m in re.finditer(r"(?m)^## .+$", content)]

    def section_at(index: int) -> str:
        current = ""
        for start, heading in headings:
            if start > index:
                break
            current = heading[3:].strip()
        return current

    for match in _BLOCK.finditer(content):
        kind, key, body = match.groups()
        out.append(
            (
                match.start(),
                {"kind": kind, "key": key, "section": section_at(match.start()),
                 "body": body.strip()},
            )
        )  # fmt: skip
    if UPDATE_LOG_HEADING in content:
        start = content.index(UPDATE_LOG_HEADING)
        following = content.find("\n## ", start + len(UPDATE_LOG_HEADING))
        region = content[start : following if following >= 0 else len(content)]
        position = start
        for line in region.splitlines(keepends=True):
            found = _UPDATE.match(line.strip())
            at, position = position, position + len(line)
            if found:
                out.append(
                    (
                        at,
                        {"kind": "update", "key": found.group(1), "section": "Update log",
                         "body": found.group(2).strip()},
                    )
                )  # fmt: skip
    return [entry for _, entry in sorted(out, key=lambda pair: pair[0])]
