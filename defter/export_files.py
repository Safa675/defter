"""Shared by the official-export importers: find their files, and keep one bad export from stopping a refresh.

An export can be dropped into its life folder as the downloaded zip or unpacked. Each importer parses every file
before it writes anything, and raises ValueError with a readable reason for a layout it does not know.
"""
from __future__ import annotations

import re
import sqlite3
import sys
import zipfile
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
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


def merge_files(files: Iterable[Iterable[tuple]]) -> dict:
    """{key: rows} over several files of (key, row). A row that two exports repeat is one; the same row twice in
    one file is two. A later file's copy of a row replaces an earlier one."""
    merged: dict = {}
    for rows in files:
        here: dict = {}
        for key, row in rows:
            here.setdefault(key, []).append(row)
        for key, group in here.items():
            if len(group) >= len(merged.get(key, ())):
                merged[key] = group
    return merged


def own_names(me: set[str], found: list[str], threads: list[set[str]]) -> str | None:
    """Which participant is you: a me.txt entry, else a name the export gives as its owner's, else the only one
    present in more conversations than anybody else."""
    everyone = set().union(*threads) if threads else set()
    for wanted in (me, found):
        folded = {" ".join(name.split()).casefold() for name in wanted}
        if hit := sorted(name for name in everyone if " ".join(name.split()).casefold() in folded):
            return hit[0]
    ranked = Counter(name for members in threads for name in members).most_common(2)
    if ranked and len(threads) > 1 and (len(ranked) == 1 or ranked[0][1] > ranked[1][1]):
        return ranked[0][0]
    return None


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
