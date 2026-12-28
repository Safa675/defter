"""Import a local Google Keep snapshot into the private timeline index."""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import tempfile
from contextlib import closing
from pathlib import Path

from defter.timeline.ingest import Batch, drop_other_snapshots
from defter.timeline.timeutil import DEFAULT_TZ


def save_takeout(folder: Path, notes: list[dict]) -> None:
    """Replace the complete Takeout snapshot after all parts have been read."""
    _save(folder / "takeout.json", {"capturedAt": dt.datetime.now(dt.timezone.utc).isoformat(), "notes": notes})


def _save(path: Path, snapshot: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            json.dump(snapshot, out, ensure_ascii=False)
            out.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def ingest_keep(conn, folder: Path) -> int | None:
    snapshots = [path for path in (folder / "takeout.json", folder / "browser.json") if path.is_file()]
    if not snapshots:
        conn.execute("DELETE FROM source WHERE kind='google-keep'")
        return None
    source = max(snapshots, key=lambda path: path.stat().st_mtime_ns)
    snapshot = json.loads(source.read_text(encoding="utf-8"))
    imported = dt.datetime.fromisoformat(snapshot["capturedAt"])
    batch = Batch(conn, "google-keep", folder, "defter.keep@1", snapshot=imported.isoformat())
    drop_other_snapshots(conn, "google-keep", batch.source_id)
    seen = set()
    for note in snapshot["notes"]:
        if note.get("isTrashed"):
            continue
        created = note.get("createdTimestampUsec")
        updated = note.get("userEditedTimestampUsec") or created
        external_id = str(note.get("id") or (f"created:{created}" if created else note["exportName"]))
        if external_id in seen:
            continue
        seen.add(external_id)
        stamp = dt.datetime.fromtimestamp(updated / 1_000_000, dt.timezone.utc) if updated else imported
        items = [{"text": item.get("text", ""), "checked": bool(item.get("isChecked"))}
                 for item in note.get("listContent", [])]
        text = note.get("textContent") or "\n".join(item["text"] for item in items)
        batch.event(
            external_id, "keep_note", stamp,
            time_quality="exact" if updated else "day",
            title=note.get("title") or None, body=text,
            payload={
                "pinned": bool(note.get("isPinned")),
                "archived": bool(note.get("isArchived")),
                "labels": [label["name"] for label in note.get("labels", [])],
                "items": items,
                "imported_day": imported.astimezone(DEFAULT_TZ).date().isoformat(),
                "has_edit_date": bool(updated),
                "source_file": str(source),
                "original": note.get("sourceUrl"),
            },
        )
    return batch.count


def save_browser_keep(index: Path, folder: Path, notes: list[dict]) -> int | None:
    """Update only Keep, under the same lock used by the full Defter refresh."""
    from .store import connect_live_rw

    index, folder = index.resolve(strict=True), folder.resolve()
    path = folder / "browser.json"
    with open(index.with_suffix(".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with closing(connect_live_rw(index)) as conn, conn:
            mode = conn.execute("SELECT value FROM meta WHERE key='brain_mode'").fetchone()
            if mode is None or mode[0] != "private":
                raise ValueError("Google Keep sync needs the private local index")
            if path.is_file() and json.loads(path.read_text(encoding="utf-8"))["notes"] == notes:
                if conn.execute("SELECT 1 FROM source WHERE kind='google-keep'").fetchone():
                    return None
            _save(path, {"capturedAt": dt.datetime.now(dt.timezone.utc).isoformat(), "notes": notes})
            return ingest_keep(conn, folder)
