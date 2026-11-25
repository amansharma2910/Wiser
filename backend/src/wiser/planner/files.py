"""The only filesystem code in the system.

ADR 0010 puts the markdown course files on a named Docker volume, because
PRD sections 5.3 and 9.2 describe them as real files the agent reads and
writes rather than a projection of a database column. Before this phase
nothing in src/ wrote to disk at all, and the app container declared no
volumes, so a file written here would have disappeared on the next container
recreate.

Three properties are load bearing.

**Startup fails loudly on a bad directory.** The QA edge case is explicit: a
missing or unwritable directory must be found before a user is affected,
rather than at the first course.

**Writes are atomic.** A temporary file in the same directory followed by a
rename means a reader never sees half a course, and a crash during the write
leaves the previous version rather than a truncated one.

**The write happens before the Postgres commit.** That ordering is ADR 0010's
decision, and it is what makes a failed file write fail the step before it can
commit. The file is never the point of record: a file with no committed row is
inert and is overwritten when the step retries.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from wiser.logging import get_logger

log = get_logger(__name__)

COURSE_FILENAME = "course.md"


class CourseFileError(Exception):
    """The file could not be written. The step must fail before committing."""


class CourseFiles:
    def __init__(self, root: Path) -> None:
        self._root = Path(root)

    @property
    def root(self) -> Path:
        return self._root

    def ensure_writable(self) -> None:
        """Called at startup by every composition root."""
        try:
            self._root.mkdir(parents=True, exist_ok=True)
            probe = self._root / ".writable"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            raise CourseFileError(
                f"course files directory {self._root} is not writable: {exc}. "
                "In deployment this is the course_files volume; locally it is "
                "WISER_COURSE_FILES_DIR."
            ) from exc

    def path_for(self, slug: str) -> Path:
        return self._root / slug / COURSE_FILENAME

    def write(self, slug: str, content: str) -> Path:
        """Write one course file atomically and return its path."""
        return self.write_path(self.path_for(slug), content)

    def read_path(self, path: Path | str) -> str | None:
        """Phase 3 reads the file the planner wrote, by its stored path."""
        try:
            return Path(path).read_text(encoding="utf-8")
        except OSError:
            return None

    def read_contained(self, path: Path | str) -> str | None:
        """Dashboard C1. A read for a request path: only a file inside the
        course files directory, so a stored path can never reach elsewhere."""
        target = Path(path)
        try:
            if self._root.resolve() not in target.resolve().parents:
                return None
        except OSError:
            return None
        return self.read_path(target)

    def write_path(self, target: Path | str, content: str) -> Path:
        """The atomic write, by path. ADR 0013 decision 6: session entries
        are upserted into the planner's file through this same write."""
        target = Path(target)
        if self._root.resolve() not in target.resolve().parents:
            raise CourseFileError(f"{target} is outside the course files directory")
        slug = target.parent.name
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            handle, temporary = tempfile.mkstemp(
                dir=str(target.parent), prefix=".course-", suffix=".tmp"
            )
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, target)
            except BaseException:
                # Includes the deliberate crash point, which must not leave a
                # stray temporary file behind for the retry to trip over.
                Path(temporary).unlink(missing_ok=True)
                raise
        except OSError as exc:
            raise CourseFileError(f"could not write {target}: {exc}") from exc
        log.info("course file written", extra={"course_slug": slug, "bytes": len(content)})
        return target

    def read(self, slug: str) -> str | None:
        try:
            return self.path_for(slug).read_text(encoding="utf-8")
        except OSError:
            return None
