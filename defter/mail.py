"""Read-only IMAP mail sync into CFV's mail format, for the laptop's life folder.

Each account is a line `<label> <address> [server]` in <life>/gmail/accounts. Its password is read from the system
keyring (`secret-tool lookup service brain-mail account <label>`); nothing secret is written to disk.

Supported `[server]` values:
  - omitted / `gmail`                   -> imaps://imap.gmail.com:993 (Gmail & Google Workspace, X-GM-* attributes)
  - `proton-bridge`                     -> imap+starttls://127.0.0.1:1143 (Proton Mail Bridge on loopback)
  - `imaps://host[:port]`               -> implicit TLS IMAP (default port 993)
  - `imap+starttls://host[:port]`       -> STARTTLS IMAP (default port 143; self-signed cert accepted only on loopback)

The sync opens All Mail read-only (EXAMINE) and fetches with BODY.PEEK, so no message is marked as read. Per message it
keeps headers, labels/flags, thread id, and a 200-character snippet: never whole bodies or attachments. The one exception
is mail about an application on the career list (defter.applications): its text is kept too, because the verdict often
comes after the snippet. That text goes to <life>/gmail/<address>/applications.jsonl and nowhere else; it is dropped again
when the mail no longer belongs to an application.

Output, per account: <life>/gmail/<address>/messages.jsonl (one message per line, CFV's gmail format) and state.json
(UIDVALIDITY and the last UID read). Each run fetches only messages newer than the last UID; if the server resets
UIDVALIDITY, the account is read again from the start.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import html
import imaplib
import json
import os
import re
import ssl
import subprocess
from email import message_from_bytes, policy
from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

from . import applications
from .timeline.timeutil import local_date

HOST, PORT = "imap.gmail.com", 993
PROTON_BRIDGE_HOST, PROTON_BRIDGE_PORT = "127.0.0.1", 1143
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
BATCH = 200
TEXT_BYTES = 32768  # enough of the body to get past the styles of an HTML mail; the snippet keeps 200 characters
SNIPPET = 200
FULL_BYTES = 1 << 20  # application mail: the text parts come before any attachment
FULL_CHARS = 50_000
FULL_BATCH = 10
TEXTS = "applications.jsonl"
SKIP_LABELS = {"SPAM", "TRASH", "DRAFT"}
LABELS = {"\\Inbox": "INBOX", "\\Sent": "SENT", "\\Draft": "DRAFT", "\\Important": "IMPORTANT", "\\Starred": "STARRED",
          "\\Spam": "SPAM", "\\Trash": "TRASH"}
_LITERAL = re.compile(rb"\{\d+\}$")
_MSG_ID = re.compile(r"<([^>\s]+)>")


@dataclasses.dataclass(frozen=True)
class AccountSpec:
    label: str
    address: str
    host: str = HOST
    port: int = PORT
    tls: str = "ssl"        # "ssl" (IMAPS) or "starttls"
    provider: str = "gmail"  # "gmail" | "proton-bridge" | "imap"

    @property
    def is_gmail(self) -> bool:
        return self.provider == "gmail" or self.host.lower() == HOST


def parse_server(spec: str | None) -> tuple[str, int, str, str]:
    """Return (host, port, tls_mode, provider) for an optional accounts-file server token."""
    raw = (spec or "").strip()
    if not raw or raw.lower() == "gmail":
        return HOST, PORT, "ssl", "gmail"
    if raw.lower() in ("proton", "proton-bridge", "bridge"):
        return PROTON_BRIDGE_HOST, PROTON_BRIDGE_PORT, "starttls", "proton-bridge"
    parsed = urlsplit(raw)
    scheme = parsed.scheme.lower()
    if scheme not in ("imaps", "imap+starttls"):
        raise ValueError(f"unsupported IMAP server spec: {raw}")
    host = parsed.hostname
    if not host:
        raise ValueError(f"missing host in IMAP server spec: {raw}")
    tls = "ssl" if scheme == "imaps" else "starttls"
    port = parsed.port or (993 if tls == "ssl" else 143)
    provider = "gmail" if host.lower() == HOST else ("proton-bridge" if host.lower() in LOOPBACK_HOSTS and port == PROTON_BRIDGE_PORT else "imap")
    return host, port, tls, provider


def account_specs(life: Path) -> list[AccountSpec]:
    path = life / "gmail" / "accounts"
    if not path.is_file():
        return []
    out: list[AccountSpec] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split()
        if len(parts) in (2, 3) and "@" in parts[1]:
            host, port, tls, provider = parse_server(parts[2] if len(parts) == 3 else None)
            out.append(AccountSpec(parts[0], parts[1].lower(), host, port, tls, provider))
    return out


def accounts(life: Path) -> list[tuple[str, str]]:
    return [(spec.label, spec.address) for spec in account_specs(life)]


def keyring_password(label: str) -> str | None:
    try:
        r = subprocess.run(["secret-tool", "lookup", "service", "brain-mail", "account", label],
                           capture_output=True, text=True, timeout=20)
    except FileNotFoundError:
        raise RuntimeError("secret-tool is not installed: sudo apt install libsecret-tools") from None
    return r.stdout.strip().replace(" ", "") or None if r.returncode == 0 else None


def open_connection(spec: AccountSpec):
    """Open an IMAP connection for `spec`; loopback STARTTLS tolerates Proton Bridge's local self-signed cert."""
    if spec.tls == "ssl":
        return imaplib.IMAP4_SSL(spec.host, spec.port, timeout=60)
    conn = imaplib.IMAP4(spec.host, spec.port, timeout=60)
    ctx = ssl.create_default_context()
    if spec.host.lower() in LOOPBACK_HOSTS:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    conn.starttls(ssl_context=ctx)
    return conn


def _mailbox_name(row) -> tuple[str, str] | None:
    text = row.decode("utf-8", "replace") if isinstance(row, bytes) else str(row)
    flags_match = re.match(r"^\(([^)]*)\)", text)
    flags = flags_match.group(1) if flags_match else ""
    name_match = re.search(r'"([^"]+)"\s*$', text) or re.search(r"\s(\S+)\s*$", text)
    return (flags, name_match.group(1)) if name_match else None


def all_mail(conn, *, gmail_mode: bool = True) -> str:
    """Find All Mail by its \\All flag (works in Turkish Gmail and Proton Bridge), with clean fallbacks."""
    typ, rows = conn.list()
    names: list[str] = []
    for row in rows or []:
        parsed = _mailbox_name(row)
        if not parsed:
            continue
        flags, name = parsed
        names.append(name)
        if "\\All" in flags:
            return name
    for candidate in ("All Mail", "[Proton Mail]/All Mail", "[Gmail]/All Mail", "INBOX"):
        for name in names:
            if name.lower() == candidate.lower():
                return name
    return "[Gmail]/All Mail" if gmail_mode else "INBOX"


def _messages(data) -> list[tuple[bytes, dict[str, bytes]]]:
    """Group an imaplib FETCH response into (attributes text, {section: literal}) per message."""
    out, meta, parts, section = [], b"", {}, None
    for item in data or []:
        if isinstance(item, tuple):
            head, literal = item
            if re.match(rb"^\d+ \(", head):
                if meta:
                    out.append((meta, parts))
                meta, parts = b"", {}
            meta += _LITERAL.sub(b"", head)
            sec = re.search(rb"(BODY\[[^\]]*\](?:<\d+>)?)\s*$", _LITERAL.sub(b"", head).rstrip())
            section = sec.group(1).decode() if sec else f"part{len(parts)}"
            parts[section] = literal
        elif isinstance(item, bytes):
            meta += item
    if meta:
        out.append((meta, parts))
    return out


def _labels(meta: bytes) -> list[str]:
    m = re.search(rb"X-GM-LABELS \(([^)]*)\)", meta)
    if not m:
        return []
    raw = re.findall(rb'"((?:[^"\\]|\\.)*)"|(\S+)', m.group(1))
    names = [(a or b).decode("utf-8", "replace").replace('\\\\', '\\') for a, b in raw]
    return [LABELS.get(n, n) for n in names]


def _imap_flags(meta: bytes) -> set[str]:
    m = re.search(rb"FLAGS \(([^)]*)\)", meta)
    if not m:
        return set()
    return {tok.decode("utf-8", "replace") for tok in m.group(1).split()}


def _thread_id(msg) -> str | None:
    refs = _MSG_ID.findall(str(msg["References"] or ""))
    if refs:
        return refs[0]
    reply = _MSG_ID.findall(str(msg["In-Reply-To"] or ""))
    if reply:
        return reply[0]
    mid = _MSG_ID.findall(str(msg["Message-ID"] or ""))
    return mid[0] if mid else None


def _generic_labels(meta: bytes, msg, account_address: str | None) -> list[str]:
    labels: list[str] = []
    flags = _imap_flags(meta)
    if "\\Draft" in flags:
        labels.append("DRAFT")
    if "\\Deleted" in flags:
        labels.append("TRASH")
    if "\\Flagged" in flags:
        labels.append("STARRED")
    origin = str(msg["X-Pm-Origin"] or "").strip().lower()
    if origin == "sent":
        labels.append("SENT")
    elif origin == "draft" and "DRAFT" not in labels:
        labels.append("DRAFT")
    if account_address and "SENT" not in labels:
        senders = {addr.strip().lower() for _, addr in getaddresses([str(msg["From"] or "")]) if "@" in addr}
        if account_address.lower() in senders:
            labels.append("SENT")
    if not labels or (labels == ["STARRED"]):
        labels.append("INBOX")
    return labels


def html_text(markup: str) -> str:
    """Readable text of an HTML mail, one line per block; also for markup that was cut off."""
    markup = re.sub(r"(?s)<!--.*?(-->|$)", " ", markup)
    markup = re.sub(r"(?is)<(script|style|title)\b.*?(</\1\s*>|$)", " ", markup)
    markup = re.sub(r"\s+", " ", markup)
    markup = re.sub(r"(?i)<(br|hr)\b[^>]*>|</(li|tr|h[1-6])\s*>", "\n", markup)
    markup = re.sub(r"(?i)</?(p|div|table|ul|ol|blockquote)\b[^>]*>", "\n\n", markup)
    text = html.unescape(re.sub(r"<[^>]*(>|$)", " ", markup)).replace("\xa0", " ")
    return re.sub(r"\s*\n\s*\n\s*", "\n\n", re.sub(r"[ \t]+", " ", text)).strip()


def _part_text(msg, kind: str) -> str:
    part = msg.get_body(preferencelist=(kind,))
    if part is None:
        return ""
    try:
        text = part.get_content()
    except (LookupError, ValueError, AssertionError):
        return ""
    return html_text(text) if kind == "html" else text.strip()


def _snippet(msg) -> str:
    return " ".join((_part_text(msg, "plain") or _part_text(msg, "html")).split())[:SNIPPET]


def full_text(msg) -> str:
    """The whole text of a mail. A plain part that only says "open this in an HTML client" gives way to the HTML one."""
    plain = _part_text(msg, "plain")
    if len(plain) < 2 * SNIPPET:
        plain = max(plain, _part_text(msg, "html"), key=len)
    return plain[:FULL_CHARS]


def record(meta: bytes, parts: dict[str, bytes], *, account_address: str | None = None,
           gmail_mode: bool = True) -> dict | None:
    header = next((v for k, v in parts.items() if k.startswith("BODY[HEADER")), b"")
    text = next((v for k, v in parts.items() if k.startswith("BODY[TEXT")), b"")
    msg = message_from_bytes(header + b"\r\n" + text, policy=policy.default)
    uid = re.search(rb"UID (\d+)", meta)
    gid = re.search(rb"X-GM-MSGID (\d+)", meta)
    thread = re.search(rb"X-GM-THRID (\d+)", meta)
    when = None
    try:
        when = parsedate_to_datetime(str(msg["Date"]))
    except (TypeError, ValueError, IndexError):
        internal = re.search(rb'INTERNALDATE "([^"]+)"', meta)
        if internal:
            when = dt.datetime.strptime(internal.group(1).decode(), "%d-%b-%Y %H:%M:%S %z")
    if uid is None or when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    try:
        snippet = _snippet(msg)
    except Exception:  # a cut-off or malformed body must not stop the sync
        snippet = ""
    if gmail_mode:
        ident = gid.group(1).decode() if gid else f"uid{uid.group(1).decode()}"
        labels = _labels(meta)
        thread_val = thread.group(1).decode() if thread else _thread_id(msg)
    else:
        mid = str(msg["Message-ID"] or "").strip("<> ")
        ident = mid or f"uid{uid.group(1).decode()}"
        labels = _generic_labels(meta, msg, account_address)
        thread_val = _thread_id(msg)
    return {"id": ident, "uid": int(uid.group(1)),
            "time": when.isoformat(), "from": str(msg["From"] or "") or None, "to": str(msg["To"] or "") or None,
            "cc": str(msg["Cc"] or "") or None, "subject": str(msg["Subject"] or "") or None, "snippet": snippet,
            "labels": labels, "thread": thread_val}


def sync_account(conn, folder: Path, *, account_address: str | None = None, gmail_mode: bool = True) -> dict:
    """Fetch what is new since the last run into folder/messages.jsonl. `conn` is a logged-in imaplib connection."""
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    state_path, out_path = folder / "state.json", folder / "messages.jsonl"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    mailbox_name = all_mail(conn, gmail_mode=gmail_mode)
    typ, _ = conn.select(f'"{mailbox_name}"', readonly=True)
    if typ != "OK":
        raise RuntimeError(f"could not open {mailbox_name}")
    validity = conn.response("UIDVALIDITY")[1][0]
    validity = int(validity) if validity else None
    last = state.get("last_uid", 0) if state.get("uidvalidity") == validity else 0
    mode = "a" if last else "w"
    typ, data = conn.uid("SEARCH", None, f"UID {last + 1}:*")
    uids = [int(x) for x in (data[0] or b"").split() if int(x) > last]
    fetch_spec = (
        f"(UID X-GM-MSGID X-GM-THRID X-GM-LABELS INTERNALDATE BODY.PEEK[HEADER] BODY.PEEK[TEXT]<0.{TEXT_BYTES}>)"
        if gmail_mode else
        f"(UID FLAGS INTERNALDATE BODY.PEEK[HEADER] BODY.PEEK[TEXT]<0.{TEXT_BYTES}>)"
    )
    written = 0
    with open(out_path, mode, encoding="utf-8") as out:
        os.chmod(out_path, 0o600)
        for start in range(0, len(uids), BATCH):
            chunk = uids[start:start + BATCH]
            typ, data = conn.uid("FETCH", ",".join(map(str, chunk)), fetch_spec)
            for meta, parts in _messages(data):
                rec = record(meta, parts, account_address=account_address, gmail_mode=gmail_mode)
                if rec is None:
                    continue
                out.write(json.dumps(rec, ensure_ascii=False) + "\n")
                written += 1
                last = max(last, rec["uid"])
            out.flush()
            state = {"uidvalidity": validity, "last_uid": last,
                     "last_fetch": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
            state_path.write_text(json.dumps(state))
    if not uids:
        state.update(uidvalidity=validity, last_uid=last,
                     last_fetch=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"))
        state_path.write_text(json.dumps(state))
    return {"new": written, "full_read": mode == "w"}


def _lines(path: Path) -> list[dict]:
    try:
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except FileNotFoundError:
        return []


def application_texts(life: Path) -> dict[str, str]:
    """Mail key -> full text, for every application mail fetched so far."""
    return {r["key"]: r["text"] for path in sorted(life.glob(f"gmail/*/{TEXTS}")) for r in _lines(path)}


def _wanted(life: Path, vault: Path) -> dict[Path, dict[str, dict]]:
    """Account folder -> {message id: its line in messages.jsonl} for the mail that belongs to an application."""
    texts, mails = application_texts(life), []
    for path in sorted(life.glob("gmail/*/messages.jsonl")):
        for m in _lines(path):
            if SKIP_LABELS & set(m.get("labels") or []):
                continue
            to = ", ".join(x for x in (m.get("to"), m.get("cc")) if x)
            item = applications.mail(m["time"], local_date(dt.datetime.fromisoformat(m["time"])), m.get("subject"), m.get("from"),
                                     to, m.get("snippet"), "out" if "SENT" in (m.get("labels") or []) else "in", m.get("thread"),
                                     folder=path.parent, line=m)
            item["text"] = texts.get(item["key"]) or item["text"]
            mails.append(item)
    undone = applications.read_undone(applications.undone_path(life.parent))
    keys = applications.wanted_mail(vault, mails, undone, dt.datetime.now(dt.timezone.utc).date())
    wanted: dict[Path, dict[str, dict]] = {}
    for item in mails:
        if item["key"] in keys:
            wanted.setdefault(item["folder"], {})[item["line"]["id"]] = {**item["line"], "key": item["key"]}
    return wanted


def fetch_texts(conn, folder: Path, wanted: dict[str, dict], *, gmail_mode: bool = True) -> int:
    """Fetch the full text of `wanted` mails that have none yet and drop the texts nobody wants any more.

    `conn` still has All Mail open read-only from `sync_account`. A message is kept only when the server's id for the UID
    is the id we asked for, so a renumbered mailbox can never attach someone else's text.
    """
    path = folder / TEXTS
    before = _lines(path)
    have = {r["id"]: r for r in before if r["id"] in wanted}
    missing = {m["uid"]: ident for ident, m in wanted.items() if ident not in have}
    uids, fetched = sorted(missing), 0
    try:
        for start in range(0, len(uids), FULL_BATCH):
            chunk = uids[start:start + FULL_BATCH]
            typ, data = conn.uid("FETCH", ",".join(map(str, chunk)),
                                 f"(UID {'X-GM-MSGID ' if gmail_mode else ''}INTERNALDATE BODY.PEEK[HEADER] "
                                 f"BODY.PEEK[TEXT]<0.{FULL_BYTES}>)")
            for meta, parts in _messages(data):
                rec = record(meta, parts, gmail_mode=gmail_mode)
                if rec is None or missing.get(rec["uid"]) != rec["id"]:
                    continue
                header = next((v for k, v in parts.items() if k.startswith("BODY[HEADER")), b"")
                body = next((v for k, v in parts.items() if k.startswith("BODY[TEXT")), b"")
                text = full_text(message_from_bytes(header + b"\r\n" + body, policy=policy.default))
                have[rec["id"]] = {"id": rec["id"], "key": wanted[rec["id"]]["key"], "text": text}
                fetched += 1
    finally:  # an interrupted fetch keeps what it has; the next run asks for the rest
        if fetched or len(have) != len(before):
            tmp = path.with_suffix(".tmp")
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
                out.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in have.values())
            os.replace(tmp, path)
    return fetched


def _sync_texts(life: Path, vault: Path, sessions: list, report: dict) -> None:
    """Second pass, with every account's new mail on disk: a reply can arrive in another mailbox than the confirmation."""
    try:
        for _ in range(2):  # a verdict that only the full text shows can close one application and start the next
            wanted, fetched = _wanted(life, vault), 0
            for spec, conn in sessions:
                folder = life / "gmail" / spec.address
                count = fetch_texts(conn, folder, wanted.get(folder, {}), gmail_mode=spec.is_gmail)
                report[spec.label]["application_texts"] = report[spec.label].get("application_texts", 0) + count
                fetched += count
            if not fetched:
                break
    except (OSError, imaplib.IMAP4.error, ValueError, KeyError) as exc:  # the mail itself is synced; only this step failed
        report["application texts"] = f"error: {type(exc).__name__}: {str(exc)[:200]}"


def sync(life: Path, connect=None, vault: Path | None = None) -> dict:
    """Sync every configured account. An account without a keyring entry is skipped and reported, not an error.

    With `vault`, the full text of mail about the applications listed there is fetched too.
    """
    report, sessions = {}, []
    try:
        _sync_accounts(life, connect, report, sessions)
        if vault is not None and sessions:
            _sync_texts(life, vault, sessions, report)
    finally:
        for _, conn in sessions:
            try:
                conn.logout()
            except Exception:
                pass
    return report


def _sync_accounts(life: Path, connect, report: dict, sessions: list) -> None:
    for spec in account_specs(life):
        try:
            password = keyring_password(spec.label)
        except RuntimeError as exc:
            report[spec.label] = f"error: {exc}"
            continue
        if not password:
            report[spec.label] = "no keyring entry: secret-tool store --label 'brain mail' service brain-mail account " + spec.label
            continue
        conn = None
        try:
            if connect is not None:
                try:
                    conn = connect(spec)
                except TypeError:
                    conn = connect()
            else:
                conn = open_connection(spec)
            conn.login(spec.address, password)
            report[spec.label] = sync_account(conn, life / "gmail" / spec.address,
                                              account_address=spec.address, gmail_mode=spec.is_gmail)
            sessions.append((spec, conn))
            conn = None  # stays open for the second pass
        except (OSError, imaplib.IMAP4.error, RuntimeError) as exc:  # offline, wrong password, server refused: next account
            report[spec.label] = f"error: {type(exc).__name__}: {str(exc)[:200]}"
        finally:
            try:
                if conn is not None:
                    conn.logout()
            except Exception:
                pass
