"""brain decisions: pick the few big decisions and check later whether they held.

Once a month is over, AI picks about five of its decisions: hard to undo, costly, or a change of direction. Each gets a
check date and a line on what would show that it worked. From then on plain code looks for later records, commits and
mail about the same subject, and AI reads those few: on the check date it may say "held", and at any time a later
decision may close an earlier one as "reversed". "No evidence yet" is the default, and Python drops every verdict that
does not name a later source. A verdict the owner corrected is never touched again.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import brain_checks as checks  # noqa: E402
import brain_facts  # noqa: E402
import brain_rollup  # noqa: E402
from brain_checks import WORD, Refused  # noqa: E402

LEDGER = "decisions"
CALLS = 6
A_MONTH = 5           # at most this many decisions from one month
SHORTLIST = 45        # how many of a month's decisions the AI sees
PACK = 100            # decisions in one picking call; small months share one
PER_CALL = 9          # decisions in one checking call
SOURCES = 8           # later sources shown per decision
NEAR, CLOSE = 0.1, 0.18   # from here a source is about the same subject; from here it can replace the decision
AGAIN = 28            # days until a due decision without evidence is asked about again
SETTLED = 14          # the earliest check, in days after the decision
VERDICTS = ("none", "held", "reversed")

BIG = re.compile(r"\b(drop\w*|retire\w*|pivot\w*|stop\w*|quit\w*|clos(?:e|es|ed|ing) down|direction|position\w*|priorit\w+|"
                 r"focus|strateg\w+|market|customer|buyer|icp|segment|pric\w+|invest\w*|fund\w*|grant|equity|founder|"
                 r"compan\w+|contract|lease|rent|hire\w*|salar\w+|job|career|school|degree|graduat\w+|universit\w+|move to|"
                 r"moving|relocat\w+|marri\w+|break ?up|surgery|treatment|medication|cycle|never|permanent\w*|launch\w*|"
                 r"public\w*|rename\w*|brand|name[ds]?|product|pilot|partner\w*|instead of|replac\w+|full-time|"
                 r"yatırım\w*|şirket\w*|müşteri\w*|fiyat\w*|sözleşme\w*|kira\w*|okul\w*|taşın\w*|bırak\w*|vazgeç\w*)\b", re.I)
SMALL = re.compile(r"(\b(PRs?|merge\w*|branch\w*|commit\w*|CI|tests?|pytest|deploy\w*|parquet|scripts?|repo|tab|button|css|"
                   r"endpoint|cache\w*|module|config\w*|column|field|migrat\w+|hook|cli|flag|path|file|folder|json|yaml|"
                   r"csv|sql|api|refactor\w*|lint\w*|worktree|prompt|layout|label|badge|modal|icon|wording|slide|regex)\b|"
                   r"#\d+|\b[0-9a-f]{7,40}\b|\w\.(?:py|js|md|ts|sh)\b)", re.I)
MONEY = re.compile(r"[$€₺]\s?\d|\d\s?(?:TL|USD|EUR|[KkM] ?TL)\b")

PICK = """You keep a short list of one person's big decisions. Below are the decisions filed in some months.
From each month pick the ones that matter most: hard to undo, costly in time or money, or a change of direction in work,
school, health, home or relationships. Leave out everyday, technical and wording choices, and anything reversible in an
hour. Fewer is better than filler: a month may give none. When several entries are about the same decision, pick the
one that states it best. Do not pick what is already on the list.

For each pick give, in English and in Turkish (_tr):
- title: the decision in at most 12 words
- reason: why it was made then, in one sentence, only from the entry
- sign: one line on what would show later that it worked
- check: the day to look again (YYYY-MM-DD), when that could fairly be seen: weeks for a trial, months for a direction

Return ONLY JSON: {"picks": [{"id": "D12", "title": "", "title_tr": "", "reason": "", "reason_tr": "", "sign": "",
"sign_tr": "", "check": "2026-01-31"}]}
"""

CHECK = """You check whether one person's earlier decisions held. Under each decision are later sources (E1, E2, ...).

Give one verdict per decision:
- "none": no evidence yet. The default, and right whenever the sources are only about the same subject, repeat or plan
  the decision, or leave doubt.
- "reversed": a later source shows that the person decided something else instead, gave it up, or did the opposite. Name
  that source in replaced_by. A detail that was refined is not a reversal.
- "held": only for a decision marked DUE. A source from the day given there or later shows that it is still followed or
  that it worked.

"evidence" lists the sources that show it; without one the verdict is "none". why: one short sentence saying what the
source shows, in English, and in Turkish as why_tr.

Return ONLY JSON: {"checks": [{"id": 1, "verdict": "none"}, {"id": 2, "verdict": "reversed", "evidence": ["E3"],
"replaced_by": "E3", "why": "", "why_tr": ""}]}
"""


def day_after(day: str, days: int) -> str:
    return (dt.date.fromisoformat(day) + dt.timedelta(days=days)).isoformat()


def halfway(entry: dict) -> str:
    """From here on a source can show that a decision held. One from its first weeks only shows that it was made."""
    made, check = dt.date.fromisoformat(entry["date"]), dt.date.fromisoformat(entry["check"])
    return (made + (check - made) / 2).isoformat()


def words(text: str) -> set[str]:
    return {w for w in brain_facts.subject(WORD.findall(text)) if w}


def weighed(title: str, text: str) -> dict[str, float]:
    """The words of a text; the ones in its title say more about the subject."""
    return {**dict.fromkeys(words(text), 1.0), **dict.fromkeys(words(title), 2.0)}


# ---------------------------------------------------------------- picking

def weight(e: dict) -> float:
    """How likely an entry is a big decision, from its words alone."""
    text = f"{e['title']} {e['result'][:300]}"
    big, small = len({m.lower() for m in BIG.findall(text)}), len(SMALL.findall(text))
    return (min(big, 4) + (1 if MONEY.search(text) else 0) + (1.5 if BIG.search(e["title"]) else 0)
            - 0.8 * min(small, 5) - (1 if SMALL.search(e["title"]) else 0))


def share(n: int) -> int:
    """About five from a full month, fewer from one with only a handful of decisions."""
    return min(A_MONTH, math.ceil(n / 5))


def open_months(records: list[dict], data: dict) -> dict[str, list[dict]]:
    """Months that are over and were not picked from yet, with their likeliest decisions."""
    this_month, taken = checks.today()[:7], {e["record"] for e in data["entries"]}
    months: dict[str, list[dict]] = {}
    for e in records:
        if e["kind"] == "decision" and e["date"][:7] < this_month and e["date"][:7] not in data.get("months", {}):
            months.setdefault(e["date"][:7], []).append(e)
    return {m: sorted((e for e in found if e["path"] not in taken), key=lambda e: (-weight(e), e["date"]))[:SHORTLIST]
            for m, found in sorted(months.items())}


def packs(months: dict[str, list[dict]]) -> list[dict[str, list[dict]]]:
    out: list[dict[str, list[dict]]] = []
    for month, found in months.items():
        if out and sum(map(len, out[-1].values())) + len(found) <= PACK:
            out[-1][month] = found
        else:
            out.append({month: found})
    return out


def pick(pack: dict[str, list[dict]], sizes: dict[str, int], data: dict, asker, redact) -> list[dict] | None:
    parts = [PICK, "Already on the list:", *([f"- {e['date']} {e['title']}" for e in data["entries"]] or ["- nothing"])]
    known: dict[str, dict] = {}
    for month, found in pack.items():
        parts.append(f"\n## {month}: pick at most {share(sizes[month])}")
        for e in sorted(found, key=lambda e: e["date"]):
            known[f"D{len(known) + 1}"] = e
            parts.append(f"D{len(known)} {e['date']} [{e['topic']}] {e['title']} | {e['result'][:220]} | "
                         f"Context: {e['context'][:160]}")
    reply = asker.ask("\n".join(parts) + "\n")
    if reply is None or not isinstance(reply.get("picks"), list):
        return None
    out, left = [], {m: share(sizes[m]) for m in pack}
    for p in reply["picks"]:
        e = known.pop(str(p.get("id")), None) if isinstance(p, dict) else None
        if e is None or left[e["date"][:7]] <= 0:
            continue
        left[e["date"][:7]] -= 1

        def said(name, other=""):
            return redact(re.sub(r"\s+", " ", str(p.get(name) or other)).strip())[0][:300]

        item = {"id": checks.short_id(e["path"]), "record": e["path"], "date": e["date"], "topic": e["topic"]}
        for name, other in (("title", e["title"]), ("reason", e["context"]), ("sign", "")):
            item[name] = said(name, other)
            item[f"{name}_tr"] = said(f"{name}_tr", item[name])
        out.append({**item, "check": check_day(e["date"], str(p.get("check"))), "verdict": "none"})
    return out


def check_day(made: str, wanted: str) -> str:
    """The AI's date, kept between two weeks and a year after the decision."""
    try:
        dt.date.fromisoformat(wanted)
    except ValueError:
        return day_after(made, 90)
    return min(max(wanted, day_after(made, SETTLED)), day_after(made, 365))


# ---------------------------------------------------------------- later sources

def default_db() -> Path:
    return Path(os.environ.get("CFV_DB") or Path(__file__).resolve().parents[3] / "data/private/processed/cfv.sqlite")


def commits_and_mail(db: Path | None, since: str) -> list[dict]:
    """Commits and mail from Defter's database, read-only. Without a database only filed records count."""
    if not db or not db.is_file():
        return []
    out = []
    # Not mode=ro: after a restart in the middle of a write, only a connection that may write can undo that write.
    with closing(sqlite3.connect(f"{db.resolve().as_uri()}?mode=rw", uri=True, timeout=30.0)) as conn:
        conn.execute("PRAGMA query_only = ON")
        for kind, ref, day, title, body, payload in conn.execute(
                "SELECT kind, external_id, local_date, title, substr(body, 1, 400), payload FROM event "
                "WHERE kind IN ('commit', 'email') AND local_date > ?", (since,)):
            item = {"type": "mail" if kind == "email" else kind, "ref": ref, "day": day, "title": (title or "")[:200]}
            if kind == "commit":
                extra = json.loads(payload or "{}")
                item.update(ref=extra.get("sha") or ref, repo=extra.get("repo") or "")
            opening = re.sub(r"\s+", " ", body or "")
            out.append({**item, "text": f"{title or ''} {opening}"[:400]})
    return out


def sources(records: list[dict], db: Path | None, since: str) -> list[dict]:
    out = [{"type": "record", "ref": e["path"], "day": e["date"], "title": e["title"], "kind": e["kind"],
            "text": f"{e['title']} | {e['result']}"} for e in records
           if e["date"] > since and not brain_rollup.MEAL_NOISE_RE.search(e["title"])]
    out += commits_and_mail(db, since)
    for s in out:
        s["words"] = weighed(s["title"], s["text"][:700])
    return out


class Finder:
    """Later sources about the same subject: how much two texts share, with rare words counting more (cosine of tf-idf)."""

    def __init__(self, found: list[dict]):
        self.found, seen = found, {}
        for s in found:
            for w in s["words"]:
                seen[w] = seen.get(w, 0) + 1
        self.rare = {w: math.log(len(found) / n) for w, n in seen.items()}
        for s in found:
            s["size"] = self.size(s["words"])

    def size(self, weighted: dict[str, float]) -> float:
        return math.sqrt(sum((n * self.rare.get(w, 0)) ** 2 for w, n in weighted.items())) or 1

    def later(self, entry: dict, title: str, text: str) -> list[dict]:
        mine = weighed(title, text)
        size, out = self.size(mine), []
        for s in self.found:
            shared = mine.keys() & s["words"].keys()
            if s["day"] <= entry["date"] or s["ref"] == entry["record"] or len(shared) < 2:
                continue
            near = sum(mine[w] * s["words"][w] * self.rare[w] ** 2 for w in shared) / (size * s["size"])
            changes = s["type"] == "record" and (s["kind"] in ("decision", "preference")
                                                 or bool(brain_facts.FLAG.search(s["text"])))
            out.append({**s, "near": near, "changes": changes and near >= CLOSE})
        return sorted(out, key=lambda s: (-s["near"] - (0.03 if s["changes"] else 0), s["ref"]))


def shown(later: list[dict], big: set[str] = frozenset()) -> list[dict]:
    """The closest sources, with room for commits and mail, oldest first. `big` holds later decisions on the list about
    the same topic: a change of direction often shares hardly a word with the direction it replaces."""
    records = [s for s in later if s["type"] == "record" and s["near"] >= NEAR][:SOURCES - 4]
    records += [{**s, "changes": True} for s in later if s["ref"] in big and s not in records][:2]
    others = [s for s in later if s["type"] != "record" and s["near"] >= CLOSE][:2]
    return sorted(records + others, key=lambda s: s["day"])


# ---------------------------------------------------------------- checking

def waiting(entry: dict, found: list[dict]) -> tuple[bool, bool]:
    """(ask now, is it due). Due means the check date has come; a possible reversal is asked about at once."""
    if entry.get("owner") or entry.get("removed") or entry["verdict"] == "reversed":
        return False, False
    now, asked = checks.today(), entry.get("asked", "")
    due = entry["verdict"] == "none" and entry["check"] <= now
    due_now = due and (asked < entry["check"] or day_after(asked, AGAIN) <= now)
    news = any(s["changes"] and s["ref"] not in entry.get("seen", []) for s in found)
    return due_now or news, due


def check(batch: list[dict], asker, redact) -> dict[str, dict] | None:
    """Ask about some decisions. Returns what changes for each decision that got an answer."""
    parts = [CHECK, f"Today is {checks.today()}."]
    for i, job in enumerate(batch, 1):
        e = job["entry"]
        due = f"; held needs a source from {halfway(e)} on" if job["due"] else ""
        parts.append(f"\n### {i}. {'DUE' if job['due'] else 'NOT DUE'}: {e['title']} (decided {e['date']}{due})\n"
                     f"Entry: {job['text'][:500]}\nIt worked if: {e['sign']}")
        for n, s in enumerate(job["sources"], 1):
            kind = s.get("kind", "") if s["type"] == "record" else s["type"]
            parts.append(f"E{n} {s['day']} [{kind}] {s['text'][:380]}")
        if not job["sources"]:
            parts.append("(no later source)")
    reply = asker.ask("\n".join(parts) + "\n")
    if reply is None:
        return None
    out = {}
    for a in reply.get("checks") or []:
        if not isinstance(a, dict) or not str(a.get("id")).isdigit() or not 1 <= int(a["id"]) <= len(batch):
            continue
        job = batch[int(a["id"]) - 1]
        out[job["entry"]["id"]] = verdict(job, a, redact)
    return out


def verdict(job: dict, answer: dict, redact) -> dict:
    """Hold an answer to the rules. Anything that names no later source stays 'no evidence yet'."""
    entry, found = job["entry"], {f"E{n}": s for n, s in enumerate(job["sources"], 1)}
    base = {"asked": checks.today(), "seen": sorted({*entry.get("seen", []), *(s["ref"] for s in job["sources"])})}
    named = [str(x) for x in answer.get("evidence") or []] if isinstance(answer.get("evidence"), list) else []
    by = found.get(str(answer.get("replaced_by")))
    evidence = [found[x] for x in dict.fromkeys(named) if x in found]
    if by and by not in evidence:
        evidence.append(by)
    said = {k: redact(re.sub(r"\s+", " ", str(answer.get(k) or answer.get("why") or "")).strip())[0][:300]
            for k in ("why", "why_tr")}
    links = [{k: s[k] for k in ("type", "ref", "day", "title", "repo") if k in s} for s in evidence]
    if answer.get("verdict") == "reversed" and by and by["type"] == "record":
        return {**base, **said, "verdict": "reversed", "evidence": links, "replaced_by": by["ref"], "closed": by["day"]}
    if (answer.get("verdict") == "held" and job["due"]
            and any(s["day"] >= halfway(entry) for s in evidence)):
        return {**base, **said, "verdict": "held", "evidence": links, "closed": checks.today()}
    return base


def run(root: Path, redact, ai_fn, *, model: str, calls: int = CALLS, db: Path | None = None) -> dict:
    data, records = checks.load(root, LEDGER), checks.filed(root)
    asker = checks.Asker(ai_fn, model, calls)
    sizes: dict[str, int] = {}
    for e in records:
        if e["kind"] == "decision":
            sizes[e["date"][:7]] = sizes.get(e["date"][:7], 0) + 1
    counts = {"picked": 0, "held": 0, "reversed": 0}
    for pack in packs(open_months(records, data)):
        picks = pick(pack, sizes, data, asker, redact)
        if picks is None:
            continue
        with checks.vault_lock():
            data = checks.load(root, LEDGER)
            have = {e["id"] for e in data["entries"]}
            data["entries"] += [p for p in picks if p["id"] not in have]
            data.setdefault("months", {}).update({m: checks.today() for m in pack})
            checks.save(root, LEDGER, data)
        counts["picked"] += len(picks)

    text = {e["path"]: (e["title"], f"{e['title']} | {e['result']}") for e in records}
    live = [e for e in data["entries"] if not (e.get("owner") or e.get("removed") or e["verdict"] == "reversed")]
    finder = Finder(sources(records, db, min((e["date"] for e in live), default=checks.today())))
    jobs = []
    for e in live:
        later = finder.later(e, *text.get(e["record"], (e["title"], e["title"])))
        big = {o["record"] for o in data["entries"] if o["topic"] == e["topic"] and not o.get("removed")}
        found = shown(later, big)
        ask, due = waiting(e, found)
        if ask:
            jobs.append({"entry": e, "due": due, "sources": found, "text": text.get(e["record"], ("", e["title"]))[1]})
    asked = 0
    for i in range(0, len(jobs), PER_CALL):
        batch = jobs[i:i + PER_CALL]
        # A decision without any later source needs no AI to stay without evidence.
        quiet = {j["entry"]["id"]: {"asked": checks.today()} for j in batch if not j["sources"]}
        loud = [j for j in batch if j["sources"]]
        found = {**quiet, **((check(loud, asker, redact) or {}) if loud else {})}
        asked += len(found)
        with checks.vault_lock():
            data = checks.load(root, LEDGER)
            for e in data["entries"]:
                if e["id"] in found and not (e.get("owner") or e.get("removed")):   # corrected while the AI was reading
                    before = e["verdict"]
                    e.update(found[e["id"]])
                    if e["verdict"] != before:
                        counts[e["verdict"]] += 1
            checks.save(root, LEDGER, data)
    with checks.vault_lock():
        data = checks.load(root, LEDGER)
        data["last_run"] = checks.today()
        checks.commit(root, [checks.save(root, LEDGER, data)],
                      f"decisions: {counts['picked']} picked, {counts['held']} held, {counts['reversed']} reversed")
    return {**counts, "left": len(jobs) - asked, "failed": asker.failed}


# ---------------------------------------------------------------- the owner's word

def correct(root: Path, entry_id: str, *, verdict: str | None = None, removed: bool | None = None) -> dict:
    """The owner sets a verdict, takes a decision off the list, or (verdict 'auto') hands it back to the check."""
    if verdict not in (None, "auto", *VERDICTS):
        raise ValueError("verdict")
    with checks.vault_lock():
        data = checks.load(root, LEDGER)
        entry = next((e for e in data["entries"] if e["id"] == entry_id), None)
        if entry is None:
            raise Refused("missing", entry_id)
        if not checks.editable(data):
            raise Refused("mirror", "correct it on the computer that runs the check")
        if removed is not None:
            entry["removed"] = removed
        if verdict == "auto":
            entry.update(entry.pop("before", {"verdict": "none"}))
            entry.pop("owner", None)
        elif verdict:
            entry.setdefault("before", {"verdict": entry["verdict"]})
            entry.update(verdict=verdict, owner=checks.today())
        what = verdict or ("removed" if removed else "back on the list")
        checks.commit(root, [checks.save(root, LEDGER, data)], f"decisions: {entry['title']}: {what} (owner)")
    return entry


def cmd_decisions(a, root: Path, redact, ai_fn=brain_rollup.ask_ai) -> int:
    db = Path(a.db).expanduser() if a.db else default_db()
    if not a.apply:
        data, records = checks.load(root, LEDGER), checks.filed(root)
        months = open_months(records, data)
        print(f"brain decisions (dry-run, no AI): {len(data['entries'])} on the list, {len(months)} month(s) to pick from, "
              f"{len(packs(months))} call(s)")
        for month, found in months.items():
            print(f"\n{month}: {len(found)} shortlisted")
            for e in found[:a.show]:
                print(f"  {weight(e):5.1f} {e['date']} [{e['topic']}] {e['title']}")
        print("Re-run with --apply to pick, check and write the list.")
        return 0
    if not checks.is_repo(root):
        print("brain decisions: the vault is not a git repository", file=sys.stderr)
        return 1
    if ai_fn is brain_rollup.ask_ai:
        ok, why = brain_rollup.ai_ready()
        if not ok:
            print(f"brain decisions: skipped, nothing written: {why}")
            return 0
    n = run(root, redact, ai_fn, model=a.model, calls=a.calls, db=db)
    print(f"brain decisions: {n['picked']} picked, {n['held']} held, {n['reversed']} reversed, "
          f"{n['left']} left for the next run")
    return 1 if n["failed"] else 0


def add_parser(sub, common) -> None:
    p = sub.add_parser("decisions", parents=[common], help="pick the big decisions and check whether they held")
    p.add_argument("--apply", action="store_true", help="ask AI and write the list (default: show the shortlist, no AI)")
    p.add_argument("--calls", type=int, default=CALLS, help=f"most AI calls in one run (default: {CALLS})")
    p.add_argument("--show", type=int, default=8, help="shortlisted decisions to print per month in a dry run")
    p.add_argument("--db", default="", help="Defter's database, for commits and mail (default: this checkout's)")
    p.add_argument("--model", default=brain_rollup.AI_MODEL, help=f"agy model name (default: {brain_rollup.AI_MODEL})")
