"""Permanent person IDs (`k<hex>`), kept outside cfv.sqlite (data/config/people.sqlite, next to decisions.sqlite).

cfv.sqlite is rebuilt from the raw files, so a `person.id` can name somebody else tomorrow. A link needs an ID that
does not move. Every alias (source_kind, alias) has a home ID here; a person is the group of aliases that matching
joined, and carries the oldest home ID in the group.

  merge   the younger IDs keep their aliases and point to the oldest one (`merged_into`), so old links still open
  split   an ID goes back to the group that holds the alias it was first given to; `merged_into` is cleared
  rename  an alias that moved (defter.life `alias_moved`) brings its ID along

IDs are random, not derived from a phone number or an address. `link_log` keeps every change.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import secrets
import sqlite3
import threading
from collections import defaultdict
from contextlib import closing
from pathlib import Path

Key = tuple[str, str]  # (source_kind, alias)

UID = re.compile(r"^k[0-9a-f]{12}$")
SCHEMA = """
CREATE TABLE IF NOT EXISTS persons (
    seq           INTEGER PRIMARY KEY,          -- age: the smallest one leads a merged person
    uid           TEXT NOT NULL UNIQUE,
    created_at    TEXT NOT NULL,
    founder_kind  TEXT NOT NULL,                -- the alias the ID was made for; after a split it stays there
    founder_alias TEXT NOT NULL,
    merged_into   TEXT
);
CREATE TABLE IF NOT EXISTS links (
    kind TEXT NOT NULL, alias TEXT NOT NULL,
    uid  TEXT NOT NULL REFERENCES persons(uid),
    PRIMARY KEY (kind, alias)
);
CREATE TABLE IF NOT EXISTS link_log (
    id INTEGER PRIMARY KEY, at TEXT NOT NULL,
    action TEXT NOT NULL,                       -- 'new' | 'link' | 'split' | 'merge' | 'unmerge'
    uid TEXT NOT NULL, other TEXT, kind TEXT, alias TEXT
);
"""
# The ID is made for the alias least likely to change: a phone number before an address, a card or a name.
_ANCHOR = {"phone": 1, "email": 2, "contacts": 4}


def _anchor(key: Key):
    kind, alias = key
    if kind == "whatsapp":
        rank = 3 if alias.endswith("@lid") else 6 if alias.startswith("export:") else 0
    else:
        rank = _ANCHOR.get(kind, 5)
    return rank, kind, alias


class Identity:
    """The registry. With no path, or one that cannot be written, IDs live only as long as this object."""

    def __init__(self, path: Path | None = None):
        self.path = path
        self._lock = threading.Lock()
        self._memory: sqlite3.Connection | None = None
        self.saved = path is not None

    def _open(self) -> sqlite3.Connection:
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                new = not self.path.exists()
                conn = sqlite3.connect(self.path, timeout=15.0, isolation_level=None)
                if new:
                    os.chmod(self.path, 0o600)
                conn.executescript(SCHEMA)
                self.saved = True
                return conn
            except (OSError, sqlite3.DatabaseError):
                self.saved = False
        if self._memory is None:
            self._memory = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
            self._memory.executescript(SCHEMA)
        return self._memory

    def homes(self) -> dict[Key, str]:
        """alias → home ID, including aliases that are no longer in the database."""
        if self.path is None or not self.path.exists():
            return {}
        try:
            with closing(sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=15.0)) as conn:
                return {(k, a): u for k, a, u in conn.execute("SELECT kind, alias, uid FROM links")}
        except sqlite3.DatabaseError:
            return {}

    def assign(self, groups: list[list[Key]], moved: dict[Key, Key] | None = None) -> tuple[list[str], dict[str, str]]:
        """IDs of the groups, in order, and {merged ID: the ID it points to}. Writes only what changed."""
        with self._lock:
            conn = self._open()
            try:
                conn.execute("BEGIN IMMEDIATE")  # the site and the automatch job must not both invent an ID
                out = self._assign(conn, groups, moved or {})
                conn.execute("COMMIT")
                return out
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                if conn is not self._memory:
                    conn.close()

    @staticmethod
    def _assign(conn, groups, moved):
        persons = {u: (seq, (fk, fa), into) for seq, u, fk, fa, into in
                   conn.execute("SELECT seq, uid, founder_kind, founder_alias, merged_into FROM persons")}
        links = {(k, a): u for k, a, u in conn.execute("SELECT kind, alias, uid FROM links")}
        old_names: dict[Key, list[Key]] = defaultdict(list)
        for old, new in moved.items():
            if old in links:
                old_names[new].append(old)
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        def log(action, uid, other=None, key=(None, None)):
            conn.execute("INSERT INTO link_log (at, action, uid, other, kind, alias) VALUES (?,?,?,?,?,?)",
                         (now, action, uid, other, *key))

        # which group each known ID belongs to: the one with its founding alias, else the one with most of its aliases
        members = [list(g) + [o for k in g for o in old_names.get(k, ())] for g in groups]
        claims: dict[str, dict[int, list[Key]]] = defaultdict(lambda: defaultdict(list))
        for i, keys in enumerate(members):
            for k in keys:
                if k in links:
                    claims[links[k]][i].append(k)
        owned: dict[int, list[str]] = defaultdict(list)
        owner: dict[str, int] = {}
        for uid, by_group in claims.items():
            founder = persons[uid][1]
            owner[uid] = min(by_group, key=lambda i: (founder not in by_group[i], -len(by_group[i]), min(by_group[i])))
            owned[owner[uid]].append(uid)

        # an alias that moved keeps the home of its old name; if it already had one, the old name's ID points there
        retired: dict[str, str] = {}
        for i, keys in enumerate(groups):
            for new in keys:
                for old in old_names.get(new, ()):
                    was, home = links[old], links.get(new)
                    if home is None:
                        if owner[was] == i:
                            links[new] = was
                            conn.execute("INSERT INTO links VALUES (?,?,?)", (*new, was))
                            log("link", was, key=new)
                    elif was != home and owner[was] == owner[home] == i:
                        links[old] = home
                        conn.execute("UPDATE links SET uid=? WHERE kind=? AND alias=?", (home, *old))
                        log("link", home, was, old)
                        if persons[was][1] == old:
                            retired[was] = home

        ids: list[str | None] = [None] * len(groups)
        order = sorted(range(len(groups)), key=lambda i: min(map(_anchor, members[i])))
        for i in order:
            if owned[i]:
                ids[i] = min(owned[i], key=lambda u: (u in retired, persons[u][0]))
                continue
            uid = "k" + secrets.token_hex(6)
            while uid in persons:
                uid = "k" + secrets.token_hex(6)
            founder = min(groups[i], key=_anchor)
            seq = conn.execute("INSERT INTO persons (uid, created_at, founder_kind, founder_alias) VALUES (?,?,?,?)",
                               (uid, now, *founder)).lastrowid
            persons[uid] = (seq, founder, None)
            log("new", uid, key=founder)
            ids[i] = uid
        for i, keys in enumerate(members):
            for k in keys:
                home = links.get(k)
                if home is None or owner[home] != i:
                    conn.execute("INSERT OR REPLACE INTO links VALUES (?,?,?)", (*k, ids[i]))
                    if home is not None or k != persons[ids[i]][1]:
                        log("split" if home else "link", ids[i], home, k)
            for uid in owned[i]:
                target = None if uid == ids[i] else retired.get(uid, ids[i])
                if persons[uid][2] != target:
                    conn.execute("UPDATE persons SET merged_into=? WHERE uid=?", (target, uid))
                    log("merge" if target else "unmerge", uid, target or persons[uid][2])
                    persons[uid] = (*persons[uid][:2], target)
        return ids, {u: into for u, (_, _, into) in persons.items() if into}


def follow(uid: str, merged: dict[str, str]) -> str:
    """The ID that `uid` stands for today."""
    seen = set()
    while uid in merged and uid not in seen:
        seen.add(uid)
        uid = merged[uid]
    return uid
