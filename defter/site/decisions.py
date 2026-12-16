"""Tuna'nın eşleşme kararları — cfv.sqlite'tan AYRI dosya (data/config/decisions.sqlite).

cfv.sqlite her ingest'te baştan üretilir; kararlar orada tutulursa kaybolur. Bu yüzden kararlar
person.id'ye değil kararlı anahtara, (source_kind, alias) çiftine bağlanır.
Satır hiç silinmez: geri alma `undone_at` doldurur. Geçerli karar = çiftin geri alınmamış son satırı.

`actor` boşsa kararı sahibi elle verdi; 'auto' ise `automatch` yazdı (yöntem, güven ve `batch` ile).
Otomatik kararlar tek tek ya da toplu (`undo_batch`) geri alınır; elle verilmiş kararlara dokunmaz.
"""

from __future__ import annotations

import datetime as dt
import os
import sqlite3
import threading
from contextlib import closing
from pathlib import Path

from defter.timeline import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS decision (
    id        INTEGER PRIMARY KEY,
    at        TEXT NOT NULL,
    a_kind    TEXT NOT NULL, a_alias TEXT NOT NULL,
    b_kind    TEXT NOT NULL, b_alias TEXT NOT NULL,
    verdict   TEXT NOT NULL CHECK (verdict IN ('same', 'different')),
    undone_at TEXT,
    note      TEXT
);
CREATE INDEX IF NOT EXISTS decision_pair ON decision (a_kind, a_alias, b_kind, b_alias);
"""
# Eski dosyalara yerinde eklenen sütunlar (mevcut satırlar: actor NULL = elle).
COLUMNS = (("actor", "TEXT"), ("method", "TEXT"), ("confidence", "REAL"), ("batch", "TEXT"))

Key = tuple[str, str]  # (source_kind, alias)


def default_path() -> Path:
    return db.data_dir() / "config" / "decisions.sqlite"


def ordered(a: Key, b: Key) -> tuple[Key, Key]:
    return (a, b) if a <= b else (b, a)


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Decisions:
    def __init__(self, path: Path | None = None):
        self.path = path or default_path()
        self._lock = threading.Lock()
        self.version = 0  # her yazmada artar → model önbelleği yenilenir

    def _conn(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        new = not self.path.exists()
        conn = sqlite3.connect(self.path)
        if new:
            os.chmod(self.path, 0o600)
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        have = {r[1] for r in conn.execute("PRAGMA table_info(decision)")}
        for name, kind in COLUMNS:
            if name not in have:
                conn.execute(f"ALTER TABLE decision ADD COLUMN {name} {kind}")
        conn.commit()
        return conn

    def signature(self) -> tuple:
        """Önbellek anahtarı: bu süreçteki yazmalar + başka süreçlerin (automatch CLI) yazmaları."""
        try:
            st = self.path.stat()
            return self.version, st.st_mtime_ns, st.st_size
        except FileNotFoundError:
            return self.version, None, None

    def all(self) -> list[dict]:
        """Salt okunur: okumak dosyayı değiştirmez (sütun göçü yalnız yazmada)."""
        if not self.path.exists():
            return []
        conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        with closing(conn):
            try:
                rows = [dict(r) for r in conn.execute("SELECT * FROM decision ORDER BY id")]
            except sqlite3.OperationalError:  # tablo henüz yok
                return []
        for r in rows:
            for name, _ in COLUMNS:
                r.setdefault(name, None)
        return rows

    def effective(self) -> dict[tuple[Key, Key], dict]:
        """Çift → geçerli (geri alınmamış en son) karar."""
        out: dict[tuple[Key, Key], dict] = {}
        for r in self.all():
            if r["undone_at"]:
                continue
            out[((r["a_kind"], r["a_alias"]), (r["b_kind"], r["b_alias"]))] = r
        return out

    def touched(self) -> set[tuple[Key, Key]]:
        """Herhangi bir karar satırı olan çiftler (geri alınmış olanlar dahil): automatch bunlara dokunmaz."""
        return {((r["a_kind"], r["a_alias"]), (r["b_kind"], r["b_alias"])) for r in self.all()}

    def add(self, a: Key, b: Key, verdict: str, note: str | None = None, *, actor: str | None = None,
            method: str | None = None, confidence: float | None = None, batch: str | None = None) -> int:
        if verdict not in ("same", "different"):
            raise ValueError("verdict")
        if a == b:
            raise ValueError("aynı takma ad")
        a, b = ordered(a, b)
        with self._lock, closing(self._conn()) as conn, conn:
            # aynı çiftin önceki geçerli kararı geri alınmış sayılır (tek geçerli karar kalsın)
            now = _now()
            conn.execute(
                "UPDATE decision SET undone_at=? WHERE undone_at IS NULL AND a_kind=? AND a_alias=? "
                "AND b_kind=? AND b_alias=?", (now, *a, *b))
            rid = conn.execute(
                "INSERT INTO decision (at, a_kind, a_alias, b_kind, b_alias, verdict, note, actor, method, "
                "confidence, batch) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (now, *a, *b, verdict, note, actor, method, confidence, batch)).lastrowid
            self.version += 1
            return rid

    def undo(self, decision_id: int) -> bool:
        with self._lock, closing(self._conn()) as conn, conn:
            n = conn.execute("UPDATE decision SET undone_at=? WHERE id=? AND undone_at IS NULL",
                             (_now(), decision_id)).rowcount
            self.version += 1
            return n == 1

    def undo_batch(self, batch: str) -> int:
        """Bir automatch çalışmasının hâlâ geçerli kararlarını geri alır; elle kararlara dokunmaz."""
        with self._lock, closing(self._conn()) as conn, conn:
            n = conn.execute("UPDATE decision SET undone_at=? WHERE batch=? AND actor='auto' AND undone_at IS NULL",
                             (_now(), batch)).rowcount
            self.version += 1
            return n
