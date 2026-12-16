"""Read-only incremental GitHub + local git commit sync and ingestion for Defter.

Two streams append deduplicated commit rows (keyed by full SHA) into <life>/github/commits.jsonl:
  1. GitHub API (`gh api` GET only, no mutations): lists repos for the authenticated user
     (owner, collaborator, org member), skips repos whose `pushed_at` has not changed since
     the last sync, and walks commits authored by the user until an already-seen SHA is hit.
  2. Local git repos: scans configured roots (or $HOME up to depth 2), deduplicates worktrees
     via git-common-dir, skips repos whose `git show-ref` signature has not changed, and records
     commits authored by the owner's email(s) or login.

Each commit is tagged `actor`: "agent" | "human" (with optional `agent` name such as claude,
codex, copilot, cursor, gemini, bot) based on Co-Authored-By trailers and author identity.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import quote

from defter.timeline.ingest import Batch, drop_other_snapshots
from defter.timeline.timeutil import DEFAULT_TZ

IMPORTER = "defter.github@1"
SOURCE_KIND = "github"
MAX_GITHUB_PAGES = 10
SKIP_DIRS = frozenset({
    ".git", ".venv", "venv", "node_modules", "__pycache__", ".cache", "third_party",
    "Downloads", "Pictures", "Videos", "Music", "snap", "miniforge3", "anaconda3",
    "go", "Desktop", "Public", "Templates",
})
AGENT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("claude", re.compile(r"\bclaude\b|anthropic\.com", re.I)),
    ("codex", re.compile(r"\bcodex\b|openai\.com", re.I)),
    ("copilot", re.compile(r"\bcopilot\b", re.I)),
    ("cursor", re.compile(r"\bcursor\b|cursoragent", re.I)),
    ("gemini", re.compile(r"\bgemini\b|\bantigravity\b", re.I)),
    ("bot", re.compile(r"\[bot\]|\bdependabot\b|\bgithub-actions\b|\brenovate\b", re.I)),
)
CO_AUTHOR_RE = re.compile(r"^co-authored-by:\s*(.+)$", re.I | re.M)
REMOTE_REPO_RE = re.compile(r"(?:github\.com[:/])([^/\s]+/[^/\s]+?)(?:\.git)?$")


def classify_actor(message: str, author_name: str = "", author_email: str = "",
                   committer_name: str = "", committer_email: str = "",
                   agent_emails: set[str] | None = None) -> tuple[str, str | None]:
    """Return ('agent', agent_name) or ('human', None) for a commit."""
    extra = {e.lower() for e in (agent_emails or set())}
    if author_email.lower() in extra or committer_email.lower() in extra:
        return "agent", "agent"

    co_authors = "\n".join(CO_AUTHOR_RE.findall(message or ""))
    fields = "\n".join(filter(None, (co_authors, author_name, author_email, committer_name, committer_email)))
    for name, pattern in AGENT_PATTERNS:
        if pattern.search(fields):
            return "agent", name
    return "human", None


def _run(cmd: list[str], *, cwd: Path | None = None, timeout: int = 30) -> tuple[int, str, str]:
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)
        return r.returncode, r.stdout, r.stderr
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", str(exc)


def _gh_json(endpoint: str, *, timeout: int = 30):
    rc, out, err = _run(["gh", "api", endpoint], timeout=timeout)
    if rc != 0:
        raise RuntimeError(err.strip() or f"gh api failed ({rc}): {endpoint}")
    return json.loads(out) if out.strip() else None


def _read_config(github_dir: Path) -> dict:
    cfg_path = github_dir / "config.json"
    if not cfg_path.is_file():
        return {}
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _read_state(github_dir: Path) -> dict:
    path = github_dir / "state.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(github_dir: Path, state: dict):
    tmp = github_dir / "state.json.tmp"
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, github_dir / "state.json")


def _load_seen(commits_path: Path) -> set[str]:
    seen: set[str] = set()
    if not commits_path.is_file():
        return seen
    with commits_path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                sha = json.loads(line).get("sha")
                if sha:
                    seen.add(str(sha))
            except ValueError:
                continue
    return seen


def _discover_self_emails(life_dir: Path, config: dict, login: str | None) -> set[str]:
    emails: set[str] = {str(e).strip().lower() for e in (config.get("self_emails") or []) if str(e).strip()}
    me = life_dir / "me.txt"
    if me.is_file():
        for ln in me.read_text(encoding="utf-8", errors="replace").splitlines():
            s = ln.strip()
            if s and not s.startswith("#") and "@" in s:
                emails.add(s.lower())
    rc, out, _ = _run(["git", "config", "--global", "user.email"], timeout=5)
    if rc == 0 and "@" in out:
        emails.add(out.strip().lower())
    if login:
        emails.add(f"{login.lower()}@users.noreply.github.com")
    return emails


def _default_scan_roots() -> list[Path]:
    home = Path.home()
    roots = []
    for candidate in (home, home / "Documents", home / "projects", home / "code", home / "src"):
        if candidate.is_dir():
            roots.append(candidate)
    return roots


def find_local_repos(roots: list[Path], max_depth: int = 2) -> list[Path]:
    """Find unique local git repositories under roots (deduplicating linked worktrees)."""
    found: list[Path] = []
    seen_common: set[Path] = set()

    def walk(folder: Path, depth: int):
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            return
        if (folder / ".git").exists():
            rc, out, _ = _run(["git", "-C", str(folder), "rev-parse", "--git-common-dir"], timeout=5)
            if rc == 0 and out.strip():
                common = Path(out.strip())
                if not common.is_absolute():
                    common = (folder / common).resolve()
                else:
                    common = common.resolve()
                if common not in seen_common:
                    seen_common.add(common)
                    found.append(folder)
            return  # do not descend into nested repos (e.g. third_party)
        if depth <= 0:
            return
        for entry in entries:
            if entry.is_symlink() or not entry.is_dir():
                continue
            if entry.name.startswith(".") or entry.name in SKIP_DIRS:
                continue
            walk(entry, depth - 1)

    for root in roots:
        if root.is_dir():
            walk(root, max_depth)
    return found


def _repo_label(repo: Path) -> str:
    rc, out, _ = _run(["git", "-C", str(repo), "remote", "get-url", "origin"], timeout=5)
    if rc == 0 and out.strip():
        m = REMOTE_REPO_RE.search(out.strip())
        if m:
            return m.group(1)
    return repo.name


def _refs_signature(repo: Path) -> str | None:
    rc, out, _ = _run(["git", "-C", str(repo), "show-ref"], timeout=5)
    if rc != 0:
        return None
    return hashlib.sha1(out.encode("utf-8", errors="replace")).hexdigest()


def _matches_owner(author_name: str, author_email: str, self_emails: set[str], login: str | None) -> bool:
    em = author_email.strip().lower()
    if em in self_emails:
        return True
    if login:
        low = login.lower()
        if em.endswith(f"+{low}@users.noreply.github.com") or author_name.strip().lower() == low:
            return True
    return False


def _sync_local_repos(roots: list[Path], seen: set[str], local_heads: dict[str, str],
                      self_emails: set[str], login: str | None, agent_emails: set[str],
                      max_depth: int = 2) -> tuple[list[dict], dict[str, str], int]:
    rows: list[dict] = []
    next_heads = dict(local_heads)
    scanned = 0
    for repo in find_local_repos(roots, max_depth=max_depth):
        key = str(repo.resolve())
        sig = _refs_signature(repo)
        if sig is None:
            continue
        if next_heads.get(key) == sig:
            continue
        scanned += 1
        label = _repo_label(repo)
        fmt = "%H%x1f%aI%x1f%an%x1f%ae%x1f%cn%x1f%ce%x1f%s%x1f%b%x1e"
        rc, out, _ = _run(["git", "-C", str(repo), "log", "--all", f"--format={fmt}"], timeout=20)
        if rc != 0:
            continue
        for rec in out.split("\x1e"):
            rec = rec.strip("\n")
            if not rec:
                continue
            parts = rec.split("\x1f")
            if len(parts) < 8:
                continue
            sha, date_iso, aname, aemail, cname, cemail, subject, body = parts[:8]
            if not sha or sha in seen:
                continue
            if self_emails or login:
                if not _matches_owner(aname, aemail, self_emails, login):
                    continue
            actor, agent = classify_actor(f"{subject}\n{body}", aname, aemail, cname, cemail, agent_emails)
            seen.add(sha)
            rows.append({
                "sha": sha,
                "repo": label,
                "date": date_iso,
                "subject": subject.strip()[:240],
                "author_name": aname.strip(),
                "author_email": aemail.strip().lower(),
                "actor": actor,
                "agent": agent,
                "source": "local",
                "private": None,
            })
        next_heads[key] = sig
    return rows, next_heads, scanned


def _sync_github_api(seen: set[str], repo_pushed: dict[str, str], login: str | None,
                     agent_emails: set[str], fetcher=_gh_json) -> tuple[list[dict], dict[str, str], str | None, int, str | None]:
    rows: list[dict] = []
    next_pushed = dict(repo_pushed)
    repos_checked = 0
    try:
        if not login:
            user = fetcher("user")
            login = (user or {}).get("login")
        if not login:
            return [], next_pushed, None, 0, "no GitHub login"

        repos: list[dict] = []
        for page in range(1, 20):
            batch = fetcher(
                f"user/repos?per_page=100&affiliation=owner,collaborator,organization_member&sort=pushed&page={page}"
            )
            if not batch:
                break
            repos.extend(batch)
            if len(batch) < 100:
                break

        for r in repos:
            full_name = r.get("full_name")
            pushed_at = r.get("pushed_at") or ""
            if not full_name:
                continue
            if pushed_at and next_pushed.get(full_name) == pushed_at:
                continue
            repos_checked += 1
            private = bool(r.get("private"))
            q_login = quote(login, safe="")
            for page in range(1, MAX_GITHUB_PAGES + 1):
                try:
                    commits = fetcher(f"repos/{full_name}/commits?author={q_login}&per_page=100&page={page}")
                except RuntimeError as exc:
                    if "409" in str(exc) or "Git Repository is empty" in str(exc):
                        break
                    raise
                if not commits or not isinstance(commits, list):
                    break
                new_on_page = 0
                for c in commits:
                    sha = c.get("sha")
                    if not sha or sha in seen:
                        continue
                    commit_obj = c.get("commit") or {}
                    author = commit_obj.get("author") or {}
                    committer = commit_obj.get("committer") or {}
                    date_iso = author.get("date") or committer.get("date")
                    if not date_iso:
                        continue
                    msg = commit_obj.get("message") or ""
                    subject = msg.splitlines()[0].strip()[:240] if msg else ""
                    aname = author.get("name") or login
                    aemail = (author.get("email") or "").lower()
                    cname = committer.get("name") or ""
                    cemail = (committer.get("email") or "").lower()
                    actor, agent = classify_actor(msg, aname, aemail, cname, cemail, agent_emails)
                    seen.add(sha)
                    new_on_page += 1
                    rows.append({
                        "sha": sha,
                        "repo": full_name,
                        "date": date_iso,
                        "subject": subject,
                        "author_name": aname,
                        "author_email": aemail,
                        "actor": actor,
                        "agent": agent,
                        "source": "github",
                        "private": private,
                    })
                if len(commits) < 100 or new_on_page == 0:
                    break
            if pushed_at:
                next_pushed[full_name] = pushed_at
        return rows, next_pushed, login, repos_checked, None
    except Exception as exc:  # noqa: BLE001
        return rows, next_pushed, login, repos_checked, str(exc)


def sync(life_dir: Path, *, include_github: bool = True, include_local: bool = True,
         scan_roots: list[Path] | None = None, fetcher=_gh_json) -> dict:
    """Incrementally append new GitHub and local git commits to <life>/github/commits.jsonl."""
    github_dir = life_dir / "github"
    github_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(github_dir, 0o700)
    commits_path = github_dir / "commits.jsonl"
    config = _read_config(github_dir)
    state = _read_state(github_dir)
    seen = _load_seen(commits_path)

    login = config.get("login") or state.get("login")
    agent_emails = {str(e).strip().lower() for e in (config.get("agent_emails") or []) if str(e).strip()}

    gh_rows: list[dict] = []
    repo_pushed = dict(state.get("repo_pushed") or {})
    gh_repos_checked = 0
    gh_error: str | None = None
    if include_github:
        gh_rows, repo_pushed, login, gh_repos_checked, gh_error = _sync_github_api(
            seen, repo_pushed, login, agent_emails, fetcher=fetcher,
        )

    local_rows: list[dict] = []
    local_heads = dict(state.get("local_heads") or {})
    local_repos_checked = 0
    if include_local:
        roots = scan_roots
        if roots is None:
            cfg_roots = config.get("scan_roots")
            roots = [Path(p).expanduser() for p in cfg_roots] if cfg_roots else _default_scan_roots()
        self_emails = _discover_self_emails(life_dir, config, login)
        local_rows, local_heads, local_repos_checked = _sync_local_repos(
            roots, seen, local_heads, self_emails, login, agent_emails,
            max_depth=int(config.get("max_depth", 2)),
        )

    new_rows = gh_rows + local_rows
    if new_rows:
        fd = os.open(commits_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            for row in new_rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")

    now_iso = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    state.update({
        "last_sync": now_iso,
        "login": login,
        "repo_pushed": repo_pushed,
        "local_heads": local_heads,
        "total_commits": len(seen),
    })
    if gh_error:
        state["last_github_error"] = gh_error
    else:
        state.pop("last_github_error", None)
    _write_state(github_dir, state)

    return {
        "login": login,
        "added_github": len(gh_rows),
        "added_local": len(local_rows),
        "total_commits": len(seen),
        "github_repos_checked": gh_repos_checked,
        "local_repos_checked": local_repos_checked,
        "github_error": gh_error,
    }


def ingest(conn, folder: Path) -> dict:
    """Ingest <life>/github/commits.jsonl into CFV as kind='commit' events."""
    commits_path = folder / "commits.jsonl"
    if not commits_path.is_file():
        return {"commits": 0, "repos": 0}
    state = _read_state(folder)
    snapshot = state.get("last_sync")
    batch = Batch(conn, SOURCE_KIND, commits_path, IMPORTER, snapshot=snapshot)
    repos: set[str] = set()
    human = agent = 0
    seen_ids: set[str] = set()
    with commits_path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            sha = str(rec.get("sha") or "").strip()
            raw_date = str(rec.get("date") or "").strip()
            if not sha or not raw_date or sha in seen_ids:
                continue
            try:
                moment = dt.datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
            except ValueError:
                continue
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=DEFAULT_TZ)
            seen_ids.add(sha)
            repo = str(rec.get("repo") or "git")
            repos.add(repo)
            subject = str(rec.get("subject") or "").strip()
            actor = rec.get("actor") or "human"
            agent_name = rec.get("agent")
            if actor == "agent":
                agent += 1
            else:
                human += 1
            title = f"{repo}: {subject}" if subject else repo
            eid = batch.event(
                sha,
                "commit",
                moment,
                title=title,
                body=subject or None,
                payload={
                    "sha": sha[:12],
                    "repo": repo,
                    "actor": actor,
                    "agent": agent_name,
                    "source": rec.get("source") or "github",
                    "private": rec.get("private"),
                },
            )
            batch.tag(eid, "agent" if actor == "agent" else "human")
            if agent_name:
                batch.tag(eid, f"agent:{agent_name}")
    drop_other_snapshots(conn, SOURCE_KIND, batch.source_id)
    return {"commits": len(seen_ids), "repos": len(repos), "human": human, "agent": agent}
