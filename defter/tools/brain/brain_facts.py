"""brain facts: find facts that have two different values in the notes and correct the wrong one.

Plain code does the wide part: it reads every value (number, date, status) with the words around it out of the curated
pages, the always-loaded profile and the filed records. Two routes lead to a candidate: the same subject with another
value, and a record that itself calls a value wrong or outdated while a page still has it. AI only judges that short
list. Python then holds the verdict to the fixed order of trust (official document, the owner's own newer statement,
what an agent worked out), edits the source page and commits each correction alone. What stays open is listed as unclear.
"""
from __future__ import annotations

import math
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import brain_checks as checks  # noqa: E402
import brain_rollup  # noqa: E402
from brain_checks import STOP, WORD, Refused, fold, stem  # noqa: E402

LEDGER = "facts"
CALLS = 5          # AI calls in one run
PER_CALL = 12      # groups in one call
LOW = 0.55         # below this two values are about different things
RANK = {"agent": 1, "owner": 2, "official": 3}

MONTHS = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}
MONTHS.update({"january": 1, "february": 2, "march": 3, "april": 4, "june": 6, "july": 7, "august": 8,
               "september": 9, "october": 10, "november": 11, "december": 12, "ocak": 1, "subat": 2, "mart": 3,
               "nisan": 4, "mayis": 5, "haziran": 6, "temmuz": 7, "agustos": 8, "eylul": 9, "ekim": 10,
               "kasim": 11, "aralik": 12})
ISO = re.compile(r"\b(20\d\d|19\d\d)-(\d\d)-(\d\d)\b")
DMY = re.compile(r"\b(\d{1,2})[./](\d{1,2})[./]((?:19|20)\d\d)\b")
MONTH = "|".join(sorted([*MONTHS, "şubat", "mayıs", "ağustos", "eylül", "kasım", "aralık"], key=len, reverse=True))
WORD_DATE = re.compile(rf"(?<![\w-])(?:(?P<d1>\d{{1,2}})(?:[–/-]\d{{1,2}})?\s+)?(?P<m>(?i:{MONTH}))(?!\w)\.?"
                       r"(?:\s+(?P<d2>\d{1,2})(?!\d|[.,]\d)(?:[–/-]\d{1,2})?)?(?:,?\s+(?P<y>(?:19|20)\d\d))?(?!\w)")
# A date is a fact of its own only behind one of these; every other date in a note says when something was written.
DATE_CUE = set("""end due deadline scheduled rescheduled expire until start begin born moved postponed appointment lease
renewal graduation exam final launch release bitis bitiyor son randevu ertelendi dogum teslim sinav basliyor""".split())
STATUS = {
    "active": "on", "running": "on", "live": "on", "enabled": "on", "aktif": "on",
    "retired": "off", "stopped": "off", "disabled": "off", "dead": "off", "closed": "off", "cancelled": "off",
    "canceled": "off", "dropped": "off", "deprecated": "off", "removed": "off", "kapandi": "off", "iptal": "off",
    "pending": "wait", "waiting": "wait", "awaiting": "wait", "bekliyor": "wait",
    "accepted": "yes", "approved": "yes", "won": "yes", "kabul": "yes",
    "rejected": "no", "declined": "no", "lost": "no", "reddedildi": "no",
}
MONEY = {"tl": "tl", "try": "tl", "₺": "tl", "$": "usd", "usd": "usd", "€": "eur", "eur": "eur", "£": "gbp"}
# Values that move from day to day: two readings on different days never contradict each other.
MEASURES = set("""kg cm mm kcal cal g mg mcg µg ml l litre liter bpm mmhg ng pg iu h min minute dakika sec second ms gb
mb kb token px fps rep set lb view""".split())
ALIAS = {"gno": "gpa", "agno": "gpa", "cgpa": "gpa", "akts": "ects", "ect": "ects", "lira": "tl", "gun": "day",
         "ay": "month", "yil": "year", "hafta": "week", "kural": "rule", "mo": "month", "yr": "year", "hr": "h",
         "hour": "h", "saat": "h", "gram": "g"}
# The text itself says that a value next to it is the old or the wrong one.
FLAG = re.compile(r"\b(stale|conflict\w*|contradict\w*|wrong(?:ly)?|incorrect\w*|outdated|correct(?:s|ed|ion)|"
                  r"discrepan\w*|supersed\w*|no longer|mistaken|differs? from|instead of|retired?|replac\w+|"
                  r"withdr[ae]w\w*|geçersiz|yanlış\w*|düzelt\w*|çeliş\w*|eski)\b", re.I)
OFFICIAL = re.compile(r"\b(official\w*|transcript|certificate|contract|invoice|receipt|e-?devlet|e-?nab[ıi]z|resm[iî]|"
                      r"belge\w*|sözleşme\w*|fatura\w*|dekont|transkript\w*|tapu|registry|gazette)\b", re.I)
OWNER = re.compile(r"\b(stated?|states|said|says|confirm\w*|corrected|told|decided|reported|(?:his|her|own) words|"
                   r"user|owner|söyledi|belirtti|düzeltti)\b", re.I)
NUMBER = re.compile(
    r"(?<![\w.,:/#§-])(?P<pre>[$€£₺]|TL\s)?(?P<num>\d{1,3}(?:[.,]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)"
    r"(?P<mul>\s?(?:[KkMmBb]|bin|milyon|million)(?!\w))?(?![\w:]|[.,]\d|-\d)(?P<post>\s?[%₺€$])?")
RANGE = re.compile(r"\d[\d.,]*\s?[%KkMm]?\s?[–—-]\s?[~$€₺]?\d[\d.,]*")
CLAUSE = re.compile(r"(?<=[a-zçğıöşü)\]0-9])[.!?]\s+(?=[A-ZÇĞİÖŞÜ(\"“'0-9])|;\s+|\s[·•|]\s")
WINDOW = 9

PROMPT = """You check one person's private notes for facts that are written down with two different values.
A program found the groups below. P is a line on a page that may be corrected. R is a filed record: evidence only.

For each group choose one verdict:
- "fine": the usual answer. The statements are about different things, or they agree, or the value changes over time and
  each one was right on its own date, or it is a plan, an opinion or a change of mind, or the line only reports what was
  true on a stated day.
- "wrong": both are about the same fact, that fact has one right answer, and a P line states the wrong or replaced value
  as if it still held.
- "unclear": the same fact, two values, and the statements do not show which one is right. Also when a record withdraws a
  value, or calls it wrong or out of date, and a P line still states it, but no statement gives the right one.

Order of trust: "official" (transcript, contract, invoice, registry, lab report) beats "owner" (the person's own
statement; a newer one beats an older one) beats "agent" (something an assistant worked out, counted or summarised).

For "wrong" also give:
- right: the label of the statement with the right value, right_source: official, owner or agent
- edits: one per P line that is wrong: {"in": "P1", "source": "official|owner|agent", "old": "...", "new": "..."}.
  "old" is copied character for character from that P line, short, with the wrong value in it and enough words around it
  that it stands only once in the line. "new" replaces it: same language, same Markdown, no history, and only numbers and
  names that stand in the statements. An "as of" date next to the old value becomes the date of the right statement.
For "wrong" and "unclear" also give fact (what it is about, at most 6 words) and why (one short sentence), each in
English and in Turkish (fact_tr, why_tr).

Return ONLY JSON: {"groups": [{"id": 1, "verdict": "fine"}, {"id": 2, "verdict": "wrong", "fact": "", "fact_tr": "",
"right": "R1", "right_source": "owner", "edits": [], "why": "", "why_tr": ""}]}
"""


# ---------------------------------------------------------------- reading values out of text

def term(word: str) -> str:
    word = stem(fold(word))
    return ALIAS.get(word, word)


def plain(line: str) -> str:
    """The line without Markdown marks; links keep their text only."""
    line = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", line)
    line = re.sub(r"https?://\S+", " ", line)
    line = re.sub(r"[`*]|(?<!\w)_|_(?!\w)|~~", "", line)
    return re.sub(r"^\s*(?:[-+>]\s+|#{1,6}\s+|\d+\.\s+)+", "", line).strip()


def to_number(raw: str) -> float:
    """'1,250' and '1.250' are the same count; '2,75' and '2.75' the same decimal."""
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", raw):
        return float(re.sub(r"[.,]", "", raw))
    whole, sep, part = raw.replace(",", ".").rpartition(".")
    return float(f"{whole.replace('.', '')}.{part}") if sep else float(part)


def numbers(text: str) -> set[float]:
    """Every number in a text, dates and times taken apart, for asking whether a new one was made up."""
    return {to_number(n) for n in re.findall(r"\d{1,3}(?:[.,]\d{3})+(?!\d)|\d+(?:[.,]\d+)?", text)}


def days_in(text: str, year: str = "") -> list[str]:
    """Every date in a text as an ISO day: 2026-04-12, 12.04.2026, 'Apr 12, 2026', '12 Nisan 2026', 'Apr 2026' (its first
    day), and 'Apr 12' when the year is known from around it."""
    found = [(m.start(), "-".join(m.groups())) for m in ISO.finditer(text)]
    found += [(m.start(), f"{m[3]}-{int(m[2]):02d}-{int(m[1]):02d}") for m in DMY.finditer(text)]
    for m in WORD_DATE.finditer(text):
        month, when = MONTHS[fold(m["m"])], m["y"] or year
        day = int(m["d1"] or m["d2"] or 1)
        if when and (m["d1"] or m["d2"] or m["y"]) and 1 <= day <= 31:
            found.append((m.start(), f"{when}-{month:02d}-{day:02d}"))
    return [day for _, day in sorted(found)]


def clauses(text: str) -> list[str]:
    return [text] if text.startswith("|") else [c for c in CLAUSE.split(text) if c.strip()]


def crowded(clause: str) -> bool:
    """A lab panel or a row of readings: numbers with hardly any words, nothing that names a single fact."""
    n = len(NUMBER.findall(clause))
    return n >= 6 and n >= 0.3 * len(WORD.findall(clause))


def unit_of(clause: str, m: re.Match) -> str:
    """What a number counts or measures; '' when nothing next to it says so."""
    sign, rest = fold((m["pre"] or m["post"] or "").strip()), clause[m.end():]
    after = [fold(w) for w in WORD.findall(rest[:60])]
    before = [fold(w) for w in WORD.findall(clause[:m.start()])]
    if sign == "%" or (after and after[0] in ("percent", "yuzde")):
        return "%"
    if sign in MONEY:
        return MONEY[sign]
    if after and re.match(r"\s?(?:TL|TRY|USD|EUR)\b", rest):
        return MONEY[after[0]]
    if re.match(r"\s*(?:of|/|out of)\s*\d", rest):   # '60 of 120 credits'
        return next((term(w) for w in after if not w[0].isdigit() and w not in ("of", "out")), "")
    if after and re.match(r"[\s-]{0,2}[^\W\d_]", rest) and after[0] not in STOP:
        return term(after[0])
    if before and re.search(r"(?:[=:]|\bis|\bat)\s*[~≈]?$", clause[:m.start()]):
        return next((term(w) for w in reversed(before) if w not in STOP), "")
    if before and before[-1] not in STOP and "." in m["num"].replace(",", "."):
        return term(before[-1])                       # 'GPA 2.75'
    return "value" if len(WORD.findall(clause)) <= 2 else ""


def values(clause: str) -> list[tuple]:
    """(kind, unit, value, start, end) for every number, dated deadline and status word in one clause."""
    out = []
    taken = [m.span() for rx in (ISO, DMY, RANGE) for m in rx.finditer(clause)]   # '25–26' has no single value
    taken += [m.span() for m in WORD_DATE.finditer(clause) if m["d1"] or m["d2"] or m["y"]]
    for m in ISO.finditer(clause):
        if {term(w) for w in WORD.findall(clause[:m.start()])[-4:]} & DATE_CUE:
            out.append(("date", "date", m.group(0), *m.span()))
    for m in NUMBER.finditer(clause):
        if any(a < m.end() and m.start() < b for a, b in taken):
            continue
        mul = fold((m["mul"] or "").strip())
        num = to_number(m["num"]) * {"k": 1e3, "bin": 1e3, "m": 1e6, "milyon": 1e6, "million": 1e6, "b": 1e9}.get(mul, 1)
        unit, bare = unit_of(clause, m), not (mul or m["pre"] or m["post"])
        if not unit or unit in MONTHS or (bare and 1900 <= num <= 2100 and num == int(num)):
            continue
        if bare and re.search(r"[A-ZÇĞİÖŞÜ]{2,}\s$", clause[:m.start()]) and unit != "gpa":
            continue  # 'ECON 202': part of a name
        out.append(("number", unit, num, *m.span()))
    for m in WORD.finditer(clause):
        if fold(m.group(0)) in STATUS:
            out.append(("status", "status", STATUS[fold(m.group(0))], *m.span()))
    return out


def subject(words: list[str], unit: str = "") -> list[str]:
    """The words that can name a subject. Numbers, months and filler never do."""
    out = []
    for w in map(term, words):
        out.append(w if len(w) > 1 and not w[0].isdigit() and w not in STOP and w not in MONTHS and w != unit else "")
    return out


def claims_in(text: str, path: str, where: str, *, day: str = "", title: str = "", today: str = "") -> list[dict]:
    """Every value in a text with the words around it. `day` is a record's own date; a page's line is dated by the newest
    date it carries, else by its heading or the page."""
    out: list[dict] = []
    today = today or checks.today()

    def newest(found: list[str]) -> str:
        return max((d for d in found if d <= today), default="")

    page_day = day or next(iter(days_in("\n".join(text.splitlines()[:8]))), "")
    heading, heading_day, fence, front = title, page_day, False, False
    for no, raw in enumerate(text.splitlines(), 1):
        if (no == 1 or front) and raw.strip() == "---":
            front = not front
            continue
        if raw.lstrip().startswith("```"):
            fence = not fence
            continue
        if front or fence or not raw.strip() or raw.lstrip().startswith("<!--"):
            continue
        line, year = plain(raw), (heading_day or page_day)[:4]
        if raw.startswith("#"):
            heading, heading_day = line, newest(days_in(line, year)) or page_day
        bold = re.match(r"\s*[-*]\s+\*\*(.{2,60}?)[.:]?\*\*", raw)
        head = [w for w in subject(WORD.findall(f"{heading} {plain(bold[1]) if bold else ''}")) if w]
        line_day = newest(days_in(line, year))
        for clause in clauses(line):
            if crowded(clause):
                continue
            for kind, unit, value, a, b in values(clause):
                near: dict[str, int] = {}
                for words in (reversed(WORD.findall(clause[:a])), WORD.findall(clause[b:])):
                    for i, w in enumerate(subject(list(words)[:WINDOW], unit)):
                        if w:
                            near[w] = min(i, near.get(w, WINDOW))
                if len(near) < 2:   # a table cell or a form field: the heading is the subject
                    near = {**{w: 4 for w in head}, **near}
                own = newest([d for d in days_in(clause, year) if d != value])
                out.append({
                    "path": path, "line": no, "raw": raw, "clause": clause.strip(), "where": where, "kind": kind,
                    "unit": unit, "value": value, "text": clause[a:b].strip(), "terms": near, "head": set(head),
                    "day": day or own or line_day or heading_day,
                    "dated": not day and bool(own or line_day or days_in(heading, year)),
                })
    return out


def curated_pages(root: Path) -> list[Path]:
    """The pages a correction may edit: curated notes and the profile's sources. Never a generated file or a record."""
    notes = [p for p in sorted((root / "notes").rglob("*.md")) if p.relative_to(root / "notes").parts[0] != "log"]
    return notes + sorted((root / "core" / "src").glob("*.md"))


def curated_claims(root: Path) -> list[dict]:
    return [c for p in curated_pages(root)
            for c in claims_in(p.read_text(encoding="utf-8", errors="ignore"), p.relative_to(root).as_posix(), "page")]


def record_claims(records: list[dict]) -> list[dict]:
    out = []
    for e in records:
        if brain_rollup.MEAL_NOISE_RE.search(e["title"]):
            continue
        for field in ("title", "context", "result"):
            for c in claims_in(e[field], e["path"], "record", day=e["date"], title=e["title"]):
                out.append({**c, "field": field, "record": e, "flags": bool(FLAG.search(c["clause"]))})
    return out


# ---------------------------------------------------------------- candidates

def same_value(a: dict, b: dict) -> bool:
    if a["kind"] != "number":
        return a["value"] == b["value"]
    x, y = float(a["value"]), float(b["value"])
    if x == y:
        return True
    if abs(x - y) > 0.01 * max(abs(x), abs(y)):
        return False
    return any(round(p, d) == q for p, q in ((x, y), (y, x)) for d in range(-6, 3))   # one is the other, rounded


def weights(claims: list[dict]) -> dict[str, float]:
    seen: dict[str, set] = {}
    for c in claims:
        for w in c["terms"]:
            seen.setdefault(w, set()).add((c["path"], c["line"]))
    total = len({(c["path"], c["line"]) for c in claims}) or 1
    return {w: math.log(1 + total / len(s)) for w, s in seen.items()}


def score(a: dict, b: dict, idf: dict[str, float]) -> tuple[float, int]:
    """How much of the subject two claims share: rare words and words next to the value count more."""
    ta, tb = a["terms"], b["terms"]
    shared = set(ta) & set(tb)
    if not shared:
        return 0.0, 0

    def mass(terms, words):
        return sum(idf.get(w, 1.0) * (1 - 0.06 * terms[w]) for w in words)

    top, ma, mb = mass(ta, shared) + mass(tb, shared), mass(ta, ta), mass(tb, tb)
    helped = len(((set(ta) & b["head"]) | (set(tb) & a["head"])) - shared)
    # A short sentence inside a long one matches the short one fully, so both views count.
    return 0.5 * top / (ma + mb) + 0.25 * top / min(ma, mb) + 0.08 * min(helped, 3), len(shared)


def spread(a: dict, b: dict) -> bool:
    """Two readings of something that changes."""
    if a["unit"] in MEASURES and a["path"] == b["path"]:
        return True
    if a["day"] == b["day"] or not (a["day"] and b["day"]):
        return False
    return a["unit"] in MEASURES or (a["dated"] and (b["dated"] or b["where"] == "page"))


def other_value(curated: list[dict], records: list[dict], idf: dict[str, float]) -> list[tuple]:
    """Route 1: the same subject with a different value."""
    index: dict[tuple, list[dict]] = {}
    for c in curated + [r for r in records if r["field"] != "context"]:
        index.setdefault((c["kind"], c["unit"]), []).append(c)
    lines: dict[tuple, list[tuple]] = {}
    for a in curated:
        for b in index[(a["kind"], a["unit"])]:
            if b["where"] == "page" and (b["path"], b["line"]) <= (a["path"], a["line"]):
                continue
            s, shared = score(a, b, idf)
            if s >= LOW and shared >= (3 if a["kind"] == "status" else 2):
                key = (a["path"], a["line"], a["clause"], b["path"], b["line"], b["clause"], a["unit"])
                lines.setdefault(key, []).append((s, a, b))
    others: dict[int, set] = {}
    for found in lines.values():
        for _, a, b in found:
            if a["path"] == b["path"]:
                others.setdefault(id(a), set()).add(b["value"])
                others.setdefault(id(b), set()).add(a["value"])
    logs = {key for key, seen in others.items() if len(seen) >= 2}   # one page listing reading after reading
    out = []
    for found in lines.values():
        # One value answers one value: '30 cm bowl, 12 cm cup' against the same list agrees twice.
        found.sort(key=lambda f: -(f[0] + (0.25 if same_value(f[1], f[2]) else 0)))
        used: set[int] = set()
        for s, a, b in found:
            if id(a) in used or id(b) in used:
                continue
            used |= {id(a), id(b)}
            if same_value(a, b) or spread(a, b) or (a["path"] == b["path"] and (id(a) in logs or id(b) in logs)):
                continue
            if any(same_value({**a, "value": v[2]}, b) for v in values(plain(a["raw"])) if v[1] == a["unit"]):
                continue  # the line already carries the other value next to this one
            official = bool(OFFICIAL.search(b["clause"]))
            if b["where"] == "record" and a["day"] and b["day"] < a["day"] and not official:
                continue  # the page was written after this record
            out.append((s + (0.1 if official else 0), a, b))
    return out


def flagged(curated: list[dict], records: list[dict], idf: dict[str, float]) -> list[tuple]:
    """Route 2: a later record names this very value and says that it is wrong, old or replaced."""
    index: dict[tuple, list[dict]] = {}
    for c in curated:
        if c["kind"] == "number":
            index.setdefault((c["kind"], c["unit"]), []).append(c)
    out = []
    for b in records:
        if not b["flags"] or b["kind"] != "number":
            continue
        found = index.get((b["kind"], b["unit"]), [])
        for a in found:
            if not same_value(a, b) or a["day"] >= b["day"]:
                continue
            shared = set(a["terms"]) & (set(b["terms"]) | b["head"])
            rare = [w for w in shared if idf.get(w, 1) > 3]
            if rare and (len(shared) >= 2 or (len(found) < 20 and b["unit"] not in MEASURES)):
                out.append((1 + score(a, b, idf)[0], a, b))
    return out


def group_key(pages: list[dict], others: list[dict]) -> str:
    return checks.short_id(*sorted({f"{c['path']}\t{c['clause']}\t{c['text']}" for c in pages + others}))


def candidates(root: Path, records: list[dict]) -> list[dict]:
    """One group per fact: every page line with the value and the records that speak against it, best first."""
    curated, filed = curated_claims(root), record_claims(records)
    idf = weights(curated + filed)
    found = [(*f, True) for f in flagged(curated, filed, idf)] + [(*f, False) for f in other_value(curated, filed, idf)]
    parent: dict[tuple, tuple] = {}

    def top(node):
        while parent.setdefault(node, node) != node:
            node = parent[node]
        return node

    def spot(c):   # a record names one fact per unit; a page line is one place
        return (c["path"], c["unit"]) if c["where"] == "record" else (c["path"], c["line"], c["unit"], c["value"])

    for _, a, b, _ in found:
        parent[top(spot(a))] = top(spot(b))
    groups: dict[tuple, dict] = {}
    for s, a, b, flag in sorted(found, key=lambda f: -f[0]):
        g = groups.setdefault(top(spot(a)), {"score": s, "flagged": False, "pages": [], "records": []})
        g["flagged"] |= flag
        for c in (a, b):
            side = g["records"] if c["where"] == "record" else g["pages"]
            same = [x for x in side if x["path"] == c["path"] and (c["where"] == "record" or x["line"] == c["line"])]
            if not same:
                side.append(c)
    out = []
    for g in groups.values():
        g["pages"] = g["pages"][:4]
        newest = sorted(g["records"], key=lambda c: c["day"], reverse=True)[:2]
        g["records"] = g["records"][:2] + [c for c in newest if c not in g["records"][:2]]
        out.append({**g, "key": group_key(g["pages"], g["records"])})
    return sorted(out, key=lambda g: (-g["score"], g["key"]))


# ---------------------------------------------------------------- asking and judging

def around(raw: str, claim: dict, size: int = 330) -> str:
    """The part of a long line that holds the value, unchanged, so that `old` can be copied from it."""
    if len(raw) <= 2 * size:
        return raw.strip()
    word = max(claim["text"].split(), key=len)
    spots = [m.start() for m in re.finditer(re.escape(word), raw)] or [0]
    ahead = [t for t in WORD.findall(claim["clause"]) if len(t) > 3]
    at = max(spots, key=lambda i: sum(t in raw[max(0, i - 120):i + 120] for t in ahead))
    return raw[max(0, at - size):at + size].strip()


def labelled(group: dict) -> dict[str, dict]:
    out = {f"P{i}": c for i, c in enumerate(group["pages"], 1)}
    out.update({f"R{i}": c for i, c in enumerate(group["records"], 1)})
    return out


def statement(claim: dict) -> str:
    return checks.record_text(claim["record"]) if claim["where"] == "record" else around(claim["raw"], claim)


def build_prompt(groups: list[dict]) -> str:
    parts = [PROMPT, f"Today is {checks.today()}."]
    for i, g in enumerate(groups, 1):
        parts.append(f"\n### Group {i}")
        for label, c in labelled(g).items():
            if c["where"] == "record":
                parts.append(f"{label} (record, {c['day']}, {c['record']['kind']}): {statement(c)}")
            else:
                parts.append(f"{label} ({c['path']}, {'written about ' + c['day'] if c['day'] else 'no date'}): "
                             f"{statement(c)}")
    return "\n".join(parts) + "\n"


def trusted_as(claimed: str, text: str) -> str:
    """The AI may only call a source official, or the owner's own word, when the text says so. Everything else is what
    an agent read or worked out: a figure 'said' in a paper is no word of the owner."""
    cue = {"official": OFFICIAL, "owner": OWNER}.get(claimed)
    return claimed if cue and cue.search(text) else "agent"


def newer(right: dict, wrong: dict, root: Path) -> bool:
    if not right["day"]:
        return False
    names_it = right.get("flags", False)
    if wrong["day"]:
        return right["day"] > wrong["day"] or (names_it and right["day"] == wrong["day"])
    # An undated line is at most as new as its last edit; a record that names the old value settles it without that.
    return names_it or right["day"] >= (checks.line_day(root, wrong["path"], wrong["line"]) or "9999")


def judge(group: dict, reply: dict, root: Path, redact) -> dict:
    """The AI's verdict, held to the rules: {'verdict': 'fine'|'unclear'|'wrong', ...}. Anything that does not hold
    becomes unclear, and an unclear pair changes nothing."""
    verdict = reply.get("verdict")
    if verdict not in ("wrong", "unclear"):
        return {"verdict": "fine"}

    def said(name):
        return redact(re.sub(r"\s+", " ", str(reply.get(name) or "")).strip())[0][:300]

    out = {"verdict": "unclear", "fact": said("fact") or group["pages"][0]["clause"][:60],
           "why": said("why"), "why_tr": said("why_tr") or said("why")}
    out["fact_tr"] = said("fact_tr") or out["fact"]
    labels = labelled(group)
    right, edits = labels.get(str(reply.get("right"))), reply.get("edits")
    if verdict != "wrong" or right is None or not isinstance(edits, list) or not edits:
        return out
    source = trusted_as(str(reply.get("right_source")), statement(right))
    known = set().union(*(numbers(f"{statement(c)} {c['day']}") for c in labels.values()))
    good = []
    for e in edits:
        page = labels.get(str(e.get("in"))) if isinstance(e, dict) else None
        if page is None or page["where"] == "record" or page is right:
            return out
        old, new = str(e.get("old") or ""), redact(str(e.get("new") or ""))[0]
        if not old.strip() or not new.strip() or old == new or page["raw"].count(old) != 1:
            return out
        if "\n" in new or old.count("|") != new.count("|") or len(new) > len(old) + 160:
            return out
        if not numbers(new) <= known:
            return out   # a number that no statement has
        rank, against = RANK[source], RANK.get(str(e.get("source")), 3)
        if rank < against or (rank == against and not newer(right, page, root)):
            return {**out, "why": f"{out['why']} (the other value has the better or newer source)".strip(),
                    "why_tr": f"{out['why_tr']} (öbür değerin kaynağı daha güvenilir ya da daha yeni)".strip()}
        good.append({"path": page["path"], "old": old, "new": new, "old_line": page["raw"],
                     "new_line": page["raw"].replace(old, new)})
    return {**out, "verdict": "wrong", "edits": good, "source": source, "right": right}


# ---------------------------------------------------------------- changing pages

def swap(root: Path, edits: list[dict], before: str, after: str) -> None:
    """Replace whole lines in the pages, all or nothing, then rebuild the profile if one of its sources changed."""
    texts: dict[str, str] = {}
    for e in edits:
        rel = e["path"]
        if not (rel.startswith("notes/") or rel.startswith("core/src/")) or ".." in Path(rel).parts:
            raise Refused("generated", rel)
        if rel not in texts:
            if not (root / rel).is_file():
                raise Refused("changed", rel)
            if checks.dirty(root, rel):
                raise Refused("dirty", rel)
            texts[rel] = (root / rel).read_text(encoding="utf-8")
        lines = texts[rel].split("\n")
        if lines.count(e[before]) == 1:
            lines[lines.index(e[before])] = e[after]
            texts[rel] = "\n".join(lines)
        elif before == "new_line" and texts[rel].count(e["new"]) == 1 and len(e["new"]) > 3:
            texts[rel] = texts[rel].replace(e["new"], e["old"])   # the line was edited elsewhere since
        else:
            raise Refused("changed", rel)
    for rel, text in texts.items():
        (root / rel).write_text(text, encoding="utf-8")


def rebuild_profile(root: Path, paths: set[str], compile_path: Path | None) -> list[str]:
    """`core/digest.md` is generated, so it is compiled from the changed source and never edited."""
    if not any(p.startswith("core/src/") for p in paths) or not compile_path or not compile_path.is_file():
        return []
    r = subprocess.run([sys.executable, "-I", str(compile_path), "--root", str(root)], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"compile_core: {r.stderr.strip()[:200]}")
    return ["core/digest.md"]


def change(root: Path, edits: list[dict], before: str, after: str, message: str, compile_path: Path | None,
           extra=lambda: []) -> None:
    paths = {e["path"] for e in edits}
    ledger = checks.ledger_path(root, LEDGER)
    kept = ledger.read_bytes() if ledger.is_file() else None
    swap(root, edits, before, after)
    try:
        checks.commit(root, sorted(paths) + rebuild_profile(root, paths, compile_path) + extra(), message)
    except Exception:   # the pages were clean before this, so HEAD is what they held
        for rel in [*sorted(paths), "core/digest.md"]:
            checks.git(root, "checkout", "HEAD", "--", rel, check=False)
        if kept is not None:
            ledger.write_bytes(kept)
        raise


def signature(edit: dict) -> tuple:
    gone, come = numbers(edit["old"]) - numbers(edit["new"]), numbers(edit["new"]) - numbers(edit["old"])
    return (edit["path"], *sorted(gone), "to", *sorted(come)) if gone else (edit["path"], fold(edit["old"]))


def undo(root: Path, entry_id: str, compile_path: Path | None = None) -> dict:
    """Put the old text back in one commit. The entry stays, so the same change is not made again."""
    with checks.vault_lock():
        data = checks.load(root, LEDGER)
        entry = next((e for e in data["entries"] if e["id"] == entry_id), None)
        if entry is None or entry["state"] != "corrected":
            raise Refused("missing", entry_id)
        if not checks.editable(data):
            raise Refused("mirror", "undo it on the computer that runs the check")

        def mark() -> list[str]:
            entry.update(state="undone", undone=checks.today())
            return [checks.save(root, LEDGER, data)]

        change(root, entry["edits"], "new_line", "old_line", f"facts: undo {entry['fact']}\n\nCorrection: {entry_id}",
               compile_path, mark)
    return entry


# ---------------------------------------------------------------- one run

def listed(claim: dict) -> dict:
    text = claim["record"]["title"] if claim["where"] == "record" else claim["clause"]
    return {"path": claim["path"], "day": claim["day"], "text": text[:300], "value": claim["text"]}


def tidy(root: Path, data: dict) -> None:
    """Follow what people did by hand: a reverted correction counts as undone, a settled unclear pair leaves the list."""
    kept = []
    for e in data["entries"]:
        if e["state"] == "corrected":
            texts = [((root / x["path"]).read_text(encoding="utf-8").split("\n") if (root / x["path"]).is_file() else [], x)
                     for x in e["edits"]]
            if all(x["old_line"] in lines and x["new_line"] not in lines for lines, x in texts):
                e.update(state="undone", undone=checks.today())
        elif e["state"] == "unclear":
            page = root / e["edits"][0]["path"]
            if not page.is_file() or e["edits"][0]["old_line"] not in page.read_text(encoding="utf-8").split("\n"):
                continue
        kept.append(e)
    data["entries"] = kept


def settle(root: Path, group: dict, answer: dict, redact, compile_path: Path | None, day: str) -> str:
    """Act on one answer and write it down, all under the vault's lock: the site may undo something meanwhile."""
    with checks.vault_lock():
        data = checks.load(root, LEDGER)
        result = judge(group, answer, root, redact)
        entry = {"id": checks.short_id(group["key"], day), "key": group["key"], "at": day}
        told = {k: result.get(k) for k in ("fact", "fact_tr", "why", "why_tr")}
        undone = {signature(x) for e in data["entries"] if e["state"] == "undone" for x in e["edits"]}
        first = group["pages"][0]
        open_lines = {(x["path"], x["old_line"]) for e in data["entries"] if e["state"] != "corrected" for x in e["edits"]}
        if result["verdict"] == "wrong" and not any(signature(x) in undone for x in result["edits"]):
            right = result["right"]
            entry.update(told, state="corrected", edits=result["edits"], source=result["source"], winner=listed(right))
            changes = "\n".join(f"{x['path']}: {x['old']} -> {x['new']}" for x in entry["edits"])
            change(root, entry["edits"], "old_line", "new_line",
                   f"facts: {entry['fact']}\n\n{changes}\n\nWhy: {entry['why']}\nSource ({entry['source']}): "
                   f"{right['path']}\nCorrection: {entry['id']}", compile_path)
        elif result["verdict"] == "unclear" and (first["path"], first["raw"]) not in open_lines:
            entry.update(told, state="unclear", edits=[{"path": first["path"], "old_line": first["raw"]}],
                         statements=[listed(c) for c in (group["pages"] + group["records"])[:4]])
        # What is left agrees, is on the list already, or is exactly what the owner undid.
        if "state" in entry:
            data["entries"].append(entry)
        data.setdefault("judged", {})[group["key"]] = day
        checks.save(root, LEDGER, data)
    return entry.get("state", "fine")


def run(root: Path, redact, ai_fn, *, model: str, calls: int = CALLS, compile_path: Path | None = None) -> dict:
    """Judge the new candidates and act on them. Returns the counts it prints."""
    with checks.vault_lock():
        data = checks.load(root, LEDGER)
        tidy(root, data)
        checks.save(root, LEDGER, data)
    found = candidates(root, checks.filed(root))
    new = [g for g in found if g["key"] not in data.get("judged", {})]
    asker, day, seen = checks.Asker(ai_fn, model, calls), checks.today(), 0
    counts = {"candidates": len(found), "new": len(new), "corrected": 0, "unclear": 0, "fine": 0}
    for i in range(0, len(new), PER_CALL):
        batch = new[i:i + PER_CALL]
        reply = asker.ask(build_prompt(batch))
        answers = {str(a.get("id")): a for a in (reply or {}).get("groups") or [] if isinstance(a, dict)}
        for n, group in enumerate(batch, 1):
            if str(n) not in answers:
                continue   # no answer is not a verdict: ask again next time
            try:
                counts[settle(root, group, answers[str(n)], redact, compile_path, day)] += 1
                seen += 1
            except Refused as ex:
                print(f"  left for the next run ({ex.code}): {ex}", file=sys.stderr)
    with checks.vault_lock():
        data = checks.load(root, LEDGER)
        alive = {g["key"] for g in found} | {e["key"] for e in data["entries"]}
        data["judged"] = {k: v for k, v in data.get("judged", {}).items() if k in alive}
        data["last_run"] = day
        tidy(root, data)   # one line can be in two groups: unclear in the first, corrected by the second
        checks.commit(root, [checks.save(root, LEDGER, data)], f"facts: weekly check, {seen} looked at ({day})")
    return {**counts, "left": len(new) - seen, "failed": asker.failed}


def cmd_facts(a, root: Path, redact, compile_path: Path, ai_fn=brain_rollup.ask_ai) -> int:
    if a.undo:
        try:
            entry = undo(root, a.undo, compile_path)
        except Refused as ex:
            print(f"brain facts: not undone ({ex.code}): {ex}", file=sys.stderr)
            return 1
        print(f"undone: {entry['fact']}")
        return 0
    if not a.apply:
        judged = checks.load(root, LEDGER).get("judged", {})
        found = [g for g in candidates(root, checks.filed(root)) if g["key"] not in judged]
        print(f"brain facts (dry-run, no AI): {len(found)} group(s) to judge, "
              f"{sum(g['flagged'] for g in found)} called wrong or old by a later record")
        for g in found[:a.show]:
            print(f"\n{g['score']:.2f}{' flagged' if g['flagged'] else ''} [{g['pages'][0]['unit']}]")
            for label, c in labelled(g).items():
                at = max(0, c["clause"].find(c["text"]) - 90)
                print(f"  {label} {c['path']}:{c['line']} {c['day']} <{c['text']}> {c['clause'][at:at + 190]}")
        print("Re-run with --apply to judge them and correct the pages.")
        return 0
    if not checks.is_repo(root):
        print("brain facts: the vault is not a git repository, and every correction needs its own commit", file=sys.stderr)
        return 1
    if ai_fn is brain_rollup.ask_ai:
        ok, why = brain_rollup.ai_ready()
        if not ok:
            print(f"brain facts: skipped, nothing written: {why}")
            return 0
    n = run(root, redact, ai_fn, model=a.model, calls=a.calls, compile_path=compile_path)
    print(f"brain facts: {n['corrected']} corrected, {n['unclear']} unclear, {n['fine']} fine, "
          f"{n['left']} left for the next run")
    return 1 if n["failed"] else 0


def add_parser(sub, common) -> None:
    p = sub.add_parser("facts", parents=[common], help="find facts with two values and correct the wrong one")
    p.add_argument("--apply", action="store_true", help="ask AI and correct the pages (default: list candidates, no AI)")
    p.add_argument("--calls", type=int, default=CALLS, help=f"most AI calls in one run (default: {CALLS})")
    p.add_argument("--show", type=int, default=20, help="candidates to print in a dry run")
    p.add_argument("--undo", default="", metavar="ID", help="take one correction back")
    p.add_argument("--model", default=brain_rollup.AI_MODEL, help=f"agy model name (default: {brain_rollup.AI_MODEL})")
