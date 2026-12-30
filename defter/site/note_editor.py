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
import time
from contextlib import closing, contextmanager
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
CREATE_WAIT = 10  # seconds a new note waits for the index before the site says it is busy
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


def _indexed_fields(vault: Path, path: Path, meta: dict[str, str], body: str, old_payload: dict,
                    changed: dt.datetime) -> dict:
    """The index columns for a note's current text. `changed` dates a note whose frontmatter has no date."""
    redact = brain_module()["load_redactor"](vault)
    redacted_body, _ = redact(body)
    day, basis = brain_store.note_day(meta, path, changed)
    payload = {
        **{name: value for name, value in old_payload.items() if name != "pinned"},
        "evidence_refs": re.findall(r"(?<!\w)(?:session|note|event):[A-Za-z0-9_.:%/@+-]+", redacted_body),
        "date_basis": basis,
        "source_file": str(path.resolve()),
        **({"pinned": True} if is_pinned(meta) else {}),
    }
    return {
        "title": redact(brain_store.note_title(meta, redacted_body, path))[0],
        "body": redacted_body,
        "local_date": day.isoformat(),
        "start_utc": dt.datetime.combine(day, dt.time(), dt.timezone.utc).isoformat(),
        "payload": json.dumps(payload, ensure_ascii=False),
    }


@contextmanager
def _index_lock(db_path: Path, wait: float):
    """The lock every writer of the index takes. The hourly refresh holds it for minutes, so give up after `wait` s."""
    with open(db_path.with_suffix(".lock"), "a") as lock:
        end = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise Refused("busy", "the index is being rebuilt") from None
                time.sleep(0.1)
        yield


def _write_fields(conn: sqlite3.Connection, row_id: int, fields: dict) -> None:
    with conn:
        conn.execute("UPDATE event SET title=:title, body=:body, local_date=:local_date, start_utc=:start_utc, "
                     "payload=:payload WHERE id=:id", {**fields, "id": row_id})


def _index_edit(db_path: Path, event_id: int, key: str, fields: dict, wait: float) -> None:
    """Bring the indexed copy up to date unless it is being rebuilt. The file is what counts, so skipping it loses
    nothing: a note is always shown from its file, and the next opening or refresh updates the copy."""
    try:
        with _index_lock(db_path, wait), closing(brain_store.connect_live_rw(db_path, timeout=1)) as conn:
            conn.row_factory = sqlite3.Row
            row = record_search.find_row(conn, event_id, key, ("brain_note",))
            if row is not None:
                _write_fields(conn, row["id"], fields)
    except (Refused, OSError, sqlite3.OperationalError):
        pass


def _disk_fields(row: sqlite3.Row, vault: Path) -> dict | None:
    """The index columns for a curated note edited outside the site, or None while its indexed copy is current."""
    payload = json.loads(row["payload"] or "{}")
    path = editable_path(vault, payload.get("note_path")) if row["kind"] == "brain_note" else None
    if path is None:
        return None
    try:
        _header, meta, body = split_raw(path.read_text(encoding="utf-8"))
        if not body.strip():
            return None  # a refresh does not index an empty note either
        edited = dt.datetime.fromtimestamp(path.stat().st_mtime, TZ)
        fields = _indexed_fields(vault, path, meta, body, payload, edited)
    except (OSError, ValueError):
        return None  # removed or half-written just now; the indexed copy is still readable
    same = (fields["title"], fields["body"], is_pinned(meta)) == (row["title"], row["body"], bool(payload.get("pinned")))
    return None if same else fields


def read_current(db_path: Path, conn: sqlite3.Connection, vault: Path | None, event_id: int, key: str,
                 query: str, offset: int | None) -> dict | None:
    """Read a record. A curated note always comes from its file, and a copy that fell behind it is brought up to date."""
    row = record_search.find_row(conn, event_id, key, record_search.KINDS) if vault else None
    newer = _disk_fields(row, vault) if row is not None else None
    item = record_search.read(conn, event_id, key, query, offset, vault=vault, newer=newer)
    if newer:
        _index_edit(db_path, event_id, key, newer, wait=0)
    return item


def index_file(db_path: Path, vault: Path, note_path: str) -> None:
    """Bring the indexed copy of the note at a vault path up to date with its file."""
    with closing(timeline_db.open_ro(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(record_search.SELECT + " WHERE e.kind='brain_note'"
                           " AND json_extract(e.payload, '$.note_path') = ?", (note_path,)).fetchone()
        newer = _disk_fields(row, vault) if row is not None else None
    if newer:
        _index_edit(db_path, row["id"], record_search.source_key(row), newer, wait=2)


def _update_db_row(db_path: Path, vault: Path, event_id: int, key: str, path: Path,
                   meta: dict[str, str], body: str) -> dict:
    """Index a note the site just wrote, and return it as the page shows it."""
    with closing(timeline_db.open_ro(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        row = record_search.find_row(conn, event_id, key, ("brain_note",))
        if row is None:
            raise Refused("missing", "note no longer in index")
        fields = _indexed_fields(vault, path, meta, body, json.loads(row["payload"] or "{}"),
                                 dt.datetime.now(dt.timezone.utc))
        fresh = record_search.read(conn, event_id, key, "", 0, vault=vault, newer=fields)
        if fresh is None:
            raise Refused("missing", "note could not be re-read")
    _index_edit(db_path, event_id, key, fields, wait=2)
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
        fresh = _update_db_row(db_path, vault, event_id, key, path, new_meta, new_body)
        fresh["sha256"] = _sha256(path)
        return fresh


def toggle_task(db_path: Path, vault: Path, event_id: int, key: str,
                task_index: int, task_key: str, checked: bool) -> dict:
    """Toggle the Markdown `- [ ]` / `- [x]` checkbox whose text the reader saw, wherever it is in the file now.

    `task_key` names that text. The file may have changed since the page was drawn, so the position only decides
    between items with the same text; if the text is gone or its position is unclear, nothing is written.
    """
    if not isinstance(task_index, int) or isinstance(task_index, bool) or task_index < 0:
        raise ValueError("task_index")
    if not isinstance(task_key, str) or not task_key:
        raise ValueError("task_key")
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
        # The page showed the redacted text, so its keys come from there; the line to change comes from the file.
        shown = record_search.task_tokens(brain_module()["load_redactor"](vault)(body_clean)[0])
        keys = record_search.task_keys(*shown)
        matches = [i for i, found in enumerate(keys) if found == task_key]
        if task_index not in matches and len(matches) == 1:
            task_index = matches[0]
        if task_index not in matches or len(keys) != len(tasks):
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
        fresh = _update_db_row(db_path, vault, event_id, key, path, new_meta, new_body)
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

    # Unlike an edit, a new note cannot be shown without an index row, so do not write it before that is possible.
    with vault_checks.vault_lock(), _index_lock(db_path, CREATE_WAIT):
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
