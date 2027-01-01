"""Dated todos from new entries go onto the owner's list (notes/personal/lists/todo.md) when the inbox is filed.

An entry names its day in `due` ("YYYY-MM-DD" or "YYYY-MM-DD HH:MM") and its line in `task`. The line is added under
`## Dated` of the list named after the entry's topic, else of `# Personal`, else of the first list, in date order. Lines are only ever added:
nothing is edited, ticked or removed. An item is offered once, so one the owner deleted does not come back when another
conversation mentions it. Python 3.8+, standard library only.
"""
import datetime as dt
import json
import os
import re
from pathlib import Path

TODO = Path("notes") / "personal" / "lists" / "todo.md"
FALLBACK_LIST = "personal"
TRIES = 5
DUE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:[ T]([01]\d|2[0-3]):([0-5]\d))?$")
ITEM_RE = re.compile(r"^\s*[-*] \[[ xX]\] `?(\d{4}-\d{2}-\d{2})`?(?:\s+(\d{1,2}:\d{2})(?:\s*[–-]\s*\d{1,2}:\d{2})?)?(.*)$")
WORD_RE = re.compile(r"[^\W_]+")


def parse_due(raw):
    """(day, time) with time '' when none is given; ValueError if it is not a calendar day."""
    m = DUE_RE.match(str(raw or "").strip())
    if not m:
        raise ValueError("due must be YYYY-MM-DD or 'YYYY-MM-DD HH:MM'")
    dt.date.fromisoformat(m.group(1))
    return m.group(1), f"{m.group(2)}:{m.group(3)}" if m.group(2) else ""


def words(text):
    fold = text.replace("İ", "i").replace("I", "ı").lower().replace("ı", "i")
    return {w for w in WORD_RE.findall(fold) if len(w) > 2 or w.isdigit()}


def same(a, b):
    """Whether two (day, time, text) name one thing. When unsure they are two: a double line is easier to spot than a
    missing one. Two exams on one day differ by time, or by their course number."""
    if a[0] != b[0] or (a[1] and b[1] and a[1] != b[1]):
        return False
    x, y = words(a[2]), words(b[2])
    nx, ny = ({w for w in side if w.isdigit() and len(w) > 2} for side in (x, y))
    if not x or not y or (nx and ny and not nx & ny):
        return False
    return bool(x & y) if a[1] and b[1] else len(x & y) >= 0.6 * min(len(x), len(y))


def listed(text):
    """Every dated item on the list, ticked or not, as (day, time, text)."""
    found = (ITEM_RE.match(line) for line in text.splitlines())
    return [(m.group(1), (m.group(2) or "").zfill(5) if m.group(2) else "", m.group(3)) for m in found if m]


def offered(root, skip=(), folder="distillations"):
    """Dated items of entries filed before (or in another folder of entries), except the entries in `skip`."""
    out = []
    for p in (Path(root) / folder).rglob("*.md"):
        try:
            head = p.read_text(encoding="utf-8")[:1500]
        except OSError:
            continue
        get = lambda k: re.search(rf"^{k}: (.+)$", head, re.M)
        due, task, eid = get("due"), get("task"), get("id")
        if not due or (eid and eid.group(1).strip() in skip):
            continue
        try:
            out.append((*parse_due(json.loads(due.group(1))), json.loads(task.group(1)) if task else ""))
        except ValueError:
            continue
    return out


def _section(lines, topic):
    """(start, end) of the lines under `## Dated` of the right list; the heading is added if the list has none."""
    heads = [i for i, line in enumerate(lines) if line.startswith("# ")]
    names = [lines[i][2:].strip().casefold() for i in heads]
    pick = next((names.index(n) for n in (topic.casefold(), FALLBACK_LIST) if n in names), 0 if heads else None)
    if pick is None:
        lines += ["", f"# {FALLBACK_LIST.capitalize()}"]
        heads, pick = heads + [len(lines) - 1], len(heads)
    top = heads[pick]
    stop = heads[pick + 1] if pick + 1 < len(heads) else len(lines)
    at = next((i for i in range(top + 1, stop) if lines[i].strip().casefold() == "## dated"), None)
    if at is None:
        cut = next((i for i in range(top + 1, stop) if lines[i].startswith("## ")), stop)
        while not lines[cut - 1].strip():
            cut -= 1
        lines[cut:cut] = ["", "## Dated"]
        at, stop = cut + 1, stop + 2
    end = next((i for i in range(at + 1, stop) if lines[i].startswith("## ")), stop)
    return at + 1, end


def add(text, items, today, before=()):
    """(new text, added lines). `items`: dicts with due, task, topic. Past, listed and earlier offered ones are left out."""
    lines, added = text.rstrip("\n").split("\n"), []
    for it in items:
        day, time = parse_due(it["due"])
        new = (day, time, it["task"])
        if day < today or any(same(new, old) for old in [*listed("\n".join(lines)), *before]):
            continue
        start, end = _section(lines, it.get("topic") or "")
        at = None
        for i in range(start, end):
            old = listed(lines[i])
            if old and old[0][:2] > (day, time):
                at = i
                break
        if at is None:
            at = end
            while at > start and not lines[at - 1].strip():
                at -= 1
        line = f"- [ ] `{day}`{' ' + time if time else ''}: {it['task']}"
        lines.insert(at, line)
        added.append(line)
    return "\n".join(lines) + "\n", added


def write(root, items, today=None):
    """Add the items to the list on disk; the added lines. A vault without a todo list is left alone."""
    path = Path(root) / TODO
    if not items or not path.is_file():
        return []
    text = path.read_text(encoding="utf-8")
    new, added = add(text, items, today or dt.date.today().isoformat(), offered(root, {it["id"] for it in items}))
    if added:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(new, encoding="utf-8")
        os.replace(tmp, path)
    return added


def ship(root, items, git, ident=(), push=False, remote="origin", branch="main"):
    """Write, commit and push the items; (done, added lines). If the remote moved meanwhile, the commit is taken back and
    made again on the newest list, so an edit made elsewhere at the same moment is never overwritten or in conflict."""
    rel = str(TODO)
    for _ in range(TRIES):
        if git(root, "status", "--porcelain", "--", rel).stdout.strip():
            return False, []  # somebody's unfinished edit; the items wait for the next run
        added = write(root, items)
        if not added:
            return True, []
        git(root, *ident, "commit", "-q", "-m", f"todo: {len(added)} dated from conversations", "--", rel)
        if not push or git(root, "push", "-q", remote, f"HEAD:{branch}", check=False, timeout=180).returncode == 0:
            return True, added
        git(root, "reset", "-q", "--keep", "HEAD~1")
        if git(root, "pull", "-q", "--ff-only", remote, branch, check=False, timeout=180).returncode != 0:
            break
    return False, []


def load_waiting(path):
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
        return [it for it in got if isinstance(it, dict) and {"id", "due", "task"} <= set(it)]
    except (OSError, ValueError, TypeError):
        return []


def save_waiting(path, items):
    if items:
        path.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    else:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
