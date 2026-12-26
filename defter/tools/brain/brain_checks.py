"""Shared by `brain facts` and `brain decisions`: the ledger in the vault, commits that touch nothing else, records.

Each check keeps one JSON file in the vault's `checks/` folder, so what was changed, undone or corrected by the owner is
versioned with the notes and survives a rebuild of Defter's database. Only the machine that runs the checks writes it.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import brain_rollup  # noqa: E402

FOLDER = "checks"
FOLD = str.maketrans({"ç": "c", "ğ": "g", "ı": "i", "ö": "o", "ş": "s", "ü": "u", "İ": "i", "Ç": "c", "Ğ": "g",
                      "Ö": "o", "Ş": "s", "Ü": "u", "â": "a", "î": "i", "û": "u"})
STOP = set("""a an the of to in on at by for from with and or is are was were be been it its this that as not no his her
he she they their them i my you your we our has have had do does did will would can could should may might than then
so if but into over under after before since until about up out off all any each per via vs only also more most less
least very now still just even both same other new old current currently latest total approx around roughly when while
bir ve ile icin bu su o da de mi ne gibi daha en cok az var yok olan olarak sonra once kadar her ama veya ya ki
stated said says user note see details source evidence date""".split())
WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)?")


class Refused(Exception):
    """A change that must not be made now. `code` is what the site shows a message for."""

    def __init__(self, code: str, text: str = ""):
        super().__init__(text or code)
        self.code = code


def fold(text: str) -> str:
    return text.translate(FOLD).lower()


def stem(word: str) -> str:
    """Enough to make 'rules' meet 'rule' and a Turkish suffix after an apostrophe disappear."""
    word = re.split(r"['’]", word)[0]
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def today() -> str:
    return dt.date.today().isoformat()


def host() -> str:
    return re.sub(r"[^a-z0-9-]", "", socket.gethostname().split(".")[0].lower()) or "host"


def short_id(*parts: str) -> str:
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:10]


# ---------------------------------------------------------------- ledger

def ledger_path(root: Path, name: str) -> Path:
    return root / FOLDER / f"{name}.json"


def load(root: Path, name: str) -> dict:
    """An absent ledger is empty. A damaged one stops the run: starting over would forget every undo."""
    path = ledger_path(root, name)
    if not path.is_file():
        return {"entries": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise ValueError(f"{path} is not a ledger")
    return data


def save(root: Path, name: str, data: dict) -> str:
    path = ledger_path(root, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({**data, "host": host()}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path.relative_to(root).as_posix()


def editable(data: dict) -> bool:
    """False on a mirror of the vault, where the next sync would throw a change away."""
    return data.get("host", host()) == host()


# ---------------------------------------------------------------- git

def git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=120)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {args[0]}: {(r.stderr or r.stdout).strip()[:300]}")
    return r


def is_repo(root: Path) -> bool:
    top = git(root, "rev-parse", "--show-toplevel", check=False).stdout.strip()
    return bool(top) and Path(top).resolve() == root.resolve()


@contextmanager
def vault_lock(wait: float = 20):
    """The lock brain-sync.sh holds: its rebase must never meet a half-made change, nor the other way round."""
    path = Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp") / "brain-sync.lock"
    with path.open("w") as f:
        end = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= end:
                    raise Refused("busy", "the vault is syncing") from None
                time.sleep(0.2)
        yield


def dirty(root: Path, rel: str) -> bool:
    """Somebody's uncommitted work is in this file; a commit of ours would carry it along."""
    return bool(git(root, "status", "--porcelain", "--", rel).stdout.strip())


def commit(root: Path, paths: list[str], message: str) -> None:
    """Commit exactly these files; whatever else is staged or changed stays as it is."""
    git(root, "add", "--", *paths)
    if git(root, "diff", "--cached", "--quiet", "--", *paths, check=False).returncode == 0:
        return
    who = [] if git(root, "config", "user.name", check=False).stdout.strip() else [
        "-c", "user.name=brain-checks", "-c", f"user.email=brain-checks@{host()}"]
    git(root, *who, "commit", "-q", "-m", message, "--", *paths)


def line_day(root: Path, rel: str, line: int) -> str:
    """The day a line was last written, '' if git does not know."""
    r = git(root, "blame", "--porcelain", "-L", f"{line},{line}", "--", rel, check=False)
    m = re.search(r"^committer-time (\d+)$", r.stdout, re.M)
    return dt.date.fromtimestamp(int(m[1])).isoformat() if m else ""


# ---------------------------------------------------------------- filed records and AI

def filed(root: Path) -> list[dict]:
    """Every filed record, oldest first, with its path inside the vault."""
    out = []
    for base in brain_rollup.distillation_dirs(root):
        for p in base.rglob("*.md"):
            item = brain_rollup.parse_distillation(p)
            if item:
                out.append({**item, "path": p.relative_to(root).as_posix()})
    return sorted(out, key=lambda e: (e["date"], e["id"]))


def record_text(e: dict, size: int = 450) -> str:
    text = f"{e['title']} | {e['result'][:size]}"
    if e["context"]:
        text += f" | Context: {e['context'][:size // 2]}"
    if e.get("evidence") and e["evidence"].lower() != "none":
        text += f" | Evidence: {e['evidence'][:size // 2]}"
    return text


class Asker:
    """At most `calls` AI calls in one run. A failed call is reported and its share waits for the next run."""

    def __init__(self, ai_fn, model: str, calls: int):
        self.ai_fn, self.model, self.left, self.failed = ai_fn, model, calls, 0

    def ask(self, prompt: str) -> dict | None:
        if self.left <= 0:
            return None
        self.left -= 1
        try:
            reply = self.ai_fn(prompt, self.model)
        except Exception as ex:  # noqa: BLE001 - agy fails in many ways, and none may lose the run's other work
            print(f"  AI call failed: {ex}", file=sys.stderr)
            self.failed += 1
            return None
        return reply if isinstance(reply, dict) else None
