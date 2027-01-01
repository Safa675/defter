"""cfv-site HTTP sunucusu (stdlib). Yalnız 127.0.0.1 dinler; dışa açma kararı Tuna'da.

    src/site/cfv-site serve            # 127.0.0.1:3050 (CFV_SITE_HOST / CFV_SITE_PORT)
    src/site/cfv-site set-password     # şifre (getpass), yalnız hash saklanır

Oturumsuz açılabilen yalnız: GET /login, POST /login, GET /robots.txt. Geri kalan her yol
(sayfa, JS/CSS, API, fotoğraf, küçük resim) oturum ister; yoksa 303 /login ya da 401, gövdede veri yok.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from contextlib import closing
from datetime import datetime
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from defter import applications
from defter.mail import application_texts
from defter.timeline import db
from defter.site import auth as authmod
from defter.site import (activities, blood_pressure, brain_checks, career, connections, finances, health, macros, mail_view,
                         note_editor, progress, protocol, record_search, todo)
from defter.site.data import NotSynthetic, Store
from defter.site.people import Pages

STATIC = Path(__file__).parent / "static"
STATIC_FILES = {"app.js": "text/javascript", "style.css": "text/css",
                "d3-force.bundle.min.js": "text/javascript", "records.js": "text/javascript",
                "i18n.js": "text/javascript", "macros.js": "text/javascript", "mail.js": "text/javascript",
                "connections.js": "text/javascript", "blood-pressure.js": "text/javascript", "people.js": "text/javascript",
                "progress.js": "text/javascript", "health.js": "text/javascript", "protocol.js": "text/javascript",
                "career.js": "text/javascript", "finances.js": "text/javascript", "timeline-extras.js": "text/javascript",
                "activities.js": "text/javascript", "i18n-sources.js": "text/javascript",
                "brain-checks.js": "text/javascript", "todo-model.js": "text/javascript", "todo.js": "text/javascript"}
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
THUMB_SIZES = (240, 720)
undo_lock = threading.Lock()
STOP_SECONDS = 60  # how long stopping waits for running saves; systemd kills after 90
_thumb_sem = threading.Semaphore(2)  # /mnt/depo1 SMR: aynı anda en çok 2 dönüştürme

CSP_APP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
           "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def thumbs_dir() -> Path:
    return Path(os.environ.get("CFV_SITE_THUMBS", db.data_dir() / "processed" / "site-thumbs"))


def allowed_origins() -> set[str]:
    port = os.environ.get("CFV_SITE_PORT", "3050")
    default = f"https://cfv.tunapro.xyz,http://127.0.0.1:{port},http://localhost:{port}"
    return {o.strip() for o in os.environ.get("CFV_SITE_ORIGINS", default).split(",") if o.strip()}


LOGIN_HTML = """<!doctype html><html lang="tr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow">
<title>Defter — giriş</title><style nonce="{nonce}">
:root{{color-scheme:light}}body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#f9f8f4;
color:#252622;font:15px/1.4 system-ui,sans-serif}}form{{box-sizing:border-box;width:min(390px,calc(100vw - 32px));
display:grid;gap:14px;background:#fffefa;border:1px solid #dedbd1;border-radius:12px;padding:30px}}
h1{{font:500 40px/1.08 Georgia,serif;letter-spacing:-.04em;margin:0 0 8px}}input{{font:inherit;padding:10px 12px;
border:1px solid #a6a99e;border-radius:7px;background:#fffefa;color:inherit;min-width:0}}button{{font:inherit;padding:10px;
border:0;border-radius:7px;background:#254d46;color:#fff;font-weight:600;cursor:pointer}}
button:hover{{background:#35665c}}:focus-visible{{outline:2px solid #254d46;outline-offset:3px}}
p{{margin:0;color:#a53846;font-size:13px}}
</style></head><body><form method="post"><h1>Defter</h1>{msg}
<input type="password" name="password" autocomplete="current-password" autofocus required aria-label="Şifre"
placeholder="Şifre"><button>Giriş</button></form></body></html>"""

NOT_CONFIGURED = """<!doctype html><meta charset="utf-8"><meta name="robots" content="noindex">
<title>Defter</title><p>Şifre ayarlanmamış.</p>"""


WA_SYNC_BODY_LIMIT = 8 * 1024 * 1024
NOTE_EDIT_BODY_LIMIT = 600 * 1024


def wa_sync_token(auth_root: Path, *, create: bool = False) -> str | None:
    """Per-machine 256-bit bearer token for the local WhatsApp Web extension (0600, outside git)."""
    tok_file = auth_root / "whatsapp-sync.token"
    try:
        existing = tok_file.read_text(encoding="utf-8").strip()
        if len(existing) >= 32:
            return existing
    except OSError:
        pass
    if not create:
        return None
    auth_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    tok = secrets.token_urlsafe(32)
    tmp = tok_file.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(tok + "\n")
        os.replace(tmp, tok_file)
    finally:
        tmp.unlink(missing_ok=True)
    return tok


class Saves:
    """The requests that may be writing. Stopping refuses new ones and waits for the running ones."""

    def __init__(self):
        self._changed = threading.Condition()
        self._running = 0
        self._stopping = False

    def begin(self) -> bool:
        with self._changed:
            self._running += not self._stopping
            return not self._stopping

    def end(self):
        with self._changed:
            self._running -= 1
            self._changed.notify_all()

    def stop(self, seconds: float) -> bool:
        with self._changed:
            self._stopping = True
            return self._changed.wait_for(lambda: not self._running, seconds)


class App:
    def __init__(self, store: Store | None = None, auth: authmod.Auth | None = None):
        self.store = store or Store()
        self.people = Pages(self.store)
        self.auth = auth or authmod.Auth()
        self.origins = allowed_origins()
        self.saves = Saves()
        self.todo_commit = todo.LateCommit()


def make_handler(app: App):
    class H(BaseHTTPRequestHandler):
        server_version = "cfv-site"
        sys_version = ""
        protocol_version = "HTTP/1.1"

        # ---------------------------------------------------------- yardımcılar
        def log_request(self, code="-", size="-"):
            # sorgu dizesi (arama kelimesi, kişi adı) loglanmaz
            path = urlsplit(self.path).path
            if path == "/api/todo" and self.command == "GET" and code == 200:
                return  # an open todo page asks every few seconds
            dur = (time.monotonic() - getattr(self, "_t0", time.monotonic())) * 1000
            sys.stderr.write(f"{self.command} {path} {code} {dur:.0f}ms\n")

        def log_message(self, fmt, *args):
            pass

        def client_ip(self) -> str:
            ip = self.client_address[0]
            real = self.headers.get("X-Real-IP")
            if ip in ("127.0.0.1", "::1") and real:
                return real.strip()[:64]
            return ip

        def token(self) -> str | None:
            raw = self.headers.get("Cookie")
            if not raw:
                return None
            try:
                c = cookies.SimpleCookie(raw)
            except cookies.CookieError:
                return None
            m = c.get(authmod.COOKIE)
            return m.value if m else None

        def send(self, code: int, body: bytes = b"", ctype: str = "text/plain; charset=utf-8",
                 headers: dict | None = None, cache: str = "no-store", csp: str = CSP_APP):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            # X-Robots-Tag ve HSTS nginx vhost'unda (çift gelmesin); uygulamada robots.txt + <meta robots> kalır.
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Cross-Origin-Opener-Policy", "same-origin")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Content-Security-Policy", csp)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def is_direct_loopback(self) -> bool:
            """Yalnız doğrudan yerel makine bağlantısı; proxy arkasından (X-Real-IP / X-Forwarded-For) gelenleri reddeder."""
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return False
            if self.headers.get("X-Real-IP") or self.headers.get("X-Forwarded-For"):
                return False
            return True

        def extension_cors_headers(self) -> dict:
            origin = self.headers.get("Origin") or ""
            if self.is_direct_loopback() and origin.startswith("chrome-extension://"):
                return {
                    "Access-Control-Allow-Origin": origin,
                    "Access-Control-Allow-Credentials": "true",
                    "Access-Control-Allow-Headers": "Authorization, Content-Type, X-Defter-Sync-Token",
                    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                    "Vary": "Origin",
                }
            return {}

        def allow_wa_origin(self) -> bool:
            if not self.is_direct_loopback():
                return False
            origin = self.headers.get("Origin")
            site = self.headers.get("Sec-Fetch-Site")
            if origin:
                if origin.startswith("chrome-extension://"):
                    return True
                return origin in app.origins and (site in (None, "same-origin"))
            return site in (None, "none", "same-origin")

        def valid_wa_token(self) -> bool:
            expected = wa_sync_token(app.auth.root, create=False)
            if not expected:
                return False
            auth_hdr = (self.headers.get("Authorization") or "").strip()
            provided = ""
            if auth_hdr.lower().startswith("bearer "):
                provided = auth_hdr[7:].strip()
            if not provided:
                provided = (self.headers.get("X-Defter-Sync-Token") or "").strip()
            return bool(provided) and hmac.compare_digest(provided, expected)

        def json(self, obj, code: int = 200, headers: dict | None = None):
            self.send(code, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode(),
                      "application/json; charset=utf-8", headers=headers)

        def redirect(self, to: str, headers: dict | None = None):
            self.send(303, b"", headers={"Location": to, **(headers or {})})

        def deny(self, path: str):
            if path == "/" or (self.headers.get("Accept", "").startswith("text/html") and not path.startswith("/api/")):
                self.redirect("/login")
            else:
                self.send(401, b'{"error":"giris"}', "application/json")

        def same_origin(self) -> bool:
            """CSRF: POST yalnız bu siteden. Sec-Fetch-Site varsa 'same-origin' olmalı; Origin varsa
            (ve 'null' değilse) izinli listede olmalı; ikisi de yoksa ret."""
            origin = self.headers.get("Origin")
            site = self.headers.get("Sec-Fetch-Site")
            ok = True
            if site is not None and site != "same-origin":
                ok = False
            if origin not in (None, "null") and origin not in app.origins:
                ok = False
            if site is None and origin in (None, "null"):
                ok = False
            if not ok:
                sys.stderr.write(f"origin_rejected origin={(origin or '-')[:80]} site={site or '-'}\n")
            return ok

        def read_body(self, limit: int = 65536) -> bytes:
            """Gövde her POST'ta baştan okunur: erken yanıtta kalan baytlar bağlantıyı bozmasın."""
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n < 0 or n > limit:
                self.close_connection = True
                return b""
            return self.rfile.read(n) if n else b""

        # ---------------------------------------------------------- yönlendirme
        def do_OPTIONS(self):
            self._t0 = time.monotonic()
            path = urlsplit(self.path).path
            cors = self.extension_cors_headers()
            if path.startswith("/api/whatsapp-web/") and cors:
                return self.send(204, b"", headers=cors)
            return self.send(403, b"origin")

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            self._t0 = time.monotonic()
            u = urlsplit(self.path)
            path, q = u.path, {k: v[-1] for k, v in parse_qs(u.query).items()}
            try:
                if path == "/robots.txt":
                    return self.send(200, b"User-agent: *\nDisallow: /\n", cache="public, max-age=86400")
                if path == "/login":
                    return self.login_page(q)
                if path == "/api/whatsapp-web/status":
                    return self.wa_web_status()
                if path == "/api/whatsapp-web/pair":
                    return self.wa_web_pair()
                if not app.auth.valid(self.token()):
                    return self.deny(path)
                return self.authed_get(path, q)
            except (ValueError, KeyError):
                return self.json({"error": "istek"}, 400)
            except NotSynthetic:
                sys.stderr.write("REDDEDİLDİ: DB sentetik değil (CFV_SITE_REQUIRE_SYNTHETIC=1)\n")
                return self.json({"error": "veri yok"}, 503)
            except Exception as e:  # noqa: BLE001
                sys.stderr.write(f"hata {path}: {type(e).__name__}\n")
                return self.json({"error": "sunucu"}, 500)

        def do_POST(self):
            self._t0 = time.monotonic()
            path = urlsplit(self.path).path
            sync = path == "/api/whatsapp-web/sync"
            note_write = path in ("/api/notes/save", "/api/notes/create", "/api/todo")
            limit = WA_SYNC_BODY_LIMIT if sync else (NOTE_EDIT_BODY_LIMIT if note_write else 65536)
            self._body = self.read_body(limit=limit)
            if not app.saves.begin():
                self.close_connection = True
                return self.json({"error": "kapaniyor"}, 503, headers=self.extension_cors_headers() if sync else None)
            try:
                return self.sync_post(path) if sync else self.page_post(path)
            finally:
                app.saves.end()

        def sync_post(self, path: str):
            try:
                return self.wa_web_sync()
            except (ValueError, KeyError, TypeError):
                return self.json({"error": "istek"}, 400, headers=self.extension_cors_headers())
            except Exception as e:  # noqa: BLE001
                sys.stderr.write(f"hata {path}: {type(e).__name__}\n")
                return self.json({"error": "sunucu"}, 500, headers=self.extension_cors_headers())

        def page_post(self, path: str):
            try:
                if not self.same_origin():
                    return self.send(403, b"origin")
                if path == "/login":
                    return self.login_post()
                if path == "/logout":
                    app.auth.revoke(self.token())
                    return self.redirect("/login", {"Set-Cookie": f"{authmod.COOKIE}=; Path=/; Secure; HttpOnly; "
                                                                  f"SameSite=Lax; Max-Age=0"})
                if not app.auth.valid(self.token()):
                    return self.send(401, b'{"error":"giris"}', "application/json")
                data = json.loads(self._body or b"{}")
                return self.authed_post(path, data)
            except (ValueError, KeyError, TypeError):
                return self.json({"error": "istek"}, 400)
            except Exception as e:  # noqa: BLE001
                sys.stderr.write(f"hata {path}: {type(e).__name__}\n")
                return self.json({"error": "sunucu"}, 500)

        # ---------------------------------------------------------- WhatsApp Web yerel eşitleme
        def _wa_private_life_dir(self) -> Path | None:
            s = app.store
            if s.require_synthetic or s.model().synthetic:
                return None
            return db.data_dir() / "life"

        def wa_web_pair(self):
            cors = self.extension_cors_headers()
            if not self.allow_wa_origin():
                return self.json({"error": "origin"}, 403, headers=cors)
            if not app.auth.valid(self.token()):
                return self.json({"error": "giris"}, 401, headers=cors)
            life_dir = self._wa_private_life_dir()
            if life_dir is None:
                return self.json({"error": "sentetik"}, 503, headers=cors)
            from defter.whatsapp_web import web_sync_status
            tok = wa_sync_token(app.auth.root, create=True)
            status = web_sync_status(life_dir / "whatsapp")
            return self.json({"ok": True, "token": tok, **status}, headers=cors)

        def wa_web_status(self):
            cors = self.extension_cors_headers()
            if not self.allow_wa_origin():
                return self.json({"error": "origin"}, 403, headers=cors)
            if not (self.valid_wa_token() or app.auth.valid(self.token())):
                return self.json({"error": "giris"}, 401, headers=cors)
            life_dir = self._wa_private_life_dir()
            if life_dir is None:
                return self.json({"error": "sentetik"}, 503, headers=cors)
            from defter.whatsapp_web import web_sync_status
            status = web_sync_status(life_dir / "whatsapp")
            with closing(app.store.checked_conn()) as conn:
                db_count = int(conn.execute("SELECT COUNT(*) FROM event WHERE kind='whatsapp'").fetchone()[0] or 0)
            return self.json({"ok": True, "dbMessages": db_count, **status}, headers=cors)

        def wa_web_sync(self):
            cors = self.extension_cors_headers()
            if not self.allow_wa_origin():
                return self.json({"error": "origin"}, 403, headers=cors)
            if not self.valid_wa_token():
                return self.json({"error": "yetki"}, 401, headers=cors)
            life_dir = self._wa_private_life_dir()
            if life_dir is None:
                return self.json({"error": "sentetik"}, 503, headers=cors)
            if not self._body:
                return self.json({"error": "bos"}, 400, headers=cors)
            payload = json.loads(self._body)
            if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
                return self.json({"error": "istek"}, 400, headers=cors)
            finalize = bool(payload.get("finalize", True))
            from defter.whatsapp_web import save_web_sync
            result = save_web_sync(app.store.db_path, life_dir, payload["messages"], finalize=finalize)
            return self.json({"ok": True, **result}, headers=cors)

        # ---------------------------------------------------------- giriş
        def login_page(self, q):
            if not app.auth.configured():
                return self.send(503, NOT_CONFIGURED.encode(), "text/html; charset=utf-8")
            if app.auth.valid(self.token()):
                return self.redirect("/")
            nonce = secrets.token_urlsafe(16)
            msg = {"1": "<p>Şifre yanlış.</p>", "2": "<p>Çok fazla deneme. Biraz sonra tekrar dene.</p>"}.get(q.get("e"), "")
            page = LOGIN_HTML.format(nonce=nonce, msg=msg).encode()
            csp = (f"default-src 'none'; style-src 'nonce-{nonce}'; form-action 'self'; "
                   f"frame-ancestors 'none'; base-uri 'none'")
            self.send(200, page, "text/html; charset=utf-8", csp=csp)

        def login_post(self):
            if not app.auth.configured():
                return self.send(503, NOT_CONFIGURED.encode(), "text/html; charset=utf-8")
            ip = self.client_ip()
            if app.auth.locked(ip):
                return self.redirect("/login?e=2")
            pw = parse_qs(self._body[:4096].decode("utf-8", "replace")).get("password", [""])[-1]
            tok = app.auth.login(ip, pw)
            if not tok:
                return self.redirect("/login?e=2" if app.auth.locked(ip) else "/login?e=1")
            cookie = (f"{authmod.COOKIE}={tok}; Path=/; Secure; HttpOnly; SameSite=Lax; "
                      f"Max-Age={authmod.SESSION_DAYS * 86400}")
            self.redirect("/", {"Set-Cookie": cookie})

        # ---------------------------------------------------------- oturumlu
        def authed_get(self, path: str, q: dict):
            s = app.store
            if path in ("/", "/index.html"):
                return self.send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8",
                                 cache="private, no-cache")
            if path.startswith("/static/"):
                name = path[len("/static/"):]
                if name not in STATIC_FILES:
                    return self.send(404, b"yok")
                return self.send(200, (STATIC / name).read_bytes(), STATIC_FILES[name] + "; charset=utf-8",
                                 cache="private, no-cache")
            if path == "/api/meta":
                return self.json(s.meta())
            if path == "/api/density":
                return self.json(s.density(*self.range(q), q.get("step") if q.get("step") in ("day", "week", "month") else None))
            if path == "/api/hours":
                return self.json(s.hours(*self.range(q)))
            if path == "/api/person-strip":
                step = q.get("step") if q.get("step") in ("day", "week", "month") else None
                res = s.person_strip(q["id"], *self.range(q), step)
                return self.json(res) if res else self.json({"error": "yok"}, 404)
            if path == "/api/window":
                return self.json(s.window(*self.range(q)))
            if path == "/api/photos":
                return self.json(s.photos(*self.range(q)))
            if path == "/api/search":
                return self.json(s.search_people(q.get("q", "")[:80]))
            if path == "/api/macros":
                vault = os.environ.get("BRAIN_REPO")
                if not vault or s.require_synthetic or s.model().synthetic:
                    return self.json({"days": [], "targets": None})
                try:
                    return self.json(macros.read(Path(vault)))
                except (OSError, ValueError, KeyError, TypeError, csv.Error):
                    return self.json({"error": "Makro kayıtları okunamadı."}, 503)
            if path == "/api/activities":
                vault = os.environ.get("BRAIN_REPO")
                if not vault or s.require_synthetic or s.model().synthetic:
                    return self.json({"activities": []})
                try:
                    return self.json(activities.read(Path(vault)))
                except (OSError, ValueError, csv.Error):
                    return self.json({"error": "Aktivite kayıtları okunamadı."}, 503)
            if path == "/api/bp":
                vault = os.environ.get("BRAIN_REPO")
                if not vault or s.require_synthetic or s.model().synthetic:
                    return self.json(blood_pressure.summarize([]))
                try:
                    return self.json(blood_pressure.read(Path(vault)))
                except (OSError, ValueError, csv.Error):
                    return self.json({"error": "Tansiyon kayıtları okunamadı."}, 503)
            if path in ("/api/progress", "/api/progress/photo"):
                vault = os.environ.get("BRAIN_REPO")
                private = bool(vault) and not (s.require_synthetic or s.model().synthetic)
                if path == "/api/progress/photo":
                    photo = progress.read_photo(Path(vault), q.get("name", "")) if private else None
                    if not photo:
                        return self.json({"error": "yok"}, 404)
                    return self.send(200, photo[0], photo[1], cache="private, max-age=3600")
                if not private:
                    return self.json({"checkins": [], "lifts": [], "sets": [], "estimates": []})
                try:
                    return self.json(progress.read(Path(vault)))
                except (OSError, ValueError, csv.Error):
                    return self.json({"error": "Gym ilerleme kayıtları okunamadı."}, 503)
            if path in ("/api/health", "/api/health/file"):
                vault = os.environ.get("BRAIN_REPO")
                private = bool(vault) and not (s.require_synthetic or s.model().synthetic)
                if path == "/api/health/file":
                    doc = health.read_file(Path(vault), q.get("name", "")) if private else None
                    if not doc:
                        return self.json({"error": "yok"}, 404)
                    return self.send(200, doc[0], doc[1], cache="private, max-age=3600")
                if not private:
                    return self.json({
                        "draws": [], "panels": [], "flagged_latest": [],
                        "updated": "", "spermiograms": [], "imaging": [],
                        "vaccines": [], "watch_items": [], "cycle_lab_checklist": [],
                    })
                try:
                    return self.json(health.read(Path(vault)))
                except (OSError, ValueError, csv.Error):
                    return self.json({"error": "Health records could not be read."}, 503)
            if path == "/api/protocol":
                vault = os.environ.get("BRAIN_REPO")
                if not vault or s.require_synthetic or s.model().synthetic:
                    return self.json(protocol.empty())
                try:
                    return self.json(protocol.read(Path(vault)))
                except (OSError, ValueError):
                    return self.json({"error": "Protocol records could not be read."}, 503)
            if path == "/api/career":
                vault = os.environ.get("BRAIN_REPO")
                if not vault or s.require_synthetic or s.model().synthetic:
                    return self.json(career.empty())
                today = datetime.now(ZoneInfo("Europe/Istanbul")).date()
                try:
                    data = career.read(Path(vault))
                    with closing(s.checked_conn()) as conn:
                        career.add_automatic(data, conn, Path(vault), today, texts=application_texts(db.data_dir() / "life"),
                                             undone=applications.read_undone(applications.undone_path(db.data_dir())))
                    return self.json(career.finish(data, today))
                except (OSError, ValueError, KeyError, TypeError, AttributeError, csv.Error):
                    return self.json({"error": "Career records could not be read."}, 503)
            if path == "/api/finances":
                vault = self.private_vault()
                today = datetime.now(ZoneInfo("Europe/Istanbul")).date()
                return self.json(finances.load(vault, today) if vault else finances.empty())
            if path in ("/api/brain/corrections", "/api/brain/decisions"):
                vault = self.private_vault()
                if not vault:
                    return self.json(brain_checks.empty())
                try:
                    with closing(s.checked_conn()) as conn:
                        return self.json(brain_checks.READ[path.rsplit("/", 1)[1]](vault, conn))
                except (OSError, ValueError, KeyError, TypeError):
                    return self.json({"error": "The list could not be read."}, 503)
            if path == "/api/records":
                with closing(s.checked_conn()) as conn:
                    result = record_search.find(conn, q.get("q", ""), q.get("source", "all"),
                                                q.get("from", ""), q.get("to", ""), int(q.get("page", 0)))
                return self.json(result)
            if path == "/api/notes":
                with closing(s.checked_conn()) as conn:
                    result = record_search.find_notes(
                        conn, q.get("q", ""), q.get("source", "all"), q.get("view", "active"), int(q.get("page", 0)),
                        {name: q.get(name, "") for name in record_search.NOTE_FILTERS},
                    )
                return self.json(result)
            if path == "/api/todo":
                return self.note_change(lambda vault: todo.read(vault, q.get("sha256", "")))
            if path == "/api/notes/source":
                vault = self.private_vault()
                if not vault:
                    return self.json({"error": "yok"}, 404)
                with closing(s.checked_conn()) as conn:
                    result = note_editor.read_source(conn, vault, int(q["id"]), q.get("key", ""))
                return self.json(result) if result is not None else self.json({"error": "yok"}, 404)
            if path == "/api/conversations":
                with closing(s.checked_conn()) as conn:
                    result = record_search.find_conversations(
                        conn, q.get("q", ""), q.get("harness", "all"), q.get("distilled", "all"),
                        q.get("from", ""), q.get("to", ""), int(q.get("page", 0)),
                    )
                return self.json(result)
            m = re.fullmatch(r"/api/records/(\d+)", path)
            if m:
                with closing(s.checked_conn()) as conn:
                    result = note_editor.read_current(s.db_path, conn, self.private_vault(), int(m.group(1)),
                                                      q.get("key", ""), q.get("q", ""),
                                                      int(q["offset"]) if "offset" in q else None)
                return self.json(result) if result is not None else self.json({"error": "yok"}, 404)
            if path == "/api/mail":
                life_dir = None if (s.require_synthetic or s.model().synthetic) else (db.data_dir() / "life")
                with closing(s.checked_conn()) as conn:
                    result = mail_view.list_mail(
                        conn, life_dir=life_dir, account=q.get("account", ""),
                        direction=q.get("direction", "all"), query=q.get("q", ""),
                        start=q.get("from", ""), end=q.get("to", ""), page=int(q.get("page", 0)),
                    )
                return self.json(result)
            m = re.fullmatch(r"/api/mail/(\d+)", path)
            if m:
                with closing(s.checked_conn()) as conn:
                    result = mail_view.read_mail(conn, int(m.group(1)), q.get("key", ""), q.get("q", ""))
                return self.json(result) if result is not None else self.json({"error": "yok"}, 404)
            if path == "/api/connections":
                synthetic = s.require_synthetic or s.model().synthetic
                life_dir = None if synthetic else (db.data_dir() / "life")
                vault_env = os.environ.get("BRAIN_REPO")
                vault = Path(vault_env) if (vault_env and not synthetic) else None
                pending_matches = s.meta().get("pending_matches", 0)
                with closing(s.checked_conn()) as conn:
                    result = connections.overview(
                        conn, db_path=s.db_path, life_dir=life_dir, vault=vault,
                        pending_matches=pending_matches, synthetic=synthetic,
                    )
                return self.json(result)
            if path == "/api/matches":
                st = q.get("status", "pending")
                if st not in ("pending", "auto", "dismissed", "same", "different", "blocked", "all"):
                    raise ValueError
                return self.json(s.matches(st))
            if path == "/api/people":
                return self.json(app.people.list())
            m = re.fullmatch(r"/api/people/(k[0-9a-f]{12})", path)
            if m:
                p = app.people.person(m.group(1))
                return self.json(p) if p else self.json({"error": "yok"}, 404)
            m = re.fullmatch(r"/api/person/(k[0-9a-f]{12})", path)
            if m:
                p = s.person(m.group(1))
                return self.json(p) if p else self.json({"error": "yok"}, 404)
            m = re.fullmatch(r"/api/event/(\d+)", path)
            if m:
                e = s.calendar_event(int(m.group(1)))
                return self.json(e) if e else self.json({"error": "yok"}, 404)
            m = re.fullmatch(r"/api/thumb/(\d+)", path)
            if m:
                return self.thumb(int(m.group(1)), int(q.get("s", 240)))
            return self.json({"error": "yok"}, 404)

        def authed_post(self, path: str, d: dict):
            s = app.store
            if path == "/api/decision":
                a = (str(d["a"]["kind"]), str(d["a"]["alias"]))
                b = (str(d["b"]["kind"]), str(d["b"]["alias"]))
                if d["verdict"] not in ("same", "different"):
                    raise ValueError
                return self.json({"id": s.decide(a, b, d["verdict"], (d.get("note") or None))})
            m = re.fullmatch(r"/api/decision/(\d+)/undo", path)
            if m:
                return self.json({"ok": s.decisions.undo(int(m.group(1)))})
            if path == "/api/career/undo":
                if s.require_synthetic or s.model().synthetic:
                    return self.json({"error": "yok"}, 404)
                with undo_lock:
                    applications.write_undone(applications.undone_path(db.data_dir()), str(d["key"]), d["undone"] is True)
                return self.json({"ok": True})
            if path == "/api/link":
                return self.json({"id": s.link_people(str(d["a"]), str(d["b"]))})
            if path == "/api/brain/corrections/undo":
                return self.brain_change(lambda vault: brain_checks.undo_fact(vault, str(d["id"])))
            if path == "/api/brain/decisions/verdict":
                return self.brain_change(lambda vault: brain_checks.correct_decision(vault, str(d["id"]), verdict=str(d["verdict"])))
            if path == "/api/brain/decisions/remove":
                return self.brain_change(lambda vault: brain_checks.correct_decision(vault, str(d["id"]), removed=bool(d["removed"])))
            if path == "/api/todo":
                return self.note_change(lambda vault: self.save_todo(vault, d["body"], d["sha256"]))
            if path == "/api/notes/save":
                return self.note_change(lambda vault: note_editor.save_note(
                    s.db_path, vault, int(d["id"]), str(d["key"]), d["body"],
                    pinned=d["pinned"] if "pinned" in d and d["pinned"] is not None else None,
                    expected_sha256=d.get("sha256") or None,
                ))
            if path == "/api/notes/toggle-task":
                return self.note_change(lambda vault: note_editor.toggle_task(
                    s.db_path, vault, int(d["id"]), str(d["key"]), int(d["task_index"]), d["task_key"], d["checked"],
                ))
            if path == "/api/notes/create":
                return self.note_change(lambda vault: note_editor.create_note(
                    s.db_path, vault, d["title"], d.get("body", ""),
                    folder=d.get("folder") or "personal/lists", pinned=bool(d.get("pinned", False)),
                ))
            return self.json({"error": "yok"}, 404)

        def save_todo(self, vault: Path, body: str, sha256: str) -> dict:
            saved = todo.save(vault, body, sha256)
            app.todo_commit.later(lambda: todo.commit(app.store.db_path, vault))
            return saved

        def note_change(self, make):
            """Read or change a curated note in the vault. A refusal names its reason, so that the page can explain it."""
            vault = self.private_vault()
            if not vault:
                return self.json({"error": "missing"}, 404)
            try:
                return self.json(make(vault))
            except note_editor.Refused as ex:
                return self.json({"error": ex.code}, 409)

        def private_vault(self) -> Path | None:
            """The owner's vault, or None while the site shows made-up data."""
            vault, s = os.environ.get("BRAIN_REPO"), app.store
            return Path(vault) if vault and not (s.require_synthetic or s.model().synthetic) else None

        def brain_change(self, make):
            """Run one change in the vault. A refusal names its reason, so that the page can explain it."""
            vault = self.private_vault()
            if not vault:
                return self.json({"error": "missing"}, 404)
            try:
                make(vault)
            except brain_checks.Refused as ex:
                return self.json({"error": ex.code}, 409)
            return self.json({"ok": True})

        def range(self, q: dict) -> tuple[str, str]:
            d0, d1 = q.get("from", ""), q.get("to", "")
            if not (DATE.match(d0) and DATE.match(d1)) or d0 > d1:
                raise ValueError("tarih")
            return d0, d1

        # ---------------------------------------------------------- küçük resim
        def thumb(self, mid: int, size: int):
            size = min(THUMB_SIZES, key=lambda s: abs(s - size))
            info = app.store.media_path(mid)
            if not info:
                return self.send(404, b"yok")
            path, mime, day, uuid = info
            ready = ready_preview(uuid, size)
            if ready:
                return self.send(200, ready.read_bytes(), "image/jpeg", cache="private, max-age=604800")
            src = Path(path)
            if not src.is_file():
                return self.send(200, placeholder(mid, day, app.store.model().synthetic), "image/svg+xml",
                                 cache="private, max-age=86400")
            out = thumbs_dir() / f"{mid // 1000:04d}" / f"{mid}-{size}.jpg"
            if not out.is_file():
                with _thumb_sem:
                    if not out.is_file():
                        make_thumb(src, mime, out, size)
            if not out.is_file():
                return self.send(200, placeholder(mid, day, False), "image/svg+xml", cache="private, max-age=600")
            return self.send(200, out.read_bytes(), "image/jpeg", cache="private, max-age=604800")

    return H


UUID = re.compile(r"^[0-9A-Fa-f-]{8,64}$")


def ready_preview(uuid: str | None, size: int) -> Path | None:
    """Foto ajanının hazır önizlemeleri: photos/small (224 px) ve photos/thumbs (768 px)."""
    if not uuid or not UUID.match(uuid):
        return None
    base = db.data_dir() / "processed" / "photos"
    order = ("small", "thumbs") if size <= 240 else ("thumbs",)
    for sub in order:
        p = base / sub / f"{uuid}.jpg"
        if p.is_file():
            return p
    return None


def make_thumb(src: Path, mime: str, out: Path, size: int):
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp.jpg")
    if mime.startswith("video/"):
        cmd = ["ffmpeg", "-v", "error", "-y", "-ss", "1", "-i", str(src), "-frames:v", "1",
               "-vf", f"scale={size}:{size}:force_original_aspect_ratio=decrease", str(tmp)]
    else:
        cmd = ["vipsthumbnail", str(src), "--size", f"{size}x{size}", "-o", f"{tmp}[Q=80,strip]"]
    try:
        subprocess.run(cmd, timeout=40, check=True, capture_output=True)
        os.replace(tmp, out)
    except (subprocess.SubprocessError, OSError):
        sys.stderr.write(f"thumb başarısız media={out.stem}\n")


def placeholder(mid: int, day: str, synthetic: bool) -> bytes:
    if synthetic:
        h = int(hashlib.md5(str(mid).encode()).hexdigest()[:6], 16)
        hue, hue2 = h % 360, (h // 360) % 360
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 180" width="240" height="180">'
                f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="hsl({hue},45%,42%)"/>'
                f'<stop offset="1" stop-color="hsl({hue2},50%,28%)"/></linearGradient></defs>'
                f'<rect width="240" height="180" fill="url(#g)"/><circle cx="{60 + h % 120}" cy="70" r="26" fill="hsla(0,0%,100%,.18)"/>'
                f'<text x="12" y="166" font-family="sans-serif" font-size="14" fill="#fff" opacity=".85">'
                f'{html.escape(day or "")} · örnek</text></svg>').encode()
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 180" width="240" height="180">'
            '<rect width="240" height="180" fill="#2a2c33"/><text x="120" y="95" text-anchor="middle" '
            'font-family="sans-serif" font-size="13" fill="#888">dosya yok</text></svg>').encode()


def serve(host: str, port: int):
    if host not in ("127.0.0.1", "::1", "localhost"):
        sys.exit("cfv-site yalnız loopback dinler (dışa açma nginx ile, Tuna kararıyla).")
    app = App()
    if app.store.require_synthetic:
        try:
            app.store.model()
        except NotSynthetic:
            sys.exit(f"DB sentetik değil, açılmadı: {app.store.db_path} (CFV_SITE_REQUIRE_SYNTHETIC=1; "
                     "gerçek veri Tuna onayı ister)")
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    httpd.daemon_threads = True
    if not app.auth.configured():
        sys.stderr.write("UYARI: şifre ayarlanmamış; site hiçbir veri dönmez. `src/site/cfv-site set-password`\n")
    sys.stderr.write(f"cfv-site http://{host}:{port}  db={app.store.db_path}\n")

    def stop(*_):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)  # systemd and uv both send it, so it arrives twice
        sys.exit(0)

    signal.signal(signal.SIGTERM, stop)
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
        if not app.saves.stop(STOP_SECONDS):
            sys.stderr.write(f"cfv-site: a save was still running after {STOP_SECONDS} s; stopped anyway\n")
        app.todo_commit.run()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="cfv-site")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("serve")
    sp.add_argument("--host", default=os.environ.get("CFV_SITE_HOST", "127.0.0.1"))
    sp.add_argument("--port", type=int, default=int(os.environ.get("CFV_SITE_PORT", "3050")))
    sub.add_parser("set-password")
    am = sub.add_parser("automatch", help="bekleyen eşleşmeleri kesin kanıtla karara bağla (varsayılan: deneme)")
    am.add_argument("--apply", action="store_true", help="kararları decisions.sqlite'a yaz")
    am.add_argument("--ai", action="store_true", help="kalan belirsiz eşleşmeleri mesaj bağlamıyla yapay zekâya çözdür")
    am.add_argument("--undo", metavar="BATCH", help="bir otomatik çalışmanın kararlarını geri al")
    am.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "set-password":
        sys.exit(authmod.set_password_cli())
    if a.cmd == "automatch":
        from defter.site import automatch
        sys.exit(automatch.cli(a.apply, a.undo, a.json, use_ai=a.ai))

    serve(a.host, a.port)


if __name__ == "__main__":
    main()
