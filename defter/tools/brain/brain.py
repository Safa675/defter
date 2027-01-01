#!/usr/bin/env python3
"""brain: write path, consolidator, doctor and harness adapters for the second-brain repo.

  brain add          write one entry to inbox/ (append-only, one file per entry)
  brain inbox        list pending / invalid / consolidated entries
  brain consolidate  inbox/ -> notes/log/ (validate, redact, dedupe). The only writer of notes/log/.
  brain doctor       health report; --hook prints a short context block for a SessionStart hook
  brain skills       link the skills listed in skills/ACTIVE into ~/.claude/skills
  brain adapters     install the generated harness files (AGENTS.md, GEMINI.md) as symlinks for Claude Code, Codex,
                     Gemini CLI and Antigravity
  brain selftest     run the built-in tests in a temporary repo
  brain facts        find facts with two values in the notes and correct the wrong one (brain_facts.py)
  brain decisions    pick the few big decisions and check later whether they held (brain_decisions.py)
  brain asset        binary files outside git, each with a text card in notes/files/ (brain_assets.py)

Standard library only, Python 3.8+. Entries pass the extractor's redactor before they are written, so a secret that an
agent pastes into a note never reaches git. The fixed note format is `Date · Context · Decision/Result · Evidence ·
Next action`.
"""
import argparse
import datetime as dt
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

KINDS = ("decision", "fact", "preference", "event", "lesson", "todo")
TOPIC_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
LABEL_RE = re.compile(r"^(Context|Decision/Result|Decision|Result|Evidence|Next action|Next):[ \t]*(.*)$", re.I)
LABELS = {"context": "context", "decision/result": "result", "decision": "result", "result": "result",
          "evidence": "evidence", "next action": "next", "next": "next"}
FM_ORDER = ("kind", "topic", "title", "date", "due", "task", "milestone", "source", "model", "host", "session")
MAX_FIELD = 4000
PENDING_WARN_HOURS = 72
VPS_STALE_HOURS = 36
OK, WARN, FAIL = "OK", "WARN", "FAIL"


# ---------------------------------------------------------------- helpers

TOOLS_DIR = Path(__file__).resolve().parents[1]


def repo_root() -> Path:
    if os.environ.get("BRAIN_REPO"):
        return Path(os.environ["BRAIN_REPO"]).expanduser()
    parent = Path(__file__).resolve().parents[2]
    if (parent / "notes").is_dir() or (parent / "core" / "src").is_dir():
        return parent
    return Path.home() / "brain" / "repo"


def tool_path(root: Path, *parts: str) -> Path:
    for candidate in (TOOLS_DIR.joinpath(*parts), root.joinpath("tools", *parts)):
        if candidate.is_file():
            return candidate
    return TOOLS_DIR.joinpath(*parts)


def host() -> str:
    return re.sub(r"[^a-z0-9-]", "", socket.gethostname().split(".")[0].lower()) or "host"


def detect_source() -> str:
    if os.environ.get("BRAIN_SOURCE"):
        return re.sub(r"[^a-z0-9-]", "", os.environ["BRAIN_SOURCE"].lower()) or "agent"
    if os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude-code"
    if any(k.startswith("CODEX_") for k in os.environ):
        return "codex"
    return "manual"


def load_redactor(root: Path):
    p = tool_path(root, "extract", "brain_extract.py")
    spec = importlib.util.spec_from_file_location("brain_extract", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.redact


def git(root: Path, *args, check=True, timeout=120):
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=timeout)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip() or r.stdout.strip()}")
    return r


def git_identity_args(root: Path, name: str):
    have = git(root, "config", "user.name", check=False).stdout.strip()
    return [] if have else ["-c", f"user.name={name}", "-c", f"user.email={name}@{host()}"]


def slugify(s: str, n=40) -> str:
    fold = str.maketrans({"ç": "c", "ğ": "g", "ı": "i", "ö": "o", "ş": "s", "ü": "u", "İ": "i", "Ç": "c", "Ğ": "g",
                          "Ö": "o", "Ş": "s", "Ü": "u"})
    s = s.translate(fold).lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return (s[:n].strip("-")) or "entry"


def one_line(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


# ---------------------------------------------------------------- entries

class Invalid(Exception):
    pass


def validate(e: dict) -> dict:
    out = {k: (e.get(k) or "").strip() for k in
           ("kind", "topic", "title", "date", "source", "model", "host", "session", "context", "result", "evidence", "next",
            "due", "task")}
    for k in ("kind", "topic", "title", "date", "source", "model", "host", "session", "due", "task"):
        out[k] = one_line(out[k])
    out["model"] = re.sub(r"[^A-Za-z0-9._:/-]", "", out["model"])[:80]
    out["session"] = re.sub(r"[^A-Za-z0-9_-]", "", out["session"])[:40]
    if out["kind"] not in KINDS:
        raise Invalid(f"kind must be one of {', '.join(KINDS)}")
    if not TOPIC_RE.match(out["topic"]):
        raise Invalid("topic must be a slug: a-z 0-9 and '-', up to 40 chars (e.g. bilun, safa, bist-quant)")
    if not 3 <= len(out["title"]) <= 120:
        raise Invalid("title must be 3-120 characters")
    try:
        dt.date.fromisoformat(out["date"])
    except ValueError:
        raise Invalid("date must be YYYY-MM-DD")
    for k, label in (("context", "Context"), ("result", "Decision/Result")):
        if len(out[k]) < 3:
            raise Invalid(f"{label} is required")
    for k in ("context", "result", "evidence", "next"):
        if len(out[k]) > MAX_FIELD:
            raise Invalid(f"{k} longer than {MAX_FIELD} characters; split the entry")
    if out["due"]:
        try:
            out["due"] = " ".join(todo_module().parse_due(out["due"])).strip()
        except ValueError as ex:
            raise Invalid(str(ex))
        out["task"] = (out["task"] or out["title"])[:300]
    else:
        out["task"] = ""
    out["evidence"] = out["evidence"] or "none"
    out["next"] = out["next"] or "none"
    ms = e.get("milestone")
    out["milestone"] = ms if isinstance(ms, bool) else str(ms or "").strip().lower() in ("true", "1", "yes")
    return out


def entry_id(e: dict) -> str:
    norm = " | ".join(re.sub(r"\s+", " ", e[k]).strip().lower()
                      for k in ("kind", "topic", "title", "date", "context", "result"))
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:10]


def render_inbox(e: dict) -> str:
    fm = "\n".join(
        f"{k}: {'true' if isinstance(e[k], bool) else (json.dumps(e[k], ensure_ascii=False) if k in ('title', 'due', 'task') else e[k])}"
        for k in FM_ORDER if e.get(k)
    )
    body = (f"Context: {e['context']}\nDecision/Result: {e['result']}\n"
            f"Evidence: {e['evidence']}\nNext action: {e['next']}\n")
    return f"---\n{fm}\n---\n{body}"


def parse_entry(text: str) -> dict:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise Invalid("missing frontmatter")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        raise Invalid("unterminated frontmatter")
    e = {}
    for ln in lines[1:end]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            v = v.strip()
            if v.startswith('"'):
                try:
                    v = json.loads(v)
                except ValueError:
                    v = v.strip('"')
            e[k.strip().lower()] = v
    cur = None
    for ln in lines[end + 1:]:
        m = LABEL_RE.match(ln)
        if m:
            cur = LABELS[m.group(1).lower()]
            e[cur] = m.group(2)
        elif cur and ln.strip():
            e[cur] += "\n" + ln.strip()
    return validate(e)


def redact_entry(e: dict, redact) -> int:
    total = 0
    for k in ("title", "task", "context", "result", "evidence", "next"):
        clean, n = redact(e[k])
        e[k] = clean
        total += n
    return total


def log_path(e: dict) -> Path:
    return Path("distillations") / e["date"][:4] / f"{e['date']}-{e['topic']}-{slugify(e['title'])}-{entry_id(e)[:6]}.md"


def render_log(e: dict) -> str:
    fm = ["---", "type: note", f"title: {json.dumps(e['title'], ensure_ascii=False)}", f"kind: {e['kind']}", f"topic: {e['topic']}",
          f"date: {e['date']}"]
    if e.get("due"):
        fm += [f"due: {json.dumps(e['due'])}", f"task: {json.dumps(e['task'], ensure_ascii=False)}"]
    if e.get("milestone"):
        fm.append("milestone: true")
    fm.append(f"source: {e['source'] or 'manual'}")
    if e.get("model"):
        fm.append(f"model: {e['model']}")
    fm.append(f"host: {e['host'] or 'unknown'}")
    if e.get("session"):
        fm.append(f"session: {e['session']}")
    fm += [f"id: {entry_id(e)}", "---", ""]
    body = [f"# {e['title']}", "",
            f"- **Date:** {e['date']} · **Topic:** {e['topic']} · **Kind:** {e['kind']}",
            f"- **Context:** {e['context']}", f"- **Decision/Result:** {e['result']}",
            f"- **Evidence:** {e['evidence']}", f"- **Next action:** {e['next']}", ""]
    return "\n".join(fm + body)


def pending_files(root: Path):
    d = root / "inbox"
    if not d.is_dir():
        return []
    return sorted(p for p in d.glob("*.md") if p.name.lower() != "readme.md")


def existing_ids(root: Path) -> set:
    ids = set()
    for base in (root / "distillations", root / "notes" / "log"):
        if base.is_dir():
            for p in base.rglob("*.md"):
                try:
                    head = p.read_text(encoding="utf-8")[:600]
                except OSError:
                    continue
                m = re.search(r"^id:\s*([0-9a-f]{10})\s*$", head, re.M)
                if m:
                    ids.add(m.group(1))
    return ids


# ---------------------------------------------------------------- add

def seal(text: str, path: Path, recipients: Path) -> None:
    """Encrypt text with age to the recipients file (the laptop's public key) and write it to path, atomically.
    Whoever holds only the public key can write such files but never read them back."""
    age = shutil.which("age")
    if not age:
        raise RuntimeError("age is not installed")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    r = subprocess.run([age, "-R", str(recipients), "-o", str(tmp)], input=text.encode("utf-8"), capture_output=True,
                       timeout=60)
    if r.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"age failed: {r.stderr.decode(errors='replace').strip()[:200]}")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def cmd_add(a, root: Path) -> int:
    e = {"kind": a.kind, "topic": a.topic, "title": a.title, "date": a.date or dt.date.today().isoformat(),
         "milestone": bool(getattr(a, "milestone", False)),
         "source": a.source or detect_source(), "model": getattr(a, "model", None) or "", "host": host(),
         "session": a.session or "", "context": a.context, "result": a.result,
         "evidence": a.evidence or "", "next": a.next or "", "due": getattr(a, "due", None) or "",
         "task": getattr(a, "task", None) or ""}
    try:
        e = validate(e)
    except Invalid as ex:
        print(f"brain add: {ex}", file=sys.stderr)
        return 2
    n = redact_entry(e, load_redactor(root))
    eid = entry_id(e)
    seal_to = os.environ.get("BRAIN_SEAL_TO")
    if seal_to:  # a machine without the notes repo: lock the entry for the laptop, which files it when it collects
        drop = Path(os.environ.get("BRAIN_SEAL_DIR") or "~/memory/drop/inbox").expanduser()
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        path = drop / f"{stamp}-{e['host']}-{slugify(e['source'], 20)}-{eid[:6]}.md.age"
        try:
            seal(render_inbox(e), path, Path(seal_to).expanduser())
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as ex:
            print(f"brain add: could not seal the entry: {ex}", file=sys.stderr)
            return 1
        print(f"brain add: sealed {path.name} (id {eid}) for the laptop; it is filed into distillations/ when the laptop next "
              "collects (hourly while it is on)")
        if n:
            print(f"brain add: WARNING {n} secret-shaped string(s) were redacted. Never put credentials in the brain.",
                  file=sys.stderr)
        return 0
    if eid in existing_ids(root):
        print(f"brain add: already consolidated (id {eid}); nothing written")
        return 0
    inbox = root / "inbox"
    inbox.mkdir(exist_ok=True)
    for p in pending_files(root):
        try:
            if entry_id(parse_entry(p.read_text(encoding="utf-8"))) == eid:
                print(f"brain add: identical entry already pending ({p.name}); nothing written")
                return 0
        except (Invalid, OSError):
            continue
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = inbox / f"{stamp}-{e['host']}-{slugify(e['source'], 20)}-{eid[:6]}.md"
    with open(path, "x", encoding="utf-8") as f:
        f.write(render_inbox(e))
    print(f"brain add: wrote {path.relative_to(root)} (id {eid}); filed into distillations/ by the next Defter refresh on the VPS (04:15 or 14:30)")
    if n:
        print(f"brain add: WARNING {n} secret-shaped string(s) were redacted. Never put credentials in the brain.",
              file=sys.stderr)
    return 0


# ---------------------------------------------------------------- inbox

def cmd_inbox(a, root: Path) -> int:
    pend, bad = [], []
    for p in pending_files(root):
        try:
            e = parse_entry(p.read_text(encoding="utf-8"))
            pend.append((p, e))
        except (Invalid, OSError) as ex:
            bad.append((p, str(ex)))
    done = sorted((root / "inbox" / "_done").rglob("*.md")) if (root / "inbox" / "_done").is_dir() else []
    print(f"pending {len(pend)} · invalid {len(bad)} · consolidated {len(done)}")
    for p, e in pend:
        print(f"  {e['date']} {e['topic']:<12} {e['kind']:<10} {e['title']}")
    for p, why in bad:
        print(f"  INVALID {p.name}: {why}")
    return 0


# ---------------------------------------------------------------- consolidate

def publish(root: Path, remote: str, branch: str = "main") -> bool:
    for _ in range(3):
        if git(root, "push", "-q", remote, f"HEAD:{branch}", check=False, timeout=180).returncode == 0:
            return True
        r = git(root, "pull", "-q", "--rebase", remote, branch, check=False, timeout=180)
        if r.returncode != 0:
            git(root, "rebase", "--abort", check=False)
            return False
    return False


def cmd_consolidate(a, root: Path) -> int:
    lockdir = root / ".git" if (root / ".git").is_dir() else root
    lock = open(lockdir / "brain-consolidate.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("brain consolidate: another run holds the lock; skipping")
        return 0
    redact = load_redactor(root)
    seen = existing_ids(root)
    wrote = dup = 0
    invalid = []
    todo, waiting = todo_module(), lockdir / "brain-todo-waiting.json"
    dated = todo.load_waiting(waiting)
    for p in pending_files(root):
        try:
            e = parse_entry(p.read_text(encoding="utf-8"))
        except (Invalid, OSError) as ex:
            invalid.append((p.name, str(ex)))
            continue
        redact_entry(e, redact)
        eid = entry_id(e)
        if eid in seen:
            dup += 1
            status = "duplicate"
        else:
            target = root / log_path(e)
            if not a.dry_run:
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(".tmp")
                tmp.write_text(render_log(e), encoding="utf-8")
                os.replace(tmp, target)
            seen.add(eid)
            wrote += 1
            if e["due"]:
                dated.append({"id": eid, "due": e["due"], "task": e["task"], "topic": e["topic"]})
            status = f"-> {log_path(e)}"
        if not a.dry_run:
            dest = root / "inbox" / "_done" / e["date"][:7]
            dest.mkdir(parents=True, exist_ok=True)
            os.replace(p, dest / p.name)
        print(f"  {p.name}: {status}")
    print(f"consolidated {wrote} · duplicates {dup} · invalid left in inbox {len(invalid)}")
    for name, why in invalid:
        print(f"  INVALID {name}: {why}")
    if a.dry_run:
        return 0
    if not (a.commit or a.push):
        for line in todo.write(root, dated):
            print(f"  todo: {line}")
        todo.save_waiting(waiting, [])
        return 0
    todo.save_waiting(waiting, dated)  # until they are on the list, so a failed push loses none
    ident = git_identity_args(root, "brain-consolidator")
    if wrote + dup:
        git(root, "add", "-A", "inbox", "distillations")
        if git(root, "diff", "--cached", "--quiet", check=False).returncode != 0:
            git(root, *ident, "commit", "-q", "-m", f"consolidate: {wrote} entries ({dup} duplicates)")
            print("committed")
        if a.push:
            ok = publish(root, a.remote)
            print("pushed" if ok else "WARN: push failed (will retry on the next run)")
            if not ok:
                return 1
    if dated:
        ok, lines = todo.ship(root, dated, git, ident, push=a.push, remote=a.remote)
        for line in lines:
            print(f"  todo: {line}")
        if not ok:
            print("WARN: dated todos not added yet (will retry on the next run)")
            return 1
        todo.save_waiting(waiting, [])
    return 0


# ---------------------------------------------------------------- doctor

def run_compile_check(root: Path):
    r = subprocess.run([sys.executable, "-I", str(tool_path(root, "compile", "compile_core.py")), "--check",
                        "--root", str(root)], capture_output=True, text=True)
    return r.returncode == 0, (r.stdout + r.stderr).strip().splitlines()[-1:] or [""]


def age_h(ts: float) -> float:
    return (dt.datetime.now().timestamp() - ts) / 3600.0


def human_age(h: float) -> str:
    return f"{int(h * 60)}m" if h < 1 else (f"{h:.0f}h" if h < 48 else f"{h / 24:.0f}d")


def adapter_targets(root: Path):
    home = Path.home()
    digest = root / "core" / "digest.md"
    return [("claude-code", home / ".claude" / "CLAUDE.md", digest),
            ("codex", home / ".codex" / "AGENTS.md", digest),
            ("gemini-cli", home / ".gemini" / "GEMINI.md", digest),
            ("antigravity", home / ".gemini" / "config" / "GEMINI.md", digest)]


def adapter_state(target: Path, source: Path) -> str:
    if target.is_symlink():
        return "ok" if target.resolve() == source.resolve() else "foreign-link"
    if not target.exists():
        return "missing"
    return "empty" if target.stat().st_size == 0 else "foreign"


# Read-only MCP servers on the VPS, by name: the remote command, where "{harness}" becomes the caller's label.
# gbrain was retired on 2026-11-17 (ops/gbrain/README.md); Defter is the only one.
MCP_SERVERS = (
    ("defter", ["/root/defter-ops/serve.sh", "{harness}"]),  # ops/defter: read-only tools only; labels its query log
)


def mcp_argv(remote=("/root/defter-ops/serve.sh", "{harness}"), harness=""):
    """ssh command that starts a read-only MCP server on the VPS."""
    return ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=30",
            "-p", os.environ.get("BRAIN_VPS_PORT", "8443"), os.environ.get("BRAIN_VPS", "root@100.99.13.9"),
            *(part.replace("{harness}", harness) for part in remote)]


def backup_file(path: Path) -> Path:
    d = Path.home() / ".cache" / "brain" / "backups"      # configs can hold secrets: 0700 dir, 0600 copies
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    dst = d / f"{path.name}.{dt.datetime.now():%Y%m%d-%H%M%S}"
    shutil.copy2(path, dst)
    os.chmod(dst, 0o600)
    return dst


def strip_jsonc(text: str) -> str:
    out, i, n, in_s, esc = [], 0, len(text), False, False
    while i < n:
        c = text[i]
        if in_s:
            out.append(c)
            esc = (not esc) and c == "\\"
            if c == '"' and not esc:
                in_s = False
            if c != "\\":
                esc = False
        elif c == '"':
            in_s = True
            out.append(c)
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
            continue
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        else:
            out.append(c)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def mcp_claude(install: bool, name: str, argv: list) -> str:
    """Claude Code: user-scope servers in ~/.claude.json, added with its own CLI (never by rewriting the file)."""
    cfg = Path.home() / ".claude.json"
    if not cfg.exists():
        return "n/a"
    try:
        d = json.loads(cfg.read_text(encoding="utf-8"))
    except ValueError:
        return "FAILED: ~/.claude.json is not valid JSON; left untouched"
    if name in (d.get("mcpServers") or {}):
        return "ok"
    if not install:
        return "missing"
    claude = shutil.which("claude") or str(Path.home() / ".local" / "bin" / "claude")
    bak = backup_file(cfg)
    # No restore on failure: a running Claude Code keeps writing this file, and a copy-back would lose its changes.
    r = subprocess.run([claude, "mcp", "add", "-s", "user", name, "--", *argv], capture_output=True, text=True,
                       timeout=60)
    if r.returncode != 0:
        return f"FAILED ({r.stderr.strip()[:80]}); backup {bak.name}"
    return f"added (backup {bak.name})"


def mcp_codex(install: bool, name: str, argv: list) -> str:
    cfg = Path.home() / ".codex" / "config.toml"
    if not cfg.exists():
        return "n/a"
    if re.search(rf"^\[mcp_servers\.{re.escape(name)}\]", cfg.read_text(encoding="utf-8"), re.M):
        return "ok"
    if not install:
        return "missing"
    codex = shutil.which("codex") or str(Path.home() / ".local" / "bin" / "codex")
    bak = backup_file(cfg)
    r = subprocess.run([codex, "mcp", "add", name, "--", *argv], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        shutil.copy2(bak, cfg)
        return f"FAILED ({r.stderr.strip()[:80]}); config restored"
    return f"added (backup {bak.name})"


def mcp_antigravity(install: bool, name: str, argv: list) -> str:
    cfg = Path.home() / ".gemini" / "config" / "mcp_config.json"
    if not (Path.home() / ".gemini").is_dir():
        return "n/a"
    txt = cfg.read_text(encoding="utf-8") if cfg.exists() else ""
    try:
        d = json.loads(txt) if txt.strip() else {}
    except ValueError:
        return "FAILED: existing mcp_config.json is not valid JSON; left untouched"
    if name in (d.get("mcpServers") or {}):
        return "ok"
    if not install:
        return "missing"
    bak = backup_file(cfg) if txt.strip() else None
    d.setdefault("mcpServers", {})[name] = {"command": argv[0], "args": argv[1:]}
    cfg.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, cfg)
    return "added" + (f" (backup {bak.name})" if bak else "")


MCP_WIRING = (("claude-code", mcp_claude), ("codex", mcp_codex), ("antigravity", mcp_antigravity))


def mcp_states(install: bool):
    """(server, harness, state) for every read-only VPS server in every harness."""
    return [(server, harness, fn(install, server, mcp_argv(remote, harness)))
            for server, remote in MCP_SERVERS for harness, fn in MCP_WIRING]


def active_skills(root: Path):
    f = root / "skills" / "ACTIVE"
    if not f.exists():
        return []
    return [ln.strip() for ln in f.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]


def skills_dir() -> Path:
    return Path(os.environ.get("BRAIN_SKILLS_DIR") or Path.home() / ".claude" / "skills")


def vps_cache_path() -> Path:
    return Path(os.environ.get("BRAIN_CACHE") or Path.home() / ".cache" / "brain") / "vps-status.json"


def doctor_checks(root: Path):
    c = []

    def add(area, level, detail, fix=""):
        c.append({"area": area, "level": level, "detail": detail, "fix": fix})

    ok, last = run_compile_check(root)
    add("digest", OK if ok else WARN, "fresh" if ok else "core/digest.md is stale vs core/src",
        "" if ok else "python3 tools/compile/compile_core.py")

    # repo
    tracked = [ln for ln in git(root, "status", "--porcelain", "--untracked-files=no", check=False).stdout.splitlines()]
    if tracked:
        add("repo", WARN, f"{len(tracked)} uncommitted tracked change(s)", "commit or stash; brain-sync stashes it for the rebase and puts it back")
    remotes = git(root, "remote", check=False).stdout.split()
    laptop = "hub" in remotes          # the VPS clone has only `origin` (the hub itself)
    synced = []
    for rn in ("hub", "origin"):
        if rn not in remotes:
            continue
        if git(root, "rev-parse", "--verify", "-q", f"{rn}/main", check=False).returncode != 0:
            continue
        lr = git(root, "rev-list", "--left-right", "--count", f"HEAD...{rn}/main", check=False).stdout.split()
        ahead, behind = (int(lr[0]), int(lr[1])) if len(lr) == 2 else (0, 0)
        if ahead or behind:
            add("repo", WARN, f"{rn}: {ahead} ahead, {behind} behind", "ops/laptop/brain-sync.sh")
        else:
            synced.append(rn)
    if synced and not tracked:
        add("repo", OK, "in sync with " + ", ".join(synced))
    fh = root / ".git" / "FETCH_HEAD"
    if laptop and fh.exists() and age_h(fh.stat().st_mtime) > 24:
        add("repo", WARN, f"last fetch {human_age(age_h(fh.stat().st_mtime))} ago", "brain-sync timer not running?")

    # inbox
    pend, bad = [], 0
    for p in pending_files(root):
        try:
            pend.append((p, parse_entry(p.read_text(encoding="utf-8"))))
        except (Invalid, OSError):
            bad += 1
    if bad:
        add("inbox", FAIL, f"{bad} invalid entr{'y' if bad == 1 else 'ies'} stuck in inbox/", "brain inbox")
    if pend:
        oldest = min(p.stat().st_mtime for p, _ in pend)
        lvl = WARN if age_h(oldest) > PENDING_WARN_HOURS else OK
        add("inbox", lvl, f"{len(pend)} pending, oldest {human_age(age_h(oldest))}",
            "consolidator runs in the VPS nightly job" if lvl == WARN else "")
    elif not bad:
        add("inbox", OK, "0 pending")

    # archive
    arch = Path(os.environ.get("BRAIN_ARCHIVE") or Path.home() / "brain" / "archive")
    if (arch / ".git").is_dir():
        dirty = git(arch, "status", "--porcelain", check=False).stdout.splitlines()
        lr = git(arch, "rev-list", "--left-right", "--count", "HEAD...origin/main", check=False).stdout.split()
        ahead, behind = (int(lr[0]), int(lr[1])) if len(lr) == 2 else (0, 0)
        ts = git(arch, "log", "-1", "--format=%ct", check=False).stdout.strip()
        age = age_h(float(ts)) if ts else 9999
        if dirty or ahead:
            add("archive", WARN, f"{len(dirty)} uncommitted, {ahead} unpushed", "ops/laptop/extract-and-push.sh")
        elif age > 72:
            add("archive", WARN, f"last extraction commit {human_age(age)} ago", "extractor timer not running?")
        else:
            add("archive", OK, f"synced, last commit {human_age(age)} ago")

    # timers (laptop only)
    if laptop and shutil.which("systemctl") and os.environ.get("XDG_RUNTIME_DIR"):
        bad_t = []
        for t in ("brain-extract.timer", "brain-sync.timer", "brain-distill.timer"):
            r = subprocess.run(["systemctl", "--user", "is-active", t], capture_output=True, text=True)
            if r.stdout.strip() not in ("active",) and "not-found" not in r.stdout + r.stderr \
                    and "Failed to connect" not in r.stderr and r.returncode not in (4,):
                bad_t.append(t)
        if bad_t:
            add("timers", WARN, "inactive: " + ", ".join(bad_t), "systemctl --user enable --now <timer>")

    # vps status cache
    cache = vps_cache_path()
    if laptop:
        if not cache.exists():
            add("vps", WARN, "no cached VPS status yet", "ops/laptop/brain-sync.sh")
        else:
            try:
                d = json.loads(cache.read_text(encoding="utf-8"))
                jobs = d.get("jobs", {})
                fetched = dt.datetime.fromisoformat(d["fetched"]).timestamp()
                if age_h(fetched) > 6:
                    add("vps", WARN, f"status cache is {human_age(age_h(fetched))} old", "brain-sync timer not running?")
                f = jobs.get("defter-refresh")  # ops/defter: refresh at 04:15 and 14:30, so 15 h covers the longest gap
                if not f:
                    add("defter", WARN, "defter-refresh status unreadable on the VPS",
                        "ssh root@vps cat /root/defter/data/private/status/defter-refresh.json")
                else:
                    fin = dt.datetime.fromisoformat(f["finished"])
                    stale = age_h(fin.timestamp()) > 15
                    filing = f.get("consolidate", "ok") == "failed"  # inbox -> notes/log/, run by this job since 2026-11-17
                    detail = f"refresh {f.get('result')} {fin:%m-%d %H:%M}" + (
                        f" (exit {f.get('exit')})" if f.get("result") != "ok" else "") + (
                        " — inbox filing failed" if filing else "") + (
                        f" — last run {human_age(age_h(fin.timestamp()))} ago" if stale else "")
                    bad = stale or filing or f.get("result") != "ok"
                    add("defter", WARN if bad else OK, detail, "journalctl -u defter-refresh -n 50" if bad else "")
                f = jobs.get("defter-site-sync")  # ops/defter/site-sync.sh: phone edits to the hub, the hub to the phone
                if f and f.get("result") != "ok":
                    add("phone", WARN, f"notes copy on the VPS not syncing since {f.get('finished', '?')[:16]}: "
                        f"{f.get('result')}", "ssh root@vps /root/defter-ops/site-sync.sh")
            except (ValueError, KeyError, OSError) as ex:
                add("vps", WARN, f"status cache unreadable ({ex.__class__.__name__})", "ops/laptop/brain-sync.sh")

    # adapters: anything but the link to the generated file is "not wired" (a hand-made stub will not follow the digest)
    states = [(n, adapter_state(t, s)) for n, t, s in adapter_targets(root) if s.exists() and t.parent.is_dir()]
    miss = [n for n, st in states if st != "ok"]
    miss += [f"{harness} {server} mcp" for server, harness, st in mcp_states(False) if st == "missing"]
    if laptop and (root / "core" / "digest.md").is_file():
        fix = "brain adapters --install" + (" --force" if any(st == "foreign" for _, st in states) else "")
        add("adapters", WARN if miss else OK, ("not wired: " + ", ".join(miss)) if miss else "wired",
            fix if miss else "")

    # skills
    want = active_skills(root)
    if laptop and want:
        sd = skills_dir()
        missing = [w for w in want if not (sd / Path(w).name).exists()]
        add("skills", WARN if missing else OK,
            (f"{len(missing)} of {len(want)} active skills not linked") if missing else f"{len(want)} active",
            "brain skills sync" if missing else "")
    return c


def cmd_doctor(a, root: Path) -> int:
    checks = doctor_checks(root)
    worst = FAIL if any(c["level"] == FAIL for c in checks) else (WARN if any(c["level"] == WARN for c in checks) else OK)
    if a.json:
        print(json.dumps({"status": worst, "checks": checks}, ensure_ascii=False, indent=1))
        return 0 if worst == OK else 1
    pend = []
    for p in pending_files(root):
        try:
            pend.append(parse_entry(p.read_text(encoding="utf-8")))
        except (Invalid, OSError):
            pass
    if a.hook:
        if worst == OK:
            line = " · ".join(f"{c['area']} {c['detail']}" for c in checks
                              if c["area"] in ("digest", "repo", "inbox", "vps", "archive", "skills"))
            print(f"brain: ok — {line}")
        else:
            bad = [c for c in checks if c["level"] != OK]
            print(f"brain doctor: {len(bad)} issue(s)")
            for c in bad:
                print(f"- [{c['level']}] {c['area']}: {c['detail']}" + (f" → {c['fix']}" if c["fix"] else ""))
        for e in pend[:5]:
            print(f"- pending in inbox: {e['date']} {e['topic']} · {e['title']}")
        if len(pend) > 5:
            print(f"- … and {len(pend) - 5} more pending")
        return 0
    for c in checks:
        print(f"{c['level']:<4} {c['area']:<9} {c['detail']}" + (f"   → {c['fix']}" if c["fix"] else ""))
    return 0 if worst == OK else 1


def cmd_vps_cache(a, root: Path) -> int:
    """Fetch the nightly status records from the VPS into the cache that `doctor` reads (no network in doctor)."""
    target = os.environ.get("BRAIN_VPS", "root@100.99.13.9")
    port = os.environ.get("BRAIN_VPS_PORT", "8443")
    cmd = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-p", port, target,
           ("for job in defter-refresh defter-site-sync; do printf '%s\\t' $job; "
            "tr -d '\\n' < /root/defter/data/private/status/$job.json 2>/dev/null || printf '{}'; echo; done")]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        print("vps-cache: ssh timed out", file=sys.stderr)
        return 1
    if r.returncode != 0:
        print(f"vps-cache: ssh failed ({r.returncode})", file=sys.stderr)
        return 1
    jobs = {}
    for ln in r.stdout.splitlines():
        if "\t" in ln:
            name, js = ln.split("\t", 1)
            try:
                d = json.loads(js)
                if d:
                    jobs[name] = d
            except ValueError:
                pass
    p = vps_cache_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"fetched": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "jobs": jobs}))
    os.replace(tmp, p)
    return 0


# ---------------------------------------------------------------- skills + adapters

def link(target: Path, source: Path, force=False) -> str:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        if target.resolve() == source.resolve():
            return "ok"
        target.unlink()
    elif target.exists():
        if target.is_file() and target.stat().st_size == 0:
            target.unlink()
        elif force:
            bak = target.with_name(target.name + f".bak-{dt.date.today():%Y%m%d}")
            target.rename(bak)
        else:
            return "skipped (exists with other content; --force backs it up)"
    target.symlink_to(source)
    return "linked"


def cmd_skills(a, root: Path) -> int:
    sd = skills_dir()
    want = active_skills(root)
    names = [Path(w).name for w in want]
    if len(set(names)) != len(names):
        print("brain skills: duplicate skill names in skills/ACTIVE", file=sys.stderr)
        return 2
    if a.action == "list":
        for w in want:
            st = "linked" if (sd / Path(w).name).is_symlink() else "NOT linked"
            print(f"{st:<11} {w}")
        print(f"{len(want)} active; the rest of skills/INDEX.md stays on disk, off the always-loaded list")
        return 0
    rc = 0
    for w in want:
        src = root / "skills" / w
        if not (src / "SKILL.md").is_file():
            print(f"MISSING     {w}")
            rc = 1
            continue
        print(f"{link(sd / Path(w).name, src):<11} {w}")
    # drop links we own that are no longer active
    if sd.is_dir():
        for p in sd.iterdir():
            if p.is_symlink() and str(p.resolve()).startswith(str(root / "skills")) and p.name not in names:
                p.unlink()
                print(f"removed     {p.name}")
    return rc


def cmd_adapters(a, root: Path) -> int:
    rc = 0
    print("instructions (always-on digest):")
    for name, target, source in adapter_targets(root):
        if not source.exists():
            print(f"  {name:<12} source missing: {source} (run tools/compile/compile_core.py)")
            rc = 1
            continue
        if a.install:
            print(f"  {name:<12} {link(target, source, force=a.force)}  {target}")
        else:
            print(f"  {name:<12} {adapter_state(target, source):<12} {target}")
    print("recall tier (read-only MCP servers on the VPS):")
    for server, harness, st in mcp_states(a.install):
        print(f"  {harness:<12} {server:<7} {st}")
        if st.startswith(("FAILED", "manual")):
            rc = 1
    return rc


# ---------------------------------------------------------------- selftest

def cmd_selftest(a, root: Path) -> int:
    real = repo_root()
    ok = 0

    def check(cond, label):
        nonlocal ok
        if not cond:
            raise AssertionError(label)
        ok += 1

    with tempfile.TemporaryDirectory() as td:
        t = Path(td) / "repo"
        (t / "tools" / "extract").mkdir(parents=True)
        shutil.copy(tool_path(real, "extract", "brain_extract.py"), t / "tools" / "extract" / "brain_extract.py")
        (t / "tools" / "compile").mkdir(parents=True)
        shutil.copy(tool_path(real, "compile", "compile_core.py"), t / "tools" / "compile" / "compile_core.py")
        subprocess.run(["git", "init", "-q", "-b", "main", str(t)], check=True)
        ns = argparse.Namespace
        base = dict(kind="decision", topic="bilun", title="Gate Aliyun plan on a quota probe", date="2026-10-13",
                    source="claude-code", model="claude-opus-5-5", session="", context="Plan renewal was due.", result="Renew only after a probe.",
                    evidence="session 8feea9c6, commit 6e43bd1a2b3c4d5e", next="")
        check(cmd_add(ns(**base), t) == 0, "add ok")
        check(len(pending_files(t)) == 1, "one pending")
        check(cmd_add(ns(**base), t) == 0 and len(pending_files(t)) == 1, "identical pending entry is not written twice")
        check("commit 6e43bd1a2b3c4d5e" in pending_files(t)[0].read_text(), "commit hashes survive redaction")
        secret = dict(base, title="Secret probe entry", result="key is sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789ABCD end")
        cmd_add(ns(**secret), t)
        txt = "\n".join(p.read_text() for p in pending_files(t))
        check("sk-ant-api03-abcdefghijklmnopqrstuvwxyz" not in txt, "secret never reaches the inbox")
        check(cmd_add(ns(**dict(base, kind="rumor")), t) == 2, "bad kind rejected")
        check(cmd_add(ns(**dict(base, topic="Bad Topic")), t) == 2, "bad topic rejected")
        (t / "inbox" / "20261013T000000Z-hand-written-000000.md").write_text("no frontmatter here\n")
        check(main(["consolidate", "--repo", str(t), "--dry-run"]) == 0, "--repo after the subcommand parses")
        check(main(["--repo", str(t), "inbox"]) == 0, "--repo before the subcommand parses")
        r = cmd_consolidate(ns(dry_run=False, commit=False, push=False, remote="origin"), t)
        logs = sorted((t / "distillations").rglob("*.md"))
        check(r == 0 and len(logs) == 2, "two entries consolidated")
        check(len(pending_files(t)) == 1, "invalid entry stays in inbox")
        check("Gate Aliyun plan" in logs[0].read_text() + logs[1].read_text(), "log has the title")
        check(any(re.search(r"^model: claude-opus-5-5$", p.read_text(), re.M) for p in logs), "log preserves responder model")
        check(all(re.search(r"^id: [0-9a-f]{10}$", p.read_text(), re.M) for p in logs), "log files carry ids")
        check(any("2026-10-13-bilun-gate-aliyun-plan-on-a-quota-probe-" in p.name for p in logs), "slugged file name")
        # idempotent + dedupe across a fresh inbox file
        cmd_consolidate(ns(dry_run=False, commit=False, push=False, remote="origin"), t)
        check(len(list((t / "distillations").rglob("*.md"))) == 2, "re-run is a no-op")
        check(cmd_add(ns(**base), t) == 0, "re-add of consolidated entry is a no-op")
        check(len(pending_files(t)) == 1, "nothing new pending after re-add")
        check(slugify("Çok önemli İş şüphesi") == "cok-onemli-is-suphesi", "turkish fold")
        # doctor runs
        os.environ["BRAIN_ARCHIVE"] = str(Path(td) / "no-archive")
        checks = doctor_checks(t)
        check(any(c["area"] == "inbox" and c["level"] == FAIL for c in checks), "doctor flags the invalid entry")
        # adapters: Claude Code is a target like the others; a hand-made stub is reported and --force replaces it
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = str(Path(td) / "home")
        try:
            check(adapter_targets(t)[0][0] == "claude-code", "claude-code is an adapter target")
            src = t / "core" / "digest.md"
            src.parent.mkdir(parents=True, exist_ok=True)
            src.write_text("digest\n", encoding="utf-8")
            cc = Path(td) / "home" / ".claude" / "CLAUDE.md"
            cc.parent.mkdir(parents=True)
            check(adapter_state(cc, src) == "missing", "an unwired target is missing")
            cc.write_text("@~/second-brain/core/digest.md\n", encoding="utf-8")
            check(adapter_state(cc, src) == "foreign", "a hand-made stub is foreign")
            check(link(cc, src).startswith("skipped"), "link does not replace a stub without --force")
            check(link(cc, src, force=True) == "linked" and adapter_state(cc, src) == "ok", "--force links it")
            check(any(p.name.startswith("CLAUDE.md.bak-") for p in cc.parent.iterdir()), "the stub is kept as .bak")
            # MCP wiring: every server gets its own entry; defter's command carries the harness label
            (Path(td) / "home" / ".gemini").mkdir()
            states = {(s, h): st for s, h, st in mcp_states(True) if h == "antigravity"}
            check(len(states) == 1 and all(st.startswith("added") for st in states.values()),
                  "antigravity gets defter")
            servers = json.loads((Path(td) / "home" / ".gemini" / "config" / "mcp_config.json").read_text())["mcpServers"]
            check(servers["defter"]["args"][-2:] == ["/root/defter-ops/serve.sh", "antigravity"]
                  and "gbrain" not in servers, "defter is labelled; retired gbrain is not wired")
            check({st for s, h, st in mcp_states(False) if h == "antigravity"} == {"ok"}, "re-run is a no-op")
            (Path(td) / "home" / ".claude.json").write_text(json.dumps({"mcpServers": {"defter": {}}}))
            check(mcp_claude(False, "defter", []) == "ok" and mcp_claude(False, "other", []) == "missing",
                  "claude-code wiring reads ~/.claude.json")
        finally:
            if old_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = old_home
    if shutil.which("age") and shutil.which("age-keygen"):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            key = subprocess.run(["age-keygen"], capture_output=True, text=True, check=True).stdout
            (t / "id").write_text(key)
            pub = subprocess.run(["age-keygen", "-y", str(t / "id")], capture_output=True, text=True, check=True).stdout
            (t / "pub").write_text(pub)
            env_before = {k: os.environ.get(k) for k in ("BRAIN_SEAL_TO", "BRAIN_SEAL_DIR")}
            os.environ.update(BRAIN_SEAL_TO=str(t / "pub"), BRAIN_SEAL_DIR=str(t / "drop"))
            pending_before = len(pending_files(root))
            try:
                rc = main(["--repo", str(root), "add", "--kind", "fact", "--topic", "test", "--title",
                           "Sealed entry test", "--context", "selftest of sealed add", "--result", "sealed"])
            finally:
                for k, v in env_before.items():
                    os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
            sealed = list((t / "drop").glob("*.md.age"))
            check(rc == 0 and len(sealed) == 1 and b"Sealed entry test" not in sealed[0].read_bytes(),
                  "sealed add writes one unreadable file")
            opened = subprocess.run(["age", "-d", "-i", str(t / "id"), str(sealed[0])], capture_output=True, text=True)
            check("Sealed entry test" in opened.stdout and parse_entry(opened.stdout)["title"] == "Sealed entry test",
                  "the laptop key opens it into a valid inbox entry")
            check(len(pending_files(root)) == pending_before, "nothing readable is written to the inbox")
    with tempfile.TemporaryDirectory() as td:
        ok += assets_module().selftest(Path(td))
    print(f"selftest ok ({ok} checks)")
    return 0


# ---------------------------------------------------------------- assets

def assets_module():
    sys.path.insert(0, str(Path(__file__).resolve().parent))   # also under python -I, which drops the script's folder
    import brain_assets
    return brain_assets


def cmd_asset(a, root: Path) -> int:
    redact = load_redactor(root)
    return assets_module().run(a, root, lambda s: redact(s)[0])


def rollup_module():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import brain_rollup
    return brain_rollup


def cmd_rollup(a, root: Path) -> int:
    redact = load_redactor(root)
    return rollup_module().cmd_rollup(a, root, redact, git, tool_path(root, "compile", "compile_core.py"))


def facts_module():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import brain_facts
    return brain_facts


def cmd_facts(a, root: Path) -> int:
    return facts_module().cmd_facts(a, root, load_redactor(root), tool_path(root, "compile", "compile_core.py"))


def decisions_module():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import brain_decisions
    return brain_decisions


def todo_module():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import brain_todo
    return brain_todo


def cmd_decisions(a, root: Path) -> int:
    return decisions_module().cmd_decisions(a, root, load_redactor(root))


# ---------------------------------------------------------------- main

def main(argv=None) -> int:
    common = argparse.ArgumentParser(add_help=False)   # --repo is accepted before or after the subcommand
    common.add_argument("--repo", default=argparse.SUPPRESS,
                        help="repo root (default: BRAIN_REPO or the repo this script lives in)")
    ap = argparse.ArgumentParser(prog="brain", description=__doc__.split("\n")[0], parents=[common])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("add", parents=[common], help="write an entry to inbox/")
    p.add_argument("--kind", required=True, choices=KINDS)
    p.add_argument("--topic", required=True, help="slug, e.g. bilun, safa, bist-quant")
    p.add_argument("--title", required=True)
    p.add_argument("--context", required=True, help="what was going on; one or two sentences")
    p.add_argument("--result", required=True, help="the decision / verified result / fact")
    p.add_argument("--evidence", help="where it comes from: file, command output, session, source (default: none)")
    p.add_argument("--next", help="next action (default: none)")
    p.add_argument("--date", help="YYYY-MM-DD (default: today)")
    p.add_argument("--source", help="harness name (default: detected)")
    p.add_argument("--model", help="responder model name, if known")
    p.add_argument("--session", help="session id prefix, if known")
    p.add_argument("--due", help="YYYY-MM-DD or 'YYYY-MM-DD HH:MM': also put it on the todo list under Dated")
    p.add_argument("--task", help="the line for the todo list, without the date (default: the title)")
    p.add_argument("--milestone", action="store_true", help="mark as a Tier-1 timeline milestone")

    sub.add_parser("inbox", parents=[common], help="list pending, invalid and consolidated entries")

    p = sub.add_parser("consolidate", parents=[common], help="inbox/ -> distillations/")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--commit", action="store_true")
    p.add_argument("--push", action="store_true", help="commit, then pull --rebase and push to --remote")
    p.add_argument("--remote", default="origin")

    p = sub.add_parser("doctor", parents=[common], help="health report")
    p.add_argument("--hook", action="store_true", help="short context block for a SessionStart hook; always exit 0")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("skills", parents=[common], help="link active skills into ~/.claude/skills")
    p.add_argument("action", nargs="?", default="list", choices=("list", "sync"))

    p = sub.add_parser("adapters", parents=[common], help="install or check harness adapter files")
    p.add_argument("--install", action="store_true")
    p.add_argument("--force", action="store_true", help="back up and replace a non-empty foreign file")

    sub.add_parser("vps-cache", parents=[common], help="refresh the cached VPS nightly status that doctor reads")
    sub.add_parser("selftest", parents=[common], help="run built-in tests")
    assets_module().add_parser(sub, common)
    rollup_module().add_parser(sub, common)
    facts_module().add_parser(sub, common)
    decisions_module().add_parser(sub, common)

    a = ap.parse_args(argv)
    root = Path(getattr(a, "repo", None) or repo_root())
    fn = {"add": cmd_add, "inbox": cmd_inbox, "consolidate": cmd_consolidate, "doctor": cmd_doctor,
          "skills": cmd_skills, "adapters": cmd_adapters, "vps-cache": cmd_vps_cache, "selftest": cmd_selftest,
          "asset": cmd_asset, "rollup": cmd_rollup, "facts": cmd_facts, "decisions": cmd_decisions}[a.cmd]
    try:
        return fn(a, root)
    except AssertionError as ex:
        print(f"selftest FAILED: {ex}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
