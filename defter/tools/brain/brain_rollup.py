"""brain rollup: fold new distillations/ entries into curated notes/personal/*.md and core/src/60-personal.md.

Deterministic Python handles file scanning, watermark tracking, redaction, safe section insertion (never overwriting
existing history), and recompiling core/digest.md. A headless model call (`agy -p`) only synthesizes structured JSON
bullets from the new distillations for each touched domain.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

AI_MODEL = "gemini-4-carbon-low"  # the id from `agy models`; display names change and agy rejects old ones
AI_TIMEOUT = 180
MEAL_NOISE_RE = re.compile(
    r"\b(meal \d+|dish batch|breakfast|lunch|dinner|kcal|macro|whey|ayran|daily intake|protein shake)\b",
    re.I,
)
PR_NOISE_RE = re.compile(
    r"\b(pr\s*#\d+|merged pr|pull request|issue #\d+|batch\s*\d+)\b",
    re.I,
)
MILESTONE_CATEGORIES = ("win", "work", "personal", "health", "infra")

# domain -> (curated note relative path, matching distillation topics, section label in core/src/60-personal.md)
DOMAINS: dict[str, tuple[str, set[str], str]] = {
    "dating": ("notes/personal/dating.md", {"dating"}, "Dating"),
    "health": ("notes/personal/health/health.md", {"health"}, "Health"),
    "fitness": ("notes/personal/fitness/fitness-body.md", {"fitness"}, "Body and training"),
    "home": ("notes/personal/home.md", {"home"}, "Home"),
    "money": ("notes/personal/money.md", {"money"}, "Money & Career Fallback"),
    "education": ("notes/personal/education.md", {"school", "education"}, "School & Priorities"),
    "identity": ("notes/personal/identity.md", {"identity"}, "Identity"),
    "hobbies": ("notes/personal/hobbies/hobbies-interests.md", {"hobbies", "akritai"}, "Interests"),
    "family": ("notes/personal/family.md", {"family"}, "Family"),
}

PROMPT = """You maintain Safa Öksüz's personal curated notes from newly distilled atomic entries.
Return ONLY a JSON object (no markdown fences, no commentary) with this exact schema:
{
  "bullets": ["concise factual markdown bullet starting with **YYYY-MM-DD:** ..."],
  "core_line": null or "Updated single-line replacement for the matching bullet in core/src/60-personal.md (without leading '- **Section.** '), ONLY if a standing current-state fact in the current core line is now outdated or superseded"
}

Hard rules:
- Strictly factual, neutral, blunt. NEVER invent facts, numbers, or outcomes not in the new entries.
- Keep `bullets` tight (1 to 6 bullets max): merge duplicate/redundant entries into one crisp bullet.
- Ignore trivial one-off chatter if nothing durable changed; return `"bullets": []` when nothing worth adding.
- Never include credentials, tokens, or patient data (KVKK).
- Set `core_line` to null unless a current-state fact in the existing core line is genuinely contradicted or superseded.
"""

MILESTONE_PROMPT = """You maintain Safa Öksüz's Tier-1 timeline milestones in notes/milestones.yaml from newly distilled entries.
Return ONLY a JSON object (no markdown fences, no commentary) with this exact schema:
{
  "milestones": [
    {
      "date": "YYYY-MM-DD",
      "title": "Short Turkish headline (max 70 chars)",
      "category": "win|work|personal|health|infra",
      "note_ref": "note:timeline",
      "summary": "One concise factual Turkish sentence (max 160 chars)"
    }
  ]
}

Hard rules:
- High bar: promote ONLY genuine Tier-1 life, startup, career, health, or infra turning points — matching the bar of existing entries (e.g. grants/wins like TÜBİTAK BiGG or hackathons, major launches/pivots, major strength/medical milestones, major system transitions). Typical cadence: 0 to 3 per week.
- Return {"milestones": []} when nothing clears the Tier-1 bar. Skip routine tasks, daily coding/PRs, minor bugfixes, meal logs, clip batches, follow-up emails, minor errands, or unexecuted ideas.
- NEVER duplicate an event already present in the existing milestones.yaml (even under different wording).
- Strictly factual, blunt, Turkish title and summary. NEVER invent dates, numbers, or outcomes not in the candidates.
- `date` MUST be the event's actual YYYY-MM-DD date from the candidate entries.
- `category` MUST be one of: win, work, personal, health, infra.
- Never include credentials, tokens, or patient data (KVKK).
"""


def default_watermark_path() -> Path:
    return Path(os.environ.get("BRAIN_ROLLUP_STATE", Path.home() / ".local/state/brain-rollup/watermark.json")).expanduser()


def load_watermark(path: Path) -> dict:
    if not path.is_file():
        return {"last_date": "", "seen_ids": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        out = {"last_date": str(data.get("last_date", "")), "seen_ids": list(data.get("seen_ids", []))}
        if "milestone_seen_ids" in data:
            out["milestone_seen_ids"] = list(data.get("milestone_seen_ids", []))
        return out
    except (OSError, ValueError):
        return {"last_date": "", "seen_ids": []}


def _watermark_state(last_date: str, seen_ids: set[str], ms_seen_ids: set[str] | None = None) -> dict:
    state = {"last_date": last_date, "seen_ids": sorted(seen_ids)}
    if ms_seen_ids is not None:
        state["milestone_seen_ids"] = sorted(ms_seen_ids)
    return state


def save_watermark(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def parse_distillation(path: Path) -> dict | None:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    lines = text.splitlines()
    meta: dict[str, str] = {}
    end = 0
    if lines and lines[0].strip() == "---":
        for i in range(1, min(30, len(lines))):
            if lines[i].strip() == "---":
                end = i
                break
            if ":" in lines[i]:
                k, v = lines[i].split(":", 1)
                v = v.strip()
                if v.startswith('"') and v.endswith('"'):
                    try:
                        v = json.loads(v)
                    except ValueError:
                        v = v.strip('"')
                meta[k.strip().lower()] = v.strip("'")
    date = (meta.get("date") or path.name[:10])[:10]
    topic = meta.get("topic", "").lower()
    title = meta.get("title", "") or path.stem
    eid = meta.get("id", "") or path.stem
    kind = meta.get("kind", "")
    result = ""
    context = ""
    evidence = ""
    for ln in lines[end + 1:]:
        s = ln.strip()
        if s.startswith("- **Decision/Result:**"):
            result = s.replace("- **Decision/Result:**", "", 1).strip()
        elif s.startswith("- **Context:**"):
            context = s.replace("- **Context:**", "", 1).strip()
        elif s.startswith("- **Evidence:**"):
            evidence = s.replace("- **Evidence:**", "", 1).strip()
    return {"id": eid, "date": date, "topic": topic, "kind": kind, "title": title,
            "context": context, "result": result, "evidence": evidence, "path": str(path)}


def distillation_dirs(root: Path) -> list[Path]:
    out = []
    for rel in ("distillations", "notes/log"):
        d = root / rel
        if d.is_dir():
            out.append(d)
    return out


def collect_new_entries(root: Path, *, since: str = "", seen_ids: set[str] | None = None,
                        only_domain: str = "") -> dict[str, list[dict]]:
    seen = seen_ids or set()
    topic_to_domain = {t: dom for dom, (_, topics, _) in DOMAINS.items() for t in topics}
    grouped: dict[str, list[dict]] = {}
    for base in distillation_dirs(root):
        for p in sorted(base.rglob("*.md")):
            item = parse_distillation(p)
            if not item:
                continue
            dom = topic_to_domain.get(item["topic"])
            if not dom or (only_domain and dom != only_domain):
                continue
            if item["id"] in seen:
                continue
            if since and item["date"] < since:
                continue
            if dom == "fitness" and MEAL_NOISE_RE.search(item["title"]):
                continue
            grouped.setdefault(dom, []).append(item)
    for dom in grouped:
        grouped[dom].sort(key=lambda x: (x["date"], x["id"]))
    return grouped


def collect_milestone_candidates(root: Path, *, since: str = "", seen_ids: set[str] | None = None) -> list[dict]:
    """Scan all topics for event/decision distillations that could clear the Tier-1 milestone bar."""
    seen = seen_ids or set()
    items: list[dict] = []
    for base in distillation_dirs(root):
        for p in sorted(base.rglob("*.md")):
            item = parse_distillation(p)
            if not item or item["kind"] not in ("event", "decision"):
                continue
            if item["id"] in seen:
                continue
            if since and item["date"] < since:
                continue
            if MEAL_NOISE_RE.search(item["title"]) or PR_NOISE_RE.search(item["title"]):
                continue
            items.append(item)
    items.sort(key=lambda x: (x["date"], x["id"]))
    return items


def build_milestone_prompt(existing_yaml: str, candidates: list[dict]) -> str:
    tail = existing_yaml[-4000:] if len(existing_yaml) > 4000 else existing_yaml
    lines = []
    for e in candidates[-50:]:
        line = f"- {e['date']} [{e['topic']}/{e['kind']}] {e['title']}"
        if e["result"]:
            line += f" — {e['result'][:260]}"
        lines.append(line)
    return (
        f"{MILESTONE_PROMPT}\n\n"
        f"Existing notes/milestones.yaml tail:\n{tail}\n\n"
        f"New candidate distillations ({len(candidates)} total):\n" + "\n".join(lines) + "\n"
    )


def _norm_tokens(s: str) -> set[str]:
    fold = str.maketrans({"ç": "c", "ğ": "g", "ı": "i", "ö": "o", "ş": "s", "ü": "u",
                          "İ": "i", "Ç": "c", "Ğ": "g", "Ö": "o", "Ş": "s", "Ü": "u"})
    return {tok for tok in re.findall(r"[a-z0-9]+", s.translate(fold).lower()) if len(tok) >= 3}


def _existing_milestones(yaml_text: str) -> list[tuple[str, str]]:
    in_ms = False
    cur_date = ""
    cur_title = ""
    found: list[tuple[str, str]] = []
    for raw in yaml_text.splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if not raw.startswith((" ", "\t")) and s.endswith(":"):
            if cur_date and cur_title:
                found.append((cur_date, cur_title))
                cur_date = cur_title = ""
            in_ms = s[:-1].strip() == "milestones"
            continue
        if not in_ms:
            continue
        if s.startswith("- "):
            if cur_date and cur_title:
                found.append((cur_date, cur_title))
                cur_date = cur_title = ""
            s = s[2:].strip()
        if ":" in s:
            k, _, v = s.partition(":")
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k == "date":
                cur_date = v[:10]
            elif k == "title":
                cur_title = v
    if cur_date and cur_title:
        found.append((cur_date, cur_title))
    return found


def _is_duplicate_milestone(date: str, title: str, existing: list[tuple[str, str]]) -> bool:
    low = title.lower()
    toks = _norm_tokens(title)
    for ed, et in existing:
        if ed != date:
            continue
        if et.lower() == low:
            return True
        etoks = _norm_tokens(et)
        if toks and etoks:
            overlap = len(toks & etoks) / min(len(toks), len(etoks))
            if overlap >= 0.6:
                return True
    return False


def _yaml_value(value: str) -> str:
    clean = re.sub(r"\s+", " ", value).strip()
    if not clean:
        return '""'
    if ": " in clean or clean.endswith(":") or clean[0] in "#'\"-[{*&!%@`":
        return json.dumps(clean, ensure_ascii=False)
    return clean


def append_milestones_yaml(yaml_path: Path, items: list[dict], redact) -> list[dict]:
    """Validate, redact, deduplicate, and atomically append Tier-1 milestones to notes/milestones.yaml."""
    if not items or not yaml_path.is_file():
        return []
    text = yaml_path.read_text(encoding="utf-8")
    existing = _existing_milestones(text)
    added: list[dict] = []
    blocks: list[str] = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        date = str(raw.get("date") or "").strip()[:10]
        try:
            dt.date.fromisoformat(date)
        except ValueError:
            continue
        category = str(raw.get("category") or "").strip().lower()
        if category not in MILESTONE_CATEGORIES:
            continue
        title = re.sub(r"\s+", " ", str(raw.get("title") or "")).strip()[:100]
        summary = re.sub(r"\s+", " ", str(raw.get("summary") or "")).strip()[:220]
        if len(title) < 3 or len(summary) < 3:
            continue
        title, _ = redact(title)
        summary, _ = redact(summary)
        note_ref = re.sub(r"\s+", "", str(raw.get("note_ref") or "").strip())
        if not note_ref.startswith("note:"):
            note_ref = "note:timeline"
        if _is_duplicate_milestone(date, title, existing):
            continue
        existing.append((date, title))
        entry = {"date": date, "title": title, "category": category, "note_ref": note_ref, "summary": summary}
        added.append(entry)
        blocks.append(
            f"  - date: {date}\n"
            f"    title: {_yaml_value(title)}\n"
            f"    category: {category}\n"
            f"    note_ref: {note_ref}\n"
            f"    summary: {_yaml_value(summary)}"
        )
    if not blocks:
        return []
    prefix = text.rstrip()
    if not re.search(r"^milestones:\s*$", prefix, re.M):
        prefix = (prefix + "\n\nmilestones:") if prefix else "milestones:"
    updated = prefix + "\n\n" + "\n\n".join(blocks) + "\n"
    tmp = yaml_path.with_suffix(".tmp")
    tmp.write_text(updated, encoding="utf-8")
    os.replace(tmp, yaml_path)
    return added


def ai_ready() -> tuple[bool, str]:
    """(ok, why). Signed out, `agy -p` opens a Google sign-in tab on every call; `login --status` checks quietly and
    also fails when Google is unreachable. Same check as brain_distill.backend_ready."""
    cli = shutil.which("agy")
    if not cli:
        return False, "agy CLI not found on PATH"
    try:
        r = subprocess.run([cli, "login", "--status"], capture_output=True, text=True, timeout=60)
    except (subprocess.TimeoutExpired, OSError) as e:
        return False, f"agy login --status failed: {e}"
    if r.returncode != 0:
        return False, f"agy is signed out or Google is unreachable ({(r.stderr or r.stdout).strip()[:160]})"
    return True, ""


def ask_ai(prompt: str, model: str = AI_MODEL) -> dict:
    cli = shutil.which("agy")
    if not cli:
        raise RuntimeError("agy CLI not found on PATH")
    env = {**os.environ, "NO_COLOR": "1"}
    # -p takes the next word as its prompt, so the prompt is attached to it. No tools: the reply is only JSON.
    cmd = [cli, "--model", model, "--disable-slash-commands", "--settings", '{"permissions":{"deny":["*"]}}',
           f"-p={prompt}"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=AI_TIMEOUT, env=env)
    if r.returncode != 0:
        raise RuntimeError(f"agy exit {r.returncode}: {(r.stderr or r.stdout).strip()[:200]}")
    raw = r.stdout.strip()
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        raise RuntimeError(f"agy returned non-JSON: {raw[:200]}")
    data = json.loads(m.group(0))
    if not isinstance(data, dict):
        raise RuntimeError("agy JSON root must be an object")
    return data


def extract_core_line(core_text: str, section: str) -> str:
    pat = re.compile(rf"^- \*\*{re.escape(section)}\.\*\*\s*(.+)$", re.M)
    m = pat.search(core_text)
    return m.group(1).strip() if m else ""


def patch_core_personal(core_path: Path, section: str, new_body: str) -> bool:
    if not core_path.is_file() or not new_body or not new_body.strip():
        return False
    text = core_path.read_text(encoding="utf-8")
    clean = re.sub(r"\s+", " ", new_body.strip())
    clean = re.sub(rf"^-?\s*\*\*{re.escape(section)}\.\*\*\s*", "", clean)
    pat = re.compile(rf"^(- \*\*{re.escape(section)}\.\*\*)\s*.+$", re.M)
    updated, n = pat.subn(rf"\1 {clean}", text, count=1)
    if n == 0 or updated == text:
        return False
    core_path.write_text(updated, encoding="utf-8")
    return True


def insert_rollup_section(note_path: Path, day: str, bullets: list[str]) -> bool:
    clean_bullets = [re.sub(r"^-\s*", "", b.strip()) for b in bullets if b and b.strip()]
    if not clean_bullets or not note_path.is_file():
        return False
    text = note_path.read_text(encoding="utf-8")
    section = f"## Rollup ({day})\n" + "\n".join(f"- {b}" for b in clean_bullets) + "\n"
    marker = re.search(r"^## Next action\b", text, re.M)
    if marker:
        idx = marker.start()
        prefix = text[:idx].rstrip() + "\n\n"
        updated = prefix + section + "\n" + text[idx:]
    else:
        updated = text.rstrip() + "\n\n" + section
    note_path.write_text(updated, encoding="utf-8")
    return True


def build_domain_prompt(domain: str, note_text: str, core_line: str, entries: list[dict]) -> str:
    tail = note_text[-3500:] if len(note_text) > 3500 else note_text
    entry_lines = []
    for e in entries[-40:]:
        line = f"- {e['date']} [{e['kind']}] {e['title']}"
        if e["result"]:
            line += f" — {e['result'][:300]}"
        entry_lines.append(line)
    return (
        f"{PROMPT}\n\n"
        f"Domain: {domain}\n"
        f"Current core/src/60-personal.md line: {core_line or '(none)'}\n\n"
        f"Current curated note tail:\n{tail}\n\n"
        f"New distillations ({len(entries)} total):\n" + "\n".join(entry_lines) + "\n"
    )


def seed_watermark(root: Path, wm_path: Path) -> int:
    ids = []
    for base in distillation_dirs(root):
        for p in sorted(base.rglob("*.md")):
            item = parse_distillation(p)
            if item:
                ids.append(item["id"])
    unique_ids = set(ids)
    ms_ids = unique_ids if (root / "notes" / "milestones.yaml").is_file() else None
    state = _watermark_state(dt.date.today().isoformat(), unique_ids, ms_ids)
    save_watermark(wm_path, state)
    print(f"brain rollup: watermark seeded at {state['last_date']} ({len(state['seen_ids'])} entries)")
    return 0


def cmd_rollup(a, root: Path, redact, git_fn, compile_path: Path, ai_fn=ask_ai) -> int:
    wm_path = Path(a.state).expanduser() if getattr(a, "state", None) else default_watermark_path()
    if getattr(a, "seed", False):
        return seed_watermark(root, wm_path)
    wm = load_watermark(wm_path)
    since = a.since or wm["last_date"]
    seen = set(wm["seen_ids"]) if not a.since else set()
    domain = a.domain or ""
    grouped = {} if domain == "milestones" else collect_new_entries(root, since=since, seen_ids=seen, only_domain=domain)
    milestones_path = root / "notes" / "milestones.yaml"
    want_milestones = milestones_path.is_file() and domain in ("", "milestones")
    ms_seen = set(wm.get("milestone_seen_ids", [])) if not a.since else set()
    ms_candidates = collect_milestone_candidates(root, since=since, seen_ids=ms_seen) if want_milestones else []
    if not grouped and not ms_candidates:
        print(f"brain rollup: no new personal distillations (since {since or 'beginning'})")
        return 0
    if not a.apply:
        print(f"brain rollup (dry-run, since {since or 'beginning'}):")
        for dom, items in sorted(grouped.items()):
            print(f"  {dom:<11} {len(items):3d} new  -> {DOMAINS[dom][0]}")
            for it in items[-5:]:
                print(f"    {it['date']} [{it['kind']}] {it['title']}")
        if ms_candidates:
            print(f"  {'milestones':<11} {len(ms_candidates):3d} cand -> notes/milestones.yaml")
            for it in ms_candidates[-5:]:
                print(f"    {it['date']} [{it['topic']}/{it['kind']}] {it['title']}")
        print("Re-run with --apply to write updates.")
        return 0

    if ai_fn is ask_ai:  # a stand-in ai_fn needs no agy
        ok, why = ai_ready()
        if not ok:  # the watermark stays put, so the next run picks the same entries up
            print(f"brain rollup: skipped, nothing written: {why}")
            return 0

    today = dt.date.today().isoformat()
    core_path = root / "core" / "src" / "60-personal.md"
    core_text = core_path.read_text(encoding="utf-8") if core_path.is_file() else ""
    touched_notes: list[str] = []
    core_changed = False
    milestones_added = 0
    new_seen = set(wm["seen_ids"])
    track_ms = want_milestones or ("milestone_seen_ids" in wm)
    new_ms_seen = set(wm.get("milestone_seen_ids", []))
    failed = 0

    for dom, items in sorted(grouped.items()):
        rel_note, _, core_section = DOMAINS[dom]
        note_path = root / rel_note
        if not note_path.is_file():
            print(f"  {dom:<11} skipped (missing {rel_note})", file=sys.stderr)
            continue
        prompt = build_domain_prompt(dom, note_path.read_text(encoding="utf-8"),
                                     extract_core_line(core_text, core_section), items)
        try:
            reply = ai_fn(prompt, a.model)
        except Exception as ex:
            print(f"  {dom:<11} ERROR: {ex}", file=sys.stderr)
            failed += 1
            continue
        bullets = [redact(str(b))[0] for b in (reply.get("bullets") or []) if str(b).strip()]
        if bullets and insert_rollup_section(note_path, today, bullets):
            touched_notes.append(rel_note)
            print(f"  {dom:<11} +{len(bullets)} bullets -> {rel_note}")
        else:
            print(f"  {dom:<11} no durable changes ({len(items)} entries reviewed)")
        core_line = reply.get("core_line")
        if isinstance(core_line, str) and core_line.strip():
            safe_line, _ = redact(core_line.strip())
            if patch_core_personal(core_path, core_section, safe_line):
                core_changed = True
                core_text = core_path.read_text(encoding="utf-8")
                print(f"  {dom:<11} updated core/src/60-personal.md ({core_section})")
        new_seen.update(it["id"] for it in items)
        # Per page, so a page that fails later (quota, timeout) never makes the next run repeat this one. The date
        # moves only when every page succeeded: entries older than it are not looked at again.
        save_watermark(wm_path, _watermark_state(wm["last_date"], new_seen, new_ms_seen if track_ms else None))

    if ms_candidates:
        prompt = build_milestone_prompt(milestones_path.read_text(encoding="utf-8"), ms_candidates)
        try:
            reply = ai_fn(prompt, a.model)
        except Exception as ex:
            print(f"  {'milestones':<11} ERROR: {ex}", file=sys.stderr)
            failed += 1
        else:
            promoted = append_milestones_yaml(milestones_path, reply.get("milestones") or [], redact)
            milestones_added = len(promoted)
            if milestones_added:
                print(f"  {'milestones':<11} +{milestones_added} -> notes/milestones.yaml")
            else:
                print(f"  {'milestones':<11} no Tier-1 milestones ({len(ms_candidates)} candidates reviewed)")
            new_ms_seen.update(it["id"] for it in ms_candidates)
            save_watermark(wm_path, _watermark_state(wm["last_date"], new_seen, new_ms_seen))

    if core_changed and compile_path.is_file():
        r = subprocess.run([sys.executable, "-I", str(compile_path), "--root", str(root)],
                           capture_output=True, text=True)
        if r.returncode != 0:
            print(f"brain rollup: compile_core failed: {r.stderr.strip()}", file=sys.stderr)
            return 1

    if failed == 0:
        save_watermark(wm_path, _watermark_state(today, new_seen, new_ms_seen if track_ms else None))

    if a.commit and (touched_notes or core_changed or milestones_added):
        paths = list(touched_notes)
        if core_changed:
            paths += ["core/src/60-personal.md", "core/digest.md"]
        if milestones_added:
            paths.append("notes/milestones.yaml")
        git_fn(root, "add", "--", *paths)
        if git_fn(root, "diff", "--cached", "--quiet", check=False).returncode != 0:
            parts = []
            if touched_notes:
                parts.append(f"{len(touched_notes)} personal note(s)")
            if milestones_added:
                parts.append(f"{milestones_added} milestone(s)")
            if core_changed and not parts:
                parts.append("core personal digest")
            git_fn(root, "commit", "-q", "-m", f"rollup: update {', '.join(parts)} ({today})")
            print("committed")
    return 1 if failed else 0


def add_parser(sub, common) -> None:
    p = sub.add_parser("rollup", parents=[common],
                       help="fold new distillations/ entries into curated notes/personal/*.md and milestones.yaml")
    p.add_argument("--since", default="", help="only include distillations on/after YYYY-MM-DD")
    p.add_argument("--domain", default="", choices=["", "milestones", *sorted(DOMAINS)], help="limit to one domain")
    p.add_argument("--apply", action="store_true", help="write updates (default is dry-run)")
    p.add_argument("--commit", action="store_true", help="git commit updated notes and digest")
    p.add_argument("--seed", action="store_true", help="initialize watermark to current distillations without editing")
    p.add_argument("--model", default=AI_MODEL, help=f"agy model name (default: {AI_MODEL})")
    p.add_argument("--state", default="", help="override watermark json path")
