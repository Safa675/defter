"""Shared by the official-export importers: find their files, and keep one bad export from stopping a refresh.

An export can be dropped into its life folder as the downloaded zip or unpacked. Each importer parses every file
before it writes anything, and raises ValueError with a readable reason for a layout it does not know.
"""
from __future__ import annotations

import re
import sqlite3
import sys
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path

ERROR_FILE = ".import-error"


def export_files(folder: Path, pattern: re.Pattern) -> Iterator[tuple[str, str, bytes]]:
    """(zip name or "", path, content) of each matching file, loose or inside a zip, oldest file first so that a
    newer export can override an older one."""
    paths = sorted((p for p in folder.rglob("*") if p.is_file()), key=lambda p: (p.stat().st_mtime_ns, p.name))
    for path in paths:
        if path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as archive:
                for info in archive.infolist():
                    if not info.is_dir() and "__MACOSX" not in info.filename and pattern.search(info.filename):
                        yield path.name, info.filename, archive.read(info)
        else:
            relative = path.relative_to(folder).as_posix()
            if pattern.search(relative):
                yield "", relative, path.read_bytes()


def import_safely(conn: sqlite3.Connection, folder: Path, ingest: Callable[[], dict | None]) -> dict | None:
    """Run one importer. A failure rolls back its writes, so the previous records stay, and is written to
    ERROR_FILE for the Connections card; the rest of the refresh goes on."""
    marker = folder / ERROR_FILE
    conn.execute("SAVEPOINT export_import")
    try:
        stats = ingest()
    except Exception as exc:  # a bug or a new layout in one export must not stop mail, notes and the others
        conn.execute("ROLLBACK TO export_import")
        conn.execute("RELEASE export_import")
        reason = str(exc) if isinstance(exc, ValueError) else f"{type(exc).__name__}: {exc}"
        print(f"WARN: {folder.name} export not imported, earlier records are kept: {reason}", file=sys.stderr)
        marker.write_text(reason[:600], encoding="utf-8")
        return {"error": reason}
    conn.execute("RELEASE export_import")
    marker.unlink(missing_ok=True)
    return stats
