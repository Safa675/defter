"""Read, edit, pin, toggle checklists, and create curated Markdown notes in the owner's vault."""
from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from defter import store as brain_store
from defter.maintenance import module as brain_module
from defter.site import record_search
from defter.timeline import db as timeline_db
from defter.tools.brain import brain_checks as vault_checks

TZ = ZoneInfo("Europe/Istanbul")
MAX_NOTE_BYTES = 500_000
TASK_LINE_RE = re.compile(r"^(\s*[-*+]\s+\[)([ xX])(\]\s+)")
FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n", re.S)
PIN_LINE_RE = re.compile(r"^pinned\s*:", re.M)
UPDATED_LINE_RE = re.compile(r"^updated\s*:", re.M)
SLUG_BAD = re.compile(r"[^a-z0-9]+")

Refused = vault_checks.Refused
editable_path = record_search.editable_note_path


def _today() -> str:
    return dt.datetime.now(TZ).date().isoformat()


def split_raw(text: str) -> tuple[str | None, dict[str, str], str]:
    """Split a Markdown file into (raw_frontmatter_or_None, parsed_meta, body_after_frontmatter)."""
    m = FRONTMATTER_RE.match(text)
    if not m:
        return None, {}, text
    header = m.group(1)
    body = text[m.end():]
    meta: dict[str, str] = {}
    for line in header.splitlines():
        key, sep, value = line.partition(": ")
        if sep and not key.startswith((" ", "-")):
            meta[key.strip()] = value.strip()
    return header, meta, body


def is_pinned(meta: dict[str, str]) -> bool:
    return brain_store.yaml_scalar(meta.get("pinned", "")).strip().lower() in ("true", "1", "yes")


def compose_note(header: str | None, body: str, *, pinned: bool | None, today: str) -> str:
    """Rebuild file text while preserving existing frontmatter fields and updating pinned/updated."""
    clean_body = body.replace("\r\n", "\n").replace("\r", "\n").lstrip("\n")
    if not clean_body.endswith("\n"):
        clean_body += "\n"
    if header is None:
        if pinned is True:
            return f"---\npinned: true\nupdated: {today}\n---\n\n{clean_body}"
        return clean_body
    lines = header.splitlines()
    if pinned is True:
        if any(PIN_LINE_RE.match(ln) for ln in lines):
            lines = ["pinned: true" if PIN_LINE_RE.match(ln) else ln for ln in lines]
        else:
            lines.insert(0, "pinned: true")
    elif pinned is False:
        lines = [ln for ln in lines if not PIN_LINE_RE.match(ln)]
    if any(UPDATED_LINE_RE.match(ln) for ln in lines):
        lines = [f"updated: {today}" if UPDATED_LINE_RE.match(ln) else ln for ln in lines]
    elif lines:
        lines.append(f"updated: {today}")
    if not lines:
        return clean_body
    return "---\n" + "\n".join(lines) + "\n---\n\n" + clean_body


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp_f:
        tmp = Path(tmp_f.name)
        try:
            tmp_f.write(text)
            tmp_f.flush()
            os.fsync(tmp_f.fileno())
            tmp_f.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _commit_if_repo(vault: Path, path: Path, message: str) -> None:
    if not vault_checks.is_repo(vault):
        return
    rel = path.relative_to(vault).as_posix()
    vault_checks.commit(vault, [rel], message)


def _update_db_row(db_path: Path, vault: Path, event_id: int, key: str, path: Path,
                   meta: dict[str, str], body: str, today: str) -> dict:
    redact = brain_module()["load_redactor"](vault)
    redacted_body, _ = redact(body)
    title = redact(brain_store.note_title(meta, redacted_body, path))[0]
    day, basis = brain_store.note_day(meta, path, dt.datetime.now(dt.timezone.utc))
    if basis == "mtime":
        day = dt.date.fromisoformat(today)
    refs = re.findall(r"(?<!\w)(?:session|note|event):[A-Za-z0-9_.:%/@+-]+", redacted_body)
    pinned = is_pinned(meta)
    start_utc = dt.datetime.combine(day, dt.time(), dt.timezone.utc).isoformat()
    with open(db_path.with_suffix(".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with closing(brain_store.connect_live_rw(db_path)) as conn:
            conn.row_factory = sqlite3.Row
            row = record_search.find_row(conn, event_id, key, ("brain_note",))
            if row is None:
                raise Refused("missing", "note no longer in index")
            payload = json.loads(row["payload"] or "{}")
            payload["evidence_refs"] = refs
            payload["date_basis"] = basis
            payload["source_file"] = str(path.resolve())
            if pinned:
                payload["pinned"] = True
            else:
                payload.pop("pinned", None)
            with conn:
                conn.execute(
                    "UPDATE event SET title=?, body=?, local_date=?, start_utc=?, payload=? WHERE id=?",
                    (title, redacted_body, day.isoformat(), start_utc,
                     json.dumps(payload, ensure_ascii=False), row["id"]),
                )
            fresh = record_search.read(conn, row["id"], key, "", 0, vault=vault)
            if fresh is None:
                raise Refused("missing", "note could not be re-read")
            return fresh


def read_source(conn: sqlite3.Connection, vault: Path, event_id: int, key: str) -> dict | None:
    """Return the full unchunked Markdown body from disk for editing."""
    row = record_search.find_row(conn, event_id, key, ("brain_note",))
    if row is None:
        return None
    payload = json.loads(row["payload"] or "{}")
    note_path = payload.get("note_path")
    path = editable_path(vault, note_path)
    if path is None:
        return None
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    _header, meta, body = split_raw(text)
    return {
        "id": row["id"],
        "key": record_search.source_key(row),
        "note_path": note_path,
        "title": brain_store.note_title(meta, body, path),
        "body": body.lstrip("\n"),
        "pinned": is_pinned(meta),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def save_note(db_path: Path, vault: Path, event_id: int, key: str, body: str, *,
              pinned: bool | None = None, expected_sha256: str | None = None) -> dict:
    """Save an edited curated note to disk, commit only that file, and update the live SQLite row."""
    if not isinstance(body, str) or not body.strip():
        raise ValueError("empty note body")
    if len(body.encode("utf-8")) > MAX_NOTE_BYTES:
        raise ValueError("note too large")
    if pinned is not None and not isinstance(pinned, bool):
        raise ValueError("pinned must be boolean")
    today = _today()
    with vault_checks.vault_lock():
        with closing(timeline_db.open_ro(db_path)) as conn:
            conn.row_factory = sqlite3.Row
            row = record_search.find_row(conn, event_id, key, ("brain_note",))
            if row is None:
                raise Refused("missing", "note not found")
            note_path = json.loads(row["payload"] or "{}").get("note_path")
        path = editable_path(vault, note_path)
        if path is None:
            raise Refused("readonly", "note is not editable")
        raw = path.read_bytes()
        current_sha = hashlib.sha256(raw).hexdigest()
        if expected_sha256 and current_sha != expected_sha256:
            raise Refused("changed", "note was modified on disk")
        header, _old_meta, _old_body = split_raw(raw.decode("utf-8"))
        updated_text = compose_note(header, body, pinned=pinned, today=today)
        _atomic_write(path, updated_text)
        _commit_if_repo(vault, path, f"note: edit {note_path}")
        _h, new_meta, new_body = split_raw(updated_text)
        fresh = _update_db_row(db_path, vault, event_id, key, path, new_meta, new_body, today)
        fresh["sha256"] = _sha256(path)
        return fresh


def toggle_task(db_path: Path, vault: Path, event_id: int, key: str,
                task_index: int, checked: bool) -> dict:
    """Toggle the Nth Markdown `- [ ]` / `- [x]` checkbox in an editable note."""
    if not isinstance(task_index, int) or isinstance(task_index, bool) or task_index < 0:
        raise ValueError("task_index")
    if not isinstance(checked, bool):
        raise ValueError("checked")
    today = _today()
    with vault_checks.vault_lock():
        with closing(timeline_db.open_ro(db_path)) as conn:
            conn.row_factory = sqlite3.Row
            row = record_search.find_row(conn, event_id, key, ("brain_note",))
            if row is None:
                raise Refused("missing", "note not found")
            note_path = json.loads(row["payload"] or "{}").get("note_path")
        path = editable_path(vault, note_path)
        if path is None:
            raise Refused("readonly", "note is not editable")
        raw_text = path.read_text(encoding="utf-8")
        header, meta, body = split_raw(raw_text)
        body_clean = body.lstrip("\n")
        _tokens, tasks = record_search.task_tokens(body_clean)
        if task_index >= len(tasks):
            raise Refused("changed", "task item moved or removed")
        _tok_idx, line_no, _was_checked = tasks[task_index]
        lines = body_clean.splitlines()
        if line_no < 0 or line_no >= len(lines):
            raise Refused("changed", "task line out of range")
        m = TASK_LINE_RE.match(lines[line_no])
        if not m:
            raise Refused("changed", "task syntax changed")
        mark = "x" if checked else " "
        lines[line_no] = f"{m.group(1)}{mark}{m.group(3)}{lines[line_no][m.end():]}"
        new_body_text = "\n".join(lines) + "\n"
        updated_text = compose_note(header, new_body_text, pinned=is_pinned(meta) or None, today=today)
        _atomic_write(path, updated_text)
        _commit_if_repo(vault, path, f"note: toggle task in {note_path}")
        _h, new_meta, new_body = split_raw(updated_text)
        fresh = _update_db_row(db_path, vault, event_id, key, path, new_meta, new_body, today)
        fresh["sha256"] = _sha256(path)
        return fresh


def _slugify(title: str) -> str:
    folded = vault_checks.fold(title).strip().lower()
    slug = SLUG_BAD.sub("-", folded).strip("-")[:60]
    return slug or "note"


def create_note(db_path: Path, vault: Path, title: str, body: str = "", *,
                folder: str = "personal/lists", pinned: bool = False) -> dict:
    """Create a new Markdown note inside `vault/notes/<folder>/`, commit it, and index it live."""
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 160:
        raise ValueError("title")
    if not isinstance(body, str) or len(body.encode("utf-8")) > MAX_NOTE_BYTES:
        raise ValueError("body")
    if not isinstance(pinned, bool):
        raise ValueError("pinned")
    folder_clean = (folder or "personal/lists").strip().strip("/")
    if not folder_clean or "\0" in folder_clean or ".." in folder_clean.split("/"):
        raise ValueError("folder")
    clean_title = title.strip()
    today = _today()
    notes_root = (vault / "notes").resolve()
    target_dir = (notes_root / folder_clean).resolve()
    if not target_dir.is_relative_to(notes_root):
        raise ValueError("folder")

    with vault_checks.vault_lock():
        target_dir.mkdir(parents=True, exist_ok=True)
        base_slug = _slugify(clean_title)
        slug = base_slug
        n = 2
        while (target_dir / f"{slug}.md").exists():
            slug = f"{base_slug}-{n}"
            n += 1
        path = target_dir / f"{slug}.md"
        note_path = path.relative_to(notes_root).with_suffix("").as_posix()
        body_clean = body.replace("\r\n", "\n").replace("\r", "\n").lstrip("\n")
        if not body_clean.startswith("# "):
            body_clean = f"# {clean_title}\n\n{body_clean}" if body_clean else f"# {clean_title}\n"
        header = f"pinned: true\nupdated: {today}" if pinned else f"updated: {today}"
        full_text = compose_note(header, body_clean, pinned=pinned, today=today)
        _atomic_write(path, full_text)
        _commit_if_repo(vault, path, f"note: create {note_path}")

        _h, meta, parsed_body = split_raw(full_text)
        redact = brain_module()["load_redactor"](vault)
        redacted_body, _ = redact(parsed_body)
        indexed_title = redact(brain_store.note_title(meta, redacted_body, path))[0]
        refs = re.findall(r"(?<!\w)(?:session|note|event):[A-Za-z0-9_.:%/@+-]+", redacted_body)
        external_id = f"path:{note_path}"
        brain_ref = f"note:{quote(note_path, safe='/')}"
        day = dt.date.fromisoformat(today)
        start_utc = dt.datetime.combine(day, dt.time(), dt.timezone.utc).isoformat()
        payload = {
            "brain_ref": brain_ref,
            "evidence_refs": refs,
            "date_basis": "updated",
            "note_path": note_path,
            "source_file": str(path.resolve()),
            **({"pinned": True} if pinned else {}),
        }
        with open(db_path.with_suffix(".lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with closing(brain_store.connect_live_rw(db_path)) as conn:
                conn.row_factory = sqlite3.Row
                src = conn.execute(
                    "SELECT id, kind, raw_path FROM source WHERE kind='brain-notes' ORDER BY id DESC LIMIT 1"
                ).fetchone()
                with conn:
                    if src is None:
                        now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
                        cur = conn.execute(
                            "INSERT INTO source (kind, raw_path, imported_at, importer) VALUES (?, ?, ?, ?)",
                            ("brain-notes", str(vault.resolve()), now_iso, "brain-notes@1"),
                        )
                        source_id, source_kind, raw_path = cur.lastrowid, "brain-notes", str(vault.resolve())
                    else:
                        source_id, source_kind, raw_path = src["id"], src["kind"], src["raw_path"]
                    cur = conn.execute(
                        "INSERT INTO event (source_id, external_id, kind, start_utc, tz_offset_min, local_date, "
                        "time_quality, title, body, payload) VALUES (?, ?, 'brain_note', ?, 0, ?, 'day', ?, ?, ?)",
                        (source_id, external_id, start_utc, day.isoformat(), indexed_title, redacted_body,
                         json.dumps(payload, ensure_ascii=False)),
                    )
                    event_id = cur.lastrowid
                    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='brain_reference'").fetchone():
                        conn.execute(
                            "INSERT OR REPLACE INTO brain_reference (ref, event_id) VALUES (?, ?)",
                            (brain_ref, event_id),
                        )
                key = record_search.identity_key(source_kind, raw_path, external_id)
                fresh = record_search.read(conn, event_id, key, "", 0, vault=vault)
                if fresh is None:
                    raise Refused("missing", "created note could not be read")
                fresh["sha256"] = _sha256(path)
                return fresh
