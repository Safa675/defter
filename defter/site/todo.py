"""The owner's todo lists: one Markdown file, a `# ` title for each list, that the page edits in place while agents edit the same file directly.

The page saves by itself after each change. A save names the version of the file it started from and is refused if the
file is no longer that version; the page then combines both sides (todo-model.js) and saves again. The file is written
at every save, and committed once the owner pauses, so one sitting is one commit.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import subprocess
import sys
import threading
import time
from pathlib import Path

from defter.site import note_editor
from defter.site.record_search import TODO_PATH
from defter.tools.brain import brain_checks as vault_checks

Refused = vault_checks.Refused
NEW_HEADER = "pinned: true\nupdated: "
COMMIT_IDLE = 10  # seconds without a save before the commit; until then a sync carries the edit only as a git stash
COMMIT_LIMIT = 60  # and at most this long after the first uncommitted save
RETRIES = 5


def file(vault: Path) -> Path:
    return vault / "notes" / f"{TODO_PATH}.md"


def _bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _settled(path: Path) -> bytes | None:
    """The file once two reads agree: a tool that rewrites it in place empties it first."""
    raw = _bytes(path)
    for _ in range(20):
        time.sleep(0.03)
        again = _bytes(path)
        if again == raw:
            break
        raw = again
    return raw


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _shown(path: Path, raw: bytes) -> dict:
    _header, _meta, body = note_editor.split_raw(raw.decode("utf-8"))
    edited = dt.datetime.fromtimestamp(path.stat().st_mtime, note_editor.TZ)
    return {"body": body.lstrip("\n"), "sha256": _sha256(raw), "edited": edited.isoformat(timespec="seconds")}


def read(vault: Path, known: str = "") -> dict:
    """The todo as it is in the file, or `same` if the page already has this version.

    Under the vault's lock: brain-sync puts uncommitted edits aside for a moment, and that is not a change to show.
    """
    path = file(vault)
    with vault_checks.vault_lock(wait=0 if known else 10):
        raw = _bytes(path)
        if known and raw is not None and _sha256(raw) == known:
            return {"same": True}
        raw = _settled(path)
        if raw is None:
            if known:
                raise Refused("missing", "the todo file is gone")
            return {"body": "# Todo\n", "sha256": "", "edited": ""}
        return _shown(path, raw)


def save(vault: Path, body: str, sha256: str) -> dict:
    """Write the todo if the file is still the version the page started from. `sha256` is '' for a file not there yet."""
    if not isinstance(body, str) or not isinstance(sha256, str):
        raise ValueError("todo")
    if len(body.encode("utf-8")) > note_editor.MAX_NOTE_BYTES:
        raise ValueError("todo too large")
    path = file(vault)
    today = note_editor._today()
    with vault_checks.vault_lock(wait=10):
        raw = _bytes(path)
        if (raw is None) != (not sha256) or (raw is not None and _sha256(raw) != sha256):
            raw = _settled(path)
            if raw is None and sha256:
                raise Refused("missing", "the todo file is gone")
            if raw is not None and _sha256(raw) != sha256:
                raise Refused("changed", "the todo was changed on disk")
        header = note_editor.split_raw(raw.decode("utf-8"))[0] if raw is not None else NEW_HEADER + today
        text = note_editor.compose_note(header, body, pinned=None, today=today)
        note_editor._atomic_write(path, text)
        return _shown(path, text.encode("utf-8"))


def commit(db_path: Path, vault: Path) -> None:
    """Commit the saved todo and bring its copy in the search index up to date."""
    path = file(vault)
    with vault_checks.vault_lock():
        if path.is_file():
            note_editor._commit_if_repo(vault, path, f"note: edit {TODO_PATH}")
    note_editor.index_file(db_path, vault, TODO_PATH)


class LateCommit:
    """Runs the commit once saves pause, and again later if git or the vault is busy."""

    def __init__(self, idle: float = COMMIT_IDLE, limit: float = COMMIT_LIMIT):
        self.idle, self.limit = idle, limit
        self._lock = threading.Lock()
        self._work = self._timer = self._first = None
        self._failed = 0

    def later(self, work) -> None:
        with self._lock:
            now = time.monotonic()
            self._first = self._first or now
            self._work = work
            if self._timer:
                self._timer.cancel()
            self._timer = threading.Timer(max(0.0, min(self.idle, self._first + self.limit - now)), self.run)
            self._timer.daemon = True
            self._timer.start()

    def run(self) -> None:
        """Commit now whatever is waiting; also called when the site stops."""
        with self._lock:
            work, self._work, self._first = self._work, None, None
            if self._timer:
                self._timer.cancel()
        if work is None:
            return
        try:
            work()
            self._failed = 0
        except (Refused, RuntimeError, OSError, subprocess.SubprocessError) as ex:
            # The edit is safe in the file. An agent may hold git's lock just now.
            self._failed += 1
            sys.stderr.write(f"todo: commit failed ({type(ex).__name__}), attempt {self._failed}\n")
            if self._failed < RETRIES:
                self.later(work)
            else:
                self._failed = 0
