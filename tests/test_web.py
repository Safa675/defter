"""cfv-site testleri — tamamen SENTETİK veri (cfv_site.synth)."""

from __future__ import annotations

import sys
from pathlib import Path


import http.client
import json
import threading
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode

import pytest

from defter.site import auth as authmod
from defter.site import match, synth
from defter.site.data import NotSynthetic, Store
from defter.site.decisions import Decisions
from defter.site.server import App, make_handler

PW = "test-sifresi-uzun-ve-sentetik-123"


@pytest.fixture(scope="module")
def dbfile(tmp_path_factory):
    p = tmp_path_factory.mktemp("cfv") / "cfv.sqlite"
    synth.generate(p, scale=0.3, seed=3)
    return p


@pytest.fixture
def store(dbfile, tmp_path):
    return Store(dbfile, Decisions(tmp_path / "decisions.sqlite"))


# ------------------------------------------------------------------ eşleşme
def test_norm_name_turkish():
    assert match.norm_name("İREM Işık") == match.norm_name("irem ışık") == "irem isik"
    assert match.norm_name("Çağla 🌸") == "cagla"


def test_phone_digits():
    assert match.phone_digits("900001112233@s.whatsapp.net") == "900001112233"
    assert match.phone_digits("+90 000 111 22 33") == "900001112233"
    assert match.phone_digits("123456789-1600000000@g.us") is None


def _al(sk, alias, name, pid):
    return match.Alias((sk, alias), pid, name, match.norm_name(name))


def test_different_blocks_transitive_merge():
    a = _al("contacts", "+900001112233", "Aslı Kaya", 1)
    b = _al("whatsapp", "900001112233@s.whatsapp.net", "Aslı Kaya", 2)
    c = _al("iphone-photos", "U1", "Aslı Kaya", 3)
    aliases = {x.key: x for x in (a, b, c)}
    cands = match.compute_candidates(aliases)
    methods = {(x.a, x.b): x.method for x in cands}
    assert methods[match._pair(a.key, b.key)] == "contacts_phone"
    # Tuna: foto yüzü rehberdeki kişi değil → telefonla otomatik birleşen WhatsApp üzerinden de birleşmemeli
    eff = {match._pair(a.key, c.key): {"id": 1, "verdict": "different"}}
    r = match.build(aliases, cands, eff)
    assert r["group_of"][a.key] == r["group_of"][b.key]
    assert r["group_of"][c.key] != r["group_of"][a.key]
    assert r["status"][match._pair(b.key, c.key)] in ("pending", "blocked")


def test_same_full_name_merges_only_when_it_names_one_person_per_source():
    mail = _al("email", "irem.yilmaz@example.invalid", "İrem Yılmaz", 1)
    chat = _al("whatsapp", "900001110001@s.whatsapp.net", "irem yilmaz", 2)
    mail_alias = _al("email", "another@example.invalid", "İrem Yılmaz", 1)
    # Two WhatsApp contacts share "Can Demir": which one the e-mail sender is stays a question.
    can_mail = _al("email", "can@example.invalid", "Can Demir", 3)
    can_1 = _al("whatsapp", "900001110002@s.whatsapp.net", "Can Demir", 4)
    can_2 = _al("whatsapp", "900001110003@s.whatsapp.net", "Can Demir", 5)
    # A first name alone is never the same name.
    deniz_mail = _al("email", "deniz.kaya@example.invalid", "Deniz Kaya", 6)
    deniz_chat = _al("whatsapp", "900001110004@s.whatsapp.net", "Deniz", 7)
    # The owner already said these two are different people.
    ali_mail = _al("email", "ali@example.invalid", "Ali Vural", 8)
    ali_chat = _al("whatsapp", "900001110005@s.whatsapp.net", "Ali Vural", 9)
    # A sender known only by address: the name in the address counts as that person's name.
    dilara_mail = _al("email", "dilara.ucar@example.invalid", "dilara.ucar@example.invalid", 10)
    dilara_chat = _al("whatsapp", "900001110006@s.whatsapp.net", "Dilara UÇAR", 11)
    aliases = {x.key: x for x in (mail, mail_alias, chat, can_mail, can_1, can_2, deniz_mail, deniz_chat, ali_mail, ali_chat,
                                  dilara_mail, dilara_chat)}
    cands = {(c.a, c.b): c for c in match.compute_candidates(aliases)}
    pair = lambda x, y: match._pair(x.key, y.key)  # noqa: E731
    assert cands[pair(mail, chat)].method == "name_exact" and cands[pair(mail, chat)].evidence["unique"] is True
    assert cands[pair(mail_alias, chat)].confidence >= match.AUTO_MIN
    assert cands[pair(dilara_mail, dilara_chat)].method == "email_name"
    assert cands[pair(can_mail, can_1)].confidence < match.AUTO_MIN

    r = match.build(aliases, list(cands.values()), {pair(ali_mail, ali_chat): {"id": 1, "verdict": "different"}})
    assert r["status"][pair(mail, chat)] == "auto" and r["group_of"][mail.key] == r["group_of"][chat.key]
    assert r["status"][pair(dilara_mail, dilara_chat)] == "auto"
    assert r["status"][pair(can_mail, can_1)] == r["status"][pair(can_mail, can_2)] == "pending"
    assert r["status"][pair(deniz_mail, deniz_chat)] == "pending"
    assert r["status"][pair(ali_mail, ali_chat)] == "different"
    assert r["group_of"][ali_mail.key] != r["group_of"][ali_chat.key]


def test_same_initial_stays_pending():
    mail = _al("email", "ada@example.invalid", "A. Yılmaz", 1)
    chat = _al("whatsapp", "900001110001@s.whatsapp.net", "A. Yılmaz", 2)
    aliases = {record.key: record for record in (mail, chat)}
    candidates = match.compute_candidates(aliases)
    result = match.build(aliases, candidates, {})
    assert result["status"][match._pair(mail.key, chat.key)] == "pending"


# ------------------------------------------------------------------ kararlar
def test_decisions_never_delete(tmp_path):
    d = Decisions(tmp_path / "d.sqlite")
    a, b = ("contacts", "+1"), ("whatsapp", "1@s")
    i1 = d.add(a, b, "same")
    i2 = d.add(b, a, "different")  # sıra fark etmez, öncekini geri alınmış sayar
    assert list(d.effective().values())[0]["id"] == i2
    assert d.undo(i2)
    assert d.effective() == {}
    rows = d.all()
    assert [r["id"] for r in rows] == [i1, i2] and all(r["undone_at"] for r in rows)
    assert (tmp_path / "d.sqlite").stat().st_mode & 0o777 == 0o600


def test_decision_survives_regenerated_db(dbfile, tmp_path):
    """Kararlar alias'a bağlı: DB baştan üretilse de (person.id'ler değişse de) geçerli kalır."""
    dec = Decisions(tmp_path / "d.sqlite")
    s1 = Store(dbfile, dec)
    item = s1.matches("pending")["items"][0]
    a, b = (item["a"]["kind"], item["a"]["alias"]), (item["b"]["kind"], item["b"]["alias"])
    s1.decide(a, b, "same")
    db2 = tmp_path / "again.sqlite"
    synth.generate(db2, scale=0.3, seed=3)
    m2 = Store(db2, dec).model()
    assert m2.canon_of_key[a] == m2.canon_of_key[b]


# ------------------------------------------------------------------ veri
def test_window_and_person(store):
    meta = store.meta()
    assert meta["synthetic"] and meta["first"] <= meta["last"]
    w = store.window("2024-01-01", "2024-12-31")
    types = {n["type"] for n in w["nodes"]}
    assert {"person", "calendar", "photos"} <= types
    ids = {n["id"] for n in w["nodes"]}
    assert all(l["s"] in ids and l["t"] in ids for l in w["links"])
    pid = next(n for n in w["nodes"] if n["type"] == "person")["id"][2:]
    p = store.person(pid)
    assert p["name"] and p["aliases"] and p["weeks"]


def test_link_and_split(store):
    m = store.model()
    singles = [c for c, keys in m.members.items() if len(keys) == 1][:2]
    did = store.link_people(*singles)
    m2 = store.model()
    assert m2.canon_of_key[m.members[singles[0]][0]] == m2.canon_of_key[m.members[singles[1]][0]]
    store.decisions.undo(did)
    m3 = store.model()
    assert m3.canon_of_key[m.members[singles[0]][0]] != m3.canon_of_key[m.members[singles[1]][0]]


# ------------------------------------------------------------------ giriş
def test_password_hash_and_sessions(tmp_path):
    a = authmod.Auth(tmp_path / "st")
    with pytest.raises(ValueError):
        a.set_password("x" * (authmod.MIN_LEN - 1))
    p12 = "a" * authmod.MIN_LEN
    a.set_password(p12)
    assert a.login("1.2.3.4", p12)
    a.set_password(PW)
    assert PW not in (tmp_path / "st" / "password").read_text()
    assert (tmp_path / "st" / "password").stat().st_mode & 0o777 == 0o600
    tok = a.login("1.2.3.4", PW)
    assert tok and a.valid(tok)
    a.set_password(PW + "x")  # şifre değişince eski oturum düşer
    assert not a.valid(tok)


def test_set_password_cli_rejects_short_immediately(tmp_path, monkeypatch, capsys):
    st = tmp_path / "st"
    monkeypatch.setenv("CFV_SITE_STATE", str(st))
    monkeypatch.setattr(authmod.sys.stdin, "isatty", lambda: True)
    prompts = []

    def fake_getpass(prompt):
        prompts.append(prompt)
        return "short11char"

    monkeypatch.setattr(authmod.getpass, "getpass", fake_getpass)
    rc = authmod.set_password_cli()
    assert rc == 1
    assert len(prompts) == 1  # Tekrar sormadan hemen reddeder
    err = capsys.readouterr().err
    assert "HATA:" in err and "12" in err and "11" in err
    assert not (st / "password").exists()


def test_lockout(tmp_path):
    a = authmod.Auth(tmp_path / "st")
    a.set_password(PW)
    for _ in range(authmod.IP_FAILS):
        assert a.login("9.9.9.9", "yanlis") is None
    assert a.locked("9.9.9.9")
    assert a.login("9.9.9.9", PW) is None  # kilitliyken doğru şifre de olmaz
    assert a.login("8.8.8.8", PW)  # başka IP etkilenmez


def test_unconfigured_auth_rejects_everything(tmp_path, monkeypatch):
    st = tmp_path / "durum"
    monkeypatch.setenv("CFV_SITE_STATE", str(st))
    a = authmod.Auth()
    assert a.root == st and not a.configured()
    for pw in ("", " ", PW, "x" * 2000):
        assert a.login("1.2.3.4", pw) is None
    assert not a.pw_file.exists()
    assert not a.locked("1.2.3.4")
    st.mkdir()
    for junk in ("", "\n", "   \n"):
        a.pw_file.write_text(junk)
        assert not a.configured()
        assert a.login("1.2.3.4", "") is None and a.login("1.2.3.4", PW) is None


def test_empty_password_never_matches(tmp_path, monkeypatch):
    monkeypatch.setenv("CFV_SITE_STATE", str(tmp_path / "durum"))
    assert not authmod.check_hash("", authmod.make_hash(""))
    assert not authmod.check_hash(PW, "")
    a = authmod.Auth()
    a.set_password(PW)
    assert a.login("1.2.3.4", "") is None
    a.pw_file.write_text(authmod.make_hash("") + "\n")
    assert a.configured()
    assert a.login("5.6.7.8", "") is None
    assert a.login("5.6.7.8", PW) is None


def test_unconfigured_login_rejected_over_http(store, tmp_path, monkeypatch):
    monkeypatch.setenv("CFV_SITE_STATE", str(tmp_path / "bos-durum"))
    app = App(store, authmod.Auth())
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    port = httpd.server_address[1]
    app.origins = {f"http://127.0.0.1:{port}"}
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        assert req(port, "GET", "/login")[0].status == 503
        for pw in (PW, "", "a" * 64):
            r, data = login(port, pw=pw)
            assert r.status == 503 and not r.getheader("Set-Cookie") and "Şifre ayarlanmamış".encode() in data
        hdr = {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/x-www-form-urlencoded"}
        r, _ = req(port, "POST", "/login", b"\xff\xfe%%%password", hdr)
        assert r.status == 503 and not r.getheader("Set-Cookie")
        assert not app.auth.pw_file.exists() and not app.auth.configured()
    finally:
        httpd.shutdown()


def test_empty_password_rejected_over_http(server):
    r, _ = login(server, pw="")
    assert r.status == 303 and r.getheader("Location").endswith("e=1") and not r.getheader("Set-Cookie")


# ------------------------------------------------------------------ HTTP
@pytest.fixture
def server(store, tmp_path):
    with running_server(store, tmp_path) as port:
        yield port


@contextmanager
def running_server(store, tmp_path):
    a = authmod.Auth(tmp_path / "st")
    a.set_password(PW)
    app = App(store, a)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    port = httpd.server_address[1]
    app.origins = {f"http://127.0.0.1:{port}"}
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield port
    finally:
        httpd.shutdown()
        httpd.server_close()


def req(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request(method, path, body=body, headers=headers or {})
    r = c.getresponse()
    data = r.read()
    c.close()
    return r, data


PROTECTED = ["/", "/index.html", "/static/app.js", "/static/style.css", "/static/d3-force.bundle.min.js",
             "/api/meta", "/api/window?from=2024-01-01&to=2024-02-01", "/api/density?from=2024-01-01&to=2024-02-01",
             "/api/hours?from=2024-01-01&to=2024-01-03", "/api/person-strip?id=k000000000001&from=2024-01-01&to=2024-02-01",
             "/api/person/k000000000001", "/api/thumb/1", "/api/photos?from=2024-01-01&to=2024-02-01",
             "/api/matches", "/api/search?q=a", "/api/records?q=example", "/api/records/1", "/api/notes",
             "/api/conversations",
             "/static/records.js", "/static/macros.js", "/static/mail.js", "/static/connections.js",
             "/api/macros", "/static/blood-pressure.js", "/api/bp", "/static/progress.js", "/api/progress",
             "/static/career.js", "/api/career", "/static/finances.js", "/api/finances", "/api/progress/photo?name=a.jpg", "/api/mail", "/api/mail/1", "/api/connections",
             "/api/event/1", "/api/todo", "/static/todo.js", "/static/todo-model.js", "/olmayan"]


def test_nothing_without_session(server):
    for p in PROTECTED:
        r, data = req(server, "GET", p)
        assert r.status in (303, 401), p
        assert len(data) < 40, p
        assert r.getheader("X-Robots-Tag") is None  # nginx ekler (çift başlık olmasın)
    r, data = req(server, "GET", "/robots.txt")
    assert b"Disallow: /" in data
    # sahte çerez
    r, _ = req(server, "GET", "/api/meta", headers={"Cookie": f"{authmod.COOKIE}=uydurma"})
    assert r.status == 401


def login(port, pw=PW, origin=None):
    origin = origin or f"http://127.0.0.1:{port}"
    return req(port, "POST", "/login", urlencode({"password": pw}),
               {"Origin": origin, "Content-Type": "application/x-www-form-urlencoded"})


def test_synthetic_site_keeps_private_macros_separate(server, monkeypatch, tmp_path):
    monkeypatch.setenv("BRAIN_REPO", str(tmp_path / "unreadable"))
    r, _ = login(server)
    cookie = r.getheader("Set-Cookie").split(";", 1)[0]
    r, body = req(server, "GET", "/api/macros", headers={"Cookie": cookie})
    assert r.status == 200 and json.loads(body) == {"targets": None, "days": []}


def test_bp_api_private_ledger_and_bad_row(tmp_path, monkeypatch):
    from defter.timeline import db
    from defter.site import blood_pressure as bp

    vault = tmp_path / "vault"
    ledger = vault / bp.LEDGER
    ledger.parent.mkdir(parents=True)
    monkeypatch.setenv("BRAIN_REPO", str(vault))
    store = Store(db.init_db(tmp_path / "test.sqlite"), Decisions(tmp_path / "decisions.sqlite"),
                  require_synthetic=False, life_dir=tmp_path / "life")
    with running_server(store, tmp_path) as port:
        response, _ = login(port)
        headers = {"Cookie": response.getheader("Set-Cookie").split(";", 1)[0]}
        response, body = req(port, "GET", "/api/bp", headers=headers)
        assert response.status == 200 and json.loads(body) == bp.summarize([])

        header = "date,time,systolic,diastolic,pulse,note\n"
        ledger.write_text(header + "2026-12-11,09:00,125,82,67,fixture\n", encoding="utf-8")
        response, body = req(port, "GET", "/api/bp", headers=headers)
        assert response.status == 200 and response.getheader("Cache-Control") == "no-store"
        result = json.loads(body)
        assert result["readings"][0]["note"] == "fixture"
        assert result["days"][0]["sessions"][0]["first_reading"] == 0
        assert result["days"][0]["systolic"] == 125
        assert result["reference_band"] == "stage_1"
        assert set(result["rolling"]) == {"7d", "30d"}

        ledger.write_text(header + "2026-12-11,,private-example,80,,\n", encoding="utf-8")
        response, body = req(port, "GET", "/api/bp", headers=headers)
        assert response.status == 503 and b"private-example" not in body


def test_synthetic_site_keeps_blood_pressure_private(server, monkeypatch, tmp_path):
    from defter.site import blood_pressure as bp

    ledger = tmp_path / bp.LEDGER
    ledger.parent.mkdir(parents=True)
    ledger.write_text("date,systolic,diastolic\n2026-12-11,125,82\n", encoding="utf-8")
    monkeypatch.setenv("BRAIN_REPO", str(tmp_path))
    response, _ = login(server)
    headers = {"Cookie": response.getheader("Set-Cookie").split(";", 1)[0]}
    response, body = req(server, "GET", "/api/bp", headers=headers)
    assert response.status == 200 and json.loads(body) == bp.summarize([])


def test_progress_api_private_ledgers_and_photos(tmp_path, monkeypatch):
    from defter.timeline import db
    from defter.site import progress

    vault = tmp_path / "vault"
    (vault / progress.FOLDER).mkdir(parents=True)
    monkeypatch.setenv("BRAIN_REPO", str(vault))
    monkeypatch.delenv("BRAIN_ASSETS", raising=False)
    photos = progress.photo_dir(vault)
    photos.mkdir(parents=True)
    (photos / "front.jpg").write_bytes(b"\xff\xd8front")
    (tmp_path / "assets" / "outside.jpg").write_bytes(b"outside")
    store = Store(db.init_db(tmp_path / "test.sqlite"), Decisions(tmp_path / "decisions.sqlite"),
                  require_synthetic=False, life_dir=tmp_path / "life")
    with running_server(store, tmp_path) as port:
        response, _ = login(port)
        headers = {"Cookie": response.getheader("Set-Cookie").split(";", 1)[0]}
        response, body = req(port, "GET", "/api/progress", headers=headers)
        assert response.status == 200 and json.loads(body)["checkins"] == []

        (vault / progress.CHECKINS).write_text(
            "date,photo,comparable,arm_cm\n2026-12-11,front.jpg,yes,38\n", encoding="utf-8")
        (vault / progress.ESTIMATES).write_text(
            "from,to,change_kg,low_kg,high_kg,method\n2026-09-01,2026-12-01,1,-2,4,photo\n", encoding="utf-8")
        response, body = req(port, "GET", "/api/progress", headers=headers)
        result = json.loads(body)
        assert response.status == 200 and response.getheader("Cache-Control") == "no-store"
        assert result["checkins"][0]["photo_available"] is True and result["checkins"][0]["arm_cm"] == 38
        assert result["estimates"][0]["resolved"] is False

        response, body = req(port, "GET", "/api/progress/photo?name=front.jpg", headers=headers)
        assert response.status == 200 and body == b"\xff\xd8front"
        assert response.getheader("Content-Type") == "image/jpeg"
        assert response.getheader("Cache-Control") == "private, max-age=3600"
        assert response.getheader("X-Content-Type-Options") == "nosniff"
        for name in ("..%2Foutside.jpg", "../outside.jpg", "missing.jpg", "front.txt"):
            response, body = req(port, "GET", "/api/progress/photo?name=" + name, headers=headers)
            assert response.status == 404 and b"outside" not in body

        (vault / progress.ESTIMATES).write_text(
            "from,to,change_kg,low_kg,high_kg,method\n2026-09-01,2026-12-01,private-example,0,1,photo\n",
            encoding="utf-8")
        response, body = req(port, "GET", "/api/progress", headers=headers)
        assert response.status == 503 and b"private-example" not in body


def test_synthetic_site_keeps_progress_private(server, monkeypatch, tmp_path):
    from defter.site import progress

    ledger = tmp_path / progress.CHECKINS
    ledger.parent.mkdir(parents=True)
    ledger.write_text("date,photo\n2026-12-11,front.jpg\n", encoding="utf-8")
    photos = progress.photo_dir(tmp_path)
    photos.mkdir(parents=True)
    (photos / "front.jpg").write_bytes(b"front")
    monkeypatch.setenv("BRAIN_REPO", str(tmp_path))
    response, _ = login(server)
    headers = {"Cookie": response.getheader("Set-Cookie").split(";", 1)[0]}
    response, body = req(server, "GET", "/api/progress", headers=headers)
    assert response.status == 200 and json.loads(body) == {"checkins": [], "lifts": [], "sets": [], "estimates": []}
    response, body = req(server, "GET", "/api/progress/photo?name=front.jpg", headers=headers)
    assert response.status == 404 and body != b"front"


def test_login_flow(server):
    r, _ = login(server, origin="https://evil.test")
    assert r.status == 403
    r, _ = login(server, pw="yanlis")
    assert r.status == 303 and r.getheader("Location").endswith("e=1") and not r.getheader("Set-Cookie")
    r, _ = login(server)
    sc = r.getheader("Set-Cookie")
    for flag in ("HttpOnly", "Secure", "SameSite=Lax", "Path=/"):
        assert flag in sc
    assert sc.startswith(authmod.COOKIE + "=")
    cookie = sc.split(";")[0]
    for p in PROTECTED[:-1]:
        if p in ("/api/person/k000000000001", "/api/event/1", "/api/thumb/1", "/api/records/1", "/api/mail/1",
                 "/api/todo", "/api/progress/photo?name=a.jpg", "/api/person-strip?id=k000000000001&from=2024-01-01&to=2024-02-01"):
            continue
        r2, _ = req(server, "GET", p, headers={"Cookie": cookie})
        assert r2.status == 200, p
    r2, body = req(server, "GET", "/api/window?from=2024-01-01&to=2024-06-30", headers={"Cookie": cookie})
    assert json.loads(body)["nodes"]
    # POST karar: Origin'siz ret, Origin'li kabul
    m = json.loads(req(server, "GET", "/api/matches", headers={"Cookie": cookie})[1])["items"][0]
    body = json.dumps({"a": m["a"], "b": m["b"], "verdict": "same"})
    r3, _ = req(server, "POST", "/api/decision", body, {"Cookie": cookie, "Content-Type": "application/json"})
    assert r3.status == 403
    r3, d = req(server, "POST", "/api/decision", body, {"Cookie": cookie, "Content-Type": "application/json",
                                                        "Origin": f"http://127.0.0.1:{server}"})
    assert r3.status == 200 and json.loads(d)["id"]
    # çıkış → oturum düşer
    req(server, "POST", "/logout", "", {"Cookie": cookie, "Origin": f"http://127.0.0.1:{server}"})
    assert req(server, "GET", "/api/meta", headers={"Cookie": cookie})[0].status == 401


def test_require_synthetic_refuses_real_db(tmp_path):
    """Yayındaki site yalnız sentetik veri sunar: meta.synthetic yoksa model kurulmaz."""
    from defter.timeline import db as cdb
    from defter.site.data import NotSynthetic
    real = cdb.init_db(tmp_path / "gercek.sqlite")
    s = Store(real, Decisions(tmp_path / "d.sqlite"), require_synthetic=True)
    with pytest.raises(NotSynthetic):
        s.model()


def test_require_synthetic_accepts_synth(dbfile, tmp_path):
    assert Store(dbfile, Decisions(tmp_path / "d.sqlite"), require_synthetic=True).meta()["synthetic"]


def test_defter_notes_and_conversations_are_drawn(tmp_path):
    """Defter'in DB'sinde yalnız brain_note / brain_conversation var; site bunları da çizer ('Veri yok' olmaz)."""
    import datetime as dt
    from defter.timeline import db as cdb
    from defter.timeline.ingest import Batch
    path = cdb.init_db(tmp_path / "defter.sqlite")
    long_chat = "**user** · 10:00Z\n\n" + "plan the harbour audit " * 1200
    with cdb.connect(path) as conn:
        batch = Batch(conn, "brain-notes", tmp_path / "vault", "test")
        batch.event("note:topics/bilun", "brain_note", dt.datetime(2026, 11, 2, 9, tzinfo=dt.timezone.utc), title="Bilun",
                    body="Kural motoru.", payload={"note_path": "topics/bilun"})
        chats = Batch(conn, "brain-archive:archive", tmp_path / "archive", "test")
        chats.event("codex:a", "brain_conversation", dt.datetime(2026, 11, 3, 10, tzinfo=dt.timezone.utc),
                    title="Harbour chat", body=long_chat, payload={"brain_ref": "session:archive:codex:a"})
        chats.event("codex:b", "brain_session", dt.datetime(2026, 11, 4, 10, tzinfo=dt.timezone.utc),
                    title="Short", body="hi", payload={"brain_ref": "session:archive:codex:b"})
        conn.commit()
    s = Store(path, Decisions(tmp_path / "d.sqlite"))
    meta = s.meta()
    assert (meta["first"], meta["last"]) == ("2026-11-02", "2026-11-04")
    dens = {b["d"]: b for b in s.density("2026-11-01", "2026-11-30")["buckets"]}
    assert dens["2026-11-02"]["note"] == 1 and dens["2026-11-03"]["convo"] == 1 and dens["2026-11-04"]["convo"] == 1
    nodes = {n["type"]: n for n in s.window("2026-11-01", "2026-11-30")["nodes"] if n["label"] != "Short"}
    assert nodes["note"]["label"] == "Bilun" and nodes["convo"]["label"] == "Harbour chat"
    chat = s.calendar_event(int(nodes["convo"]["id"].split(":")[1]))
    assert chat["kind"] == "brain_conversation" and chat["ref"] == "session:archive:codex:a"
    assert len(chat["body"]) == 12000 < chat["body_chars"]
    note = s.calendar_event(int(nodes["note"]["id"].split(":")[1]))
    assert note["ref"] == "note:topics/bilun" and note["body"] == "Kural motoru." and "payload" not in note


def test_ready_preview_used(tmp_path, monkeypatch):
    from defter.site import server as srv
    monkeypatch.setenv("CFV_DATA", str(tmp_path))
    small = tmp_path / "processed" / "photos" / "small"
    small.mkdir(parents=True)
    (small / "ABCDEF12-3456.jpg").write_bytes(b"\xff\xd8jpg")
    assert srv.ready_preview("ABCDEF12-3456", 240) == small / "ABCDEF12-3456.jpg"
    assert srv.ready_preview("ABCDEF12-3456", 720) is None       # 768'lik yok → üretilecek
    assert srv.ready_preview("../../etc/passwd", 240) is None    # yol dolaşma yok


# ------------------------------------------------------------------ SMS modülü (KULLANILMIYOR, server-sms'e geçti)
from defter.site import sms as smsmod  # noqa: E402

OTP = ["Doğrulama kodunuz: 482913", "Your verification code is 123456", "G-482913 Google doğrulama kodunuzdur.",
       "ŞİFRENİZ 5521", "OTP 12345678 ile işlemi onaylayın", "482913", "G-4829", "123 456 is your code",
       "Parola: 90817 (kimseyle paylaşmayın)", "ONAY KODU 7788"]
NOT_OTP = ["Yarın 1430'da buluşalım mı?", "Kargonuz yola çıktı, takip no 1234567890", "Toplantı onaylandı",
           "Kod yazmayı bitirdim, akşam bakarız", "Merhaba, nasılsın?", "Fatura tutarı 245,90 TL"]


def test_otp_rule():
    for t in OTP:
        assert smsmod.is_otp(t), t
    for t in NOT_OTP:
        assert not smsmod.is_otp(t), t


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


def _rows(d):
    return [json.loads(l) for f in sorted(d.glob("*.jsonl")) for l in f.read_text().splitlines()]


def test_sms_ingest_dedup_otp_reload(tmp_path):
    st, out, clk = tmp_path / "st", tmp_path / "sms", Clock()
    out.mkdir()
    s = smsmod.SmsIngest(st, out, clk)
    msg = {"sender": "+900001112233", "text": "Akşam  yemeğe gel", "received_at": "2026-11-09 21:00"}
    assert s.ingest(msg) == "yazildi"
    assert s.ingest({**msg, "text": " Akşam yemeğe gel "}) == "tekrar"   # boşluk farkı aynı mesaj
    clk.t += 9 * 60
    assert s.ingest(msg) == "tekrar"
    assert s.ingest({**msg, "sender": "+900009998877"}) == "yazildi"     # başka gönderen
    assert s.ingest({"sender": "Banka", "text": OTP[0]}) == "otp"
    assert s.ingest({"sender": "Banka", "text": OTP[0]}) == "otp"
    rows = _rows(out)
    assert len(rows) == 2 and all(OTP[0] not in json.dumps(r, ensure_ascii=False) for r in rows)
    assert set(rows[0]) == {"received_at", "sender", "text", "alindi_utc"}
    assert json.loads((st / "sms-otp-count.json").read_text()) == {smsmod._month(clk.t): 1}
    f = next(out.glob("*.jsonl"))
    assert f.stat().st_mode & 0o777 == 0o600
    # yeniden başlatma: dosyadan yüklenir, 10 dk dolmadan tekrar yazılmaz
    clk.t += 60
    s2 = smsmod.SmsIngest(st, out, clk)
    assert s2.ingest({**msg, "sender": "+900009998877"}) == "tekrar"
    clk.t += 11 * 60
    assert s2.ingest({**msg, "sender": "+900009998877"}) == "yazildi"
    assert len(_rows(out)) == 3
    for bad in ([], {"text": "x"}, {"sender": "", "text": "x"}, {"sender": "a", "text": 5},
                {"sender": "a", "text": "x", "received_at": {"a": 1}}):
        with pytest.raises(ValueError):
            s2.ingest(bad)


@pytest.fixture
def sms_server(store, tmp_path):
    out = tmp_path / "sms"
    out.mkdir()
    s = smsmod.SmsIngest(tmp_path / "st", out)
    app = App(store, authmod.Auth(tmp_path / "st"))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd.server_address[1], s, out
    httpd.shutdown()


@pytest.mark.skip(reason="SMS işi server-sms'e geçti; /ingest/sms cfv-site'a bağlı değil")
def test_sms_http(sms_server, capsys):
    port, s, out = sms_server
    body = json.dumps({"sender": "+900001112233", "text": "gizli-sentetik-metin", "received_at": "dün"})
    hdr = {"Content-Type": "application/json"}
    r, d = req(port, "POST", "/ingest/sms", body, {**hdr, "Authorization": "Bearer x"})
    assert r.status == 503                                            # token dosyası yok → KAPALI
    tok = s.new_token()
    assert tok not in (tmp := s.token_file.read_text()) and len(tmp.strip()) == 64
    assert s.token_file.stat().st_mode & 0o777 == 0o600
    for auth in (None, "Bearer yanlis", tok, "Basic " + tok):
        r, _ = req(port, "POST", "/ingest/sms", body, {**hdr, **({"Authorization": auth} if auth else {})})
        assert r.status == 401, auth
    ok = {**hdr, "Authorization": f"Bearer {tok}"}
    r, d = req(port, "POST", "/ingest/sms", body, ok)                 # Origin yok, çerez yok: kabul
    assert r.status == 200 and json.loads(d) == {"ok": True, "durum": "yazildi"}
    r, d = req(port, "POST", "/ingest/sms", body, ok)
    assert r.status == 200 and json.loads(d)["durum"] == "tekrar"
    r, _ = req(port, "POST", "/ingest/sms", "bozuk{", ok)
    assert r.status == 400
    assert len(_rows(out)) == 1
    # uç site verisine kapı açmaz
    assert req(port, "GET", "/api/meta", headers={"Authorization": f"Bearer {tok}"})[0].status == 401
    log = capsys.readouterr().err
    assert "/ingest/sms 200" in log and "gizli-sentetik-metin" not in log and tok not in log and "900001112233" not in log


def test_record_search_opens_exact_indexed_source(tmp_path):
    import datetime as dt
    from contextlib import closing

    from defter.timeline import db as cdb
    from defter.timeline.ingest import Batch
    from defter.site import record_search

    path = cdb.init_db(tmp_path / "search.sqlite")
    chat_text = ("A long opening line in this conversation.\n" * 350
                 + "🌊 Liman toplantısı için pazartesi kararlaştırıldı.\n" + "more context\n" * 1100)
    with closing(cdb.connect(path)) as conn, conn:
        for kind, day, title, body, payload in (
            ("brain_conversation", 3, "Planning session", chat_text,
             {"brain_ref": "session:example", "source_file": "archive/conversation.md"}),
            ("whatsapp", 2, "Harbour group", "Liman toplantısı ertelendi.", {"sender": "Ayla"}),
            ("brain_note", 1, "Decision", "Liman toplantısı tutanağı.", {"brain_ref": "note:example"}),
            ("email", 4, "Liman toplantısı", "Kimden: owner@example.invalid\nToplantı eki.",
             {"account": "mail@example.invalid", "from": "owner@example.invalid"}),
        ):
            batch = Batch(conn, kind, tmp_path / kind, "test")
            batch.event("fixture", kind, dt.datetime(2026, 11, day, 10, tzinfo=dt.timezone.utc),
                        title=title, body=body, payload=payload)
    store = Store(path, Decisions(tmp_path / "d.sqlite"))
    with closing(store.checked_conn()) as conn:
        hits = record_search.find(conn, "liman toplantisi", "all", "", "", 0)["results"]
        assert [item["kind"] for item in hits] == ["email", "brain_conversation", "whatsapp", "brain_note"]
        mail, task, msg, _note = hits
        assert msg["sender"] == "Ayla"
        assert task["preview"][1] == "Liman toplantısı"
        assert mail["preview"][1] == "Liman toplantısı"
        assert record_search.find(conn, "owner", "email", "", "", 0)["results"][0]["id"] == mail["id"]
        view = record_search.read(conn, mail["id"], mail["key"], "liman", None)
        assert view["from"] == "owner@example.invalid" and view["account"] == "mail@example.invalid"
        assert "".join(view["body"]) == "Toplantı eki."
        # The key names the record: an ID that now belongs to another one never opens it.
        assert record_search.read(conn, mail["id"], task["key"], "liman", None)["id"] == task["id"]
        assert record_search.find(conn, "liman", "note", "2026-11-02", "", 0)["results"] == []
        view = record_search.read(conn, task["id"], task["key"], "liman toplantisi", None)
        assert view["offset"] > 12000 and view["body"][1] == "Liman toplantısı"
        assert view["source"] == "archive/conversation.md" and view["reference"] == "session:example"
        assert record_search.read(conn, task["id"], "stale", "liman", None) is None
        view = record_search.read(conn, msg["id"], msg["key"], "liman", None)
        assert "".join(view["body"]) == "Liman toplantısı ertelendi."
        assert view["sender"] == "Ayla"

    with pytest.raises(NotSynthetic):
        Store(path, Decisions(tmp_path / "d.sqlite"), require_synthetic=True).checked_conn()


def test_links_listed_before_a_refresh_open_the_same_record(tmp_path):
    import datetime as dt
    from contextlib import closing

    from defter.timeline import db as cdb
    from defter.timeline.ingest import Batch
    from defter.site import mail_view, record_search

    path = cdb.init_db(tmp_path / "stale.sqlite")

    def refresh(*kinds):
        # A refresh deletes each source's events and inserts them again, under new row IDs.
        with closing(cdb.connect(path)) as conn, conn:
            for kind in ("brain_note", "email"):
                batch = Batch(conn, kind, tmp_path / kind, "test")
                if kind in kinds:
                    batch.event("fixture", kind, dt.datetime(2026, 11, 1, 10, tzinfo=dt.timezone.utc),
                                title=f"Liman {kind}", body="Liman.")

    store = Store(path, Decisions(tmp_path / "d.sqlite"))

    def listed():
        with closing(store.checked_conn()) as conn:
            return {r["kind"]: r for r in record_search.find(conn, "liman", "all", "", "", 0)["results"]}

    refresh("brain_note", "email")
    before = listed()
    refresh("brain_note", "email")
    after = listed()
    note, mail = before["brain_note"], before["email"]
    assert after["brain_note"]["id"] != note["id"] and after["email"]["id"] != mail["id"]
    with closing(store.checked_conn()) as conn:
        assert record_search.read(conn, note["id"], note["key"], "", None)["id"] == after["brain_note"]["id"]
        assert mail_view.read_mail(conn, mail["id"], mail["key"])["id"] == after["email"]["id"]
        assert mail_view.read_mail(conn, mail["id"], note["key"]) is None  # a note is not mail

    refresh("email")  # the note is gone from its source
    with closing(store.checked_conn()) as conn:
        assert record_search.read(conn, note["id"], note["key"], "", None) is None


def test_mail_view_lists_accounts_filters_searches_and_reads_threads(tmp_path):
    import datetime as dt
    from contextlib import closing

    from defter.timeline import db as cdb
    from defter.timeline.ingest import Batch
    from defter.site import mail_view

    path = cdb.init_db(tmp_path / "mail.sqlite")
    life = tmp_path / "life"
    (life / "gmail").mkdir(parents=True)
    (life / "gmail" / "accounts").write_text(
        "personal personal@example.invalid\n"
        "work work@example.invalid\n"
        "proton me@proton.invalid proton-bridge\n",
        encoding="utf-8",
    )
    (life / "gmail" / "work@example.invalid").mkdir()
    (life / "gmail" / "work@example.invalid" / "state.json").write_text(
        json.dumps({"last_fetch": "2026-12-09T14:20:12+00:00"}), encoding="utf-8"
    )
    with closing(cdb.connect(path)) as conn, conn:
        b1 = Batch(conn, "gmail", life / "gmail" / "personal@example.invalid" / "messages.jsonl", "test")
        b1.event("m1", "email", dt.datetime(2026, 11, 2, 10, tzinfo=dt.timezone.utc), title="Invoice review",
                 body="Kimden: Ali <ali@example.invalid>\nKime: personal@example.invalid\nPlease check SUT rule 12.",
                 payload={"account": "personal@example.invalid", "from": "Ali <ali@example.invalid>",
                          "to": "personal@example.invalid", "labels": ["INBOX"], "thread": "t1", "direction": "in"})
        b2 = Batch(conn, "gmail", life / "gmail" / "work@example.invalid" / "messages.jsonl", "test")
        b2.event("m2", "email", dt.datetime(2026, 11, 3, 9, tzinfo=dt.timezone.utc), title="Hospital demo",
                 body="Kimden: Lead <lead@hospital.invalid>\nKime: work@example.invalid\nLet us meet Tuesday.",
                 payload={"account": "work@example.invalid", "from": "Lead <lead@hospital.invalid>",
                          "to": "work@example.invalid", "labels": ["INBOX", "IMPORTANT"], "thread": "t2", "direction": "in"})
        b2.event("m3", "email", dt.datetime(2026, 11, 3, 11, tzinfo=dt.timezone.utc), title="Re: Hospital demo",
                 body="Kimden: work@example.invalid\nKime: Lead <lead@hospital.invalid>\nConfirmed for Tuesday 14:00.",
                 payload={"account": "work@example.invalid", "from": "work@example.invalid",
                          "to": "Lead <lead@hospital.invalid>", "labels": ["SENT"], "thread": "t2", "direction": "out"})

    store = Store(path, Decisions(tmp_path / "d.sqlite"))
    with closing(store.checked_conn()) as conn:
        listing = mail_view.list_mail(conn, life_dir=life)
        assert [a["account"] for a in listing["accounts"]] == [
            "personal@example.invalid", "work@example.invalid", "me@proton.invalid"
        ]
        by_acct = {a["account"]: a for a in listing["accounts"]}
        assert by_acct["work@example.invalid"]["status"] == "connected"
        assert by_acct["work@example.invalid"]["in_count"] == 1 and by_acct["work@example.invalid"]["out_count"] == 1
        assert by_acct["me@proton.invalid"]["status"] == "pending"
        assert by_acct["me@proton.invalid"]["provider"] == "proton-bridge"
        assert listing["summary"]["accounts_connected"] == 2 and listing["summary"]["accounts_total"] == 3
        assert listing["total_matching"] == 3

        only_work_out = mail_view.list_mail(conn, life_dir=life, account="work@example.invalid", direction="out")
        assert [m["subject"] for m in only_work_out["messages"]] == ["Re: Hospital demo"]

        search_hit = mail_view.list_mail(conn, life_dir=life, query="Tuesday")
        assert search_hit["total_matching"] == 2
        assert search_hit["messages"][0]["preview"][1] == "Tuesday"

        detail = mail_view.read_mail(conn, only_work_out["messages"][0]["id"], only_work_out["messages"][0]["key"], "Tuesday")
        assert detail is not None and len(detail["thread_messages"]) == 2
        assert [m["direction"] for m in detail["thread_messages"]] == ["in", "out"]
        assert mail_view.read_mail(conn, only_work_out["messages"][0]["id"], "wrong-key") is None

        # Synthetic / no-life mode never leaks configured pending accounts from disk
        no_life = mail_view.list_mail(conn, life_dir=None)
        assert {a["account"] for a in no_life["accounts"]} == {"personal@example.invalid", "work@example.invalid"}


def test_connections_overview_reports_sources_and_isolates_synthetic(tmp_path):
    import datetime as dt
    from contextlib import closing

    from defter.timeline import db as cdb
    from defter.timeline.ingest import Batch
    from defter.site import connections

    path = cdb.init_db(tmp_path / "conn.sqlite")
    life = tmp_path / "life"
    (life / "gmail").mkdir(parents=True)
    (life / "whatsapp").mkdir(parents=True)
    (life / "gmail" / "accounts").write_text(
        "personal personal@example.invalid\nproton me@proton.invalid proton-bridge\n",
        encoding="utf-8",
    )
    (life / "whatsapp" / "chat.txt").write_text("dummy\n", encoding="utf-8")
    (life / "me.txt").write_text("Ada\npersonal@example.invalid\n", encoding="utf-8")

    vault = tmp_path / "vault"
    fit = vault / "notes/personal/fitness"
    fit.mkdir(parents=True)
    (fit / "macros-targets.json").write_text(
        json.dumps(dict(kcal_min=1900, kcal_max=2300, maintenance_kcal=2900, protein_min_g=160, protein_max_g=200)),
        encoding="utf-8",
    )
    (fit / "macros.csv").write_text(
        "date,meal,items,kcal,protein_g,carbs_g,fat_g,status,source,note\n"
        "2026-12-08,1,Chicken,700,60,50,20,closed,,\n",
        encoding="utf-8",
    )

    with closing(cdb.connect(path)) as conn, conn:
        b_mail = Batch(conn, "gmail", life / "gmail" / "personal@example.invalid" / "messages.jsonl", "test")
        b_mail.event("m1", "email", dt.datetime(2026, 11, 2, 10, tzinfo=dt.timezone.utc), title="Hello",
                     body="Hi there", payload={"account": "personal@example.invalid", "direction": "in"})
        b_wa = Batch(conn, "whatsapp-export", life / "whatsapp", "test")
        b_wa.event("w1", "whatsapp", dt.datetime(2026, 11, 3, 10, tzinfo=dt.timezone.utc), title="Chat",
                   body="Merhaba", payload={"chat": "Friends"})
        b_notes = Batch(conn, "brain-notes", vault, "test")
        b_notes.event("n1", "brain_note", dt.datetime(2026, 11, 4, 10, tzinfo=dt.timezone.utc), title="Topic",
                      body="Note body", payload={"note_path": "topics/demo"})
        b_chats = Batch(conn, "brain-archive:archive", tmp_path / "archive", "test")
        b_chats.event("c1", "brain_conversation", dt.datetime(2026, 11, 5, 10, tzinfo=dt.timezone.utc), title="Session",
                      body="Prompt", payload={"brain_ref": "session:archive:c1"})

    store = Store(path, Decisions(tmp_path / "d.sqlite"))
    with closing(store.checked_conn()) as conn:
        ov = connections.overview(conn, db_path=path, life_dir=life, vault=vault, pending_matches=2)
        items = {it["id"]: it for g in ov["groups"] for it in g["items"]}
        assert ov["summary"]["total_records"] == 4
        assert ov["summary"]["pending_matches"] == 2
        assert ov["summary"]["identity"] == {"configured": True, "entries": 2}
        assert items["mail"]["status"] == "partial" and len(items["mail"]["subitems"]) == 2
        assert items["whatsapp"]["status"] == "connected" and items["whatsapp"]["count"] == 1
        assert items["notes"]["status"] == "connected" and items["notes"]["count"] == 1
        assert items["ai-chats"]["status"] == "connected" and items["ai-chats"]["count"] == 1
        assert items["macros"]["status"] == "connected" and items["macros"]["count"] == 1
        assert items["photos"]["status"] == "disconnected"
        assert items["calendar"]["status"] == "disconnected"

        # Synthetic mode never reads private life_dir or vault from disk
        syn = connections.overview(conn, db_path=path, life_dir=life, vault=vault, synthetic=True)
        syn_items = {it["id"]: it for g in syn["groups"] for it in g["items"]}
        assert syn["summary"]["identity"] == {"configured": False, "entries": 0}
        assert syn_items["macros"]["status"] == "disconnected"
        assert [s["label"] for s in syn_items["mail"]["subitems"]] == ["personal@example.invalid"]


def test_timeline_hours_person_strip_code_lane_and_self_filter(tmp_path):
    import datetime as dt
    from contextlib import closing

    from defter.timeline import db as cdb
    from defter.timeline.ingest import Batch

    path = cdb.init_db(tmp_path / "tl.sqlite")
    life = tmp_path / "life"
    life.mkdir()
    (life / "me.txt").write_text("Owner Name\nowner@example.invalid\n", encoding="utf-8")

    with closing(cdb.connect(path)) as conn, conn:
        b_gh = Batch(conn, "github", life / "github/commits.jsonl", "test")
        b_gh.event("sha1", "commit", dt.datetime(2026, 12, 8, 10, 5, tzinfo=dt.timezone.utc),
                   title="demo/app: Add feature", body="Add feature",
                   payload={"sha": "sha1", "repo": "demo/app", "actor": "human", "agent": None})
        b_gh.event("sha2", "commit", dt.datetime(2026, 12, 8, 10, 12, tzinfo=dt.timezone.utc),
                   title="demo/app: Refactor", body="Refactor",
                   payload={"sha": "sha2", "repo": "demo/app", "actor": "agent", "agent": "claude"})

        b_mail = Batch(conn, "gmail", life / "gmail/owner/messages.jsonl", "test")
        p_self = b_mail.person("owner@example.invalid", "owner@example.invalid", "email")
        p_other = b_mail.person("friend@example.invalid", "friend@example.invalid", "email")
        p_bot = b_mail.person("noreply@bank.invalid", "Big Bank", "email")
        p_oneway = b_mail.person("news@shop.invalid", "Shop News", "email")
        eid = b_mail.event("m1", "email", dt.datetime(2026, 12, 8, 11, 0, tzinfo=dt.timezone.utc),
                           title="Ping", body="Hi", payload={"account": "owner@example.invalid", "direction": "in"})
        b_mail.link_person(eid, p_self, "recipient")
        b_mail.link_person(eid, p_other, "sender")
        eid_out = b_mail.event("m2", "email", dt.datetime(2026, 12, 8, 11, 30, tzinfo=dt.timezone.utc),
                               title="Re: Ping", body="Sure", payload={"account": "owner@example.invalid", "direction": "out"})
        b_mail.link_person(eid_out, p_self, "sender")
        b_mail.link_person(eid_out, p_other, "recipient")
        eid_bot = b_mail.event("m3", "email", dt.datetime(2026, 12, 8, 12, 0, tzinfo=dt.timezone.utc),
                               title="Statement", body="...", payload={"account": "owner@example.invalid", "direction": "in"})
        b_mail.link_person(eid_bot, p_bot, "sender")
        eid_ow = b_mail.event("m4", "email", dt.datetime(2026, 12, 8, 12, 15, tzinfo=dt.timezone.utc),
                              title="Promo", body="...", payload={"account": "owner@example.invalid", "direction": "in"})
        b_mail.link_person(eid_ow, p_oneway, "sender")

        b_notes = Batch(conn, "brain-notes", tmp_path / "vault", "test")
        b_notes.event("n_dec", "brain_note", dt.datetime(2026, 12, 7, 9, tzinfo=dt.timezone.utc),
                      title="Major architecture decision", body="Details",
                      payload={"brain_ref": "note:n_dec", "note_path": "log/2026/dec", "note_kind": "decision",
                               "topic": "bilun", "note_source": "manual"})
        b_notes.event("n_meal", "brain_note", dt.datetime(2026, 12, 7, 12, tzinfo=dt.timezone.utc),
                      title="Dec 7 meal 1: Whey", body="25g protein",
                      payload={"brain_ref": "note:n_meal", "note_path": "log/2026/meal", "note_kind": "event",
                               "topic": "fitness", "note_source": "manual"})

        b_ms = Batch(conn, "brain-milestones", tmp_path / "vault/notes/milestones.yaml", "test")
        ms_id = b_ms.event("milestone:2026-10-24:win", "milestone", dt.datetime(2026, 10, 24, 0, tzinfo=dt.timezone.utc),
                           title="Hackathon 1st", body="Won first",
                           payload={"category": "win", "milestone": True, "note_ref": "note:log/2026/dec"})
        b_ms.event("era:demo", "era", dt.datetime(2026, 5, 1, 0, tzinfo=dt.timezone.utc),
                   title="Demo Era", body="Main build",
                   payload={"era_id": "demo", "category": "work", "end_date": "2026-12-09"})

    store = Store(path, Decisions(tmp_path / "d.sqlite"), life_dir=life)
    meta = store.meta()
    assert meta["lanes"]["code"] == 2 and meta["lanes"]["email"] == 4

    dens = store.density("2026-12-07", "2026-12-09")
    by_d = {b["d"]: b for b in dens["buckets"]}
    assert by_d["2026-12-08"]["code"] == 2 and by_d["2026-12-08"]["email"] == 4

    # Self (me.txt), noreply bot, and 1-way inbound-only sender all hidden; 2-way human friend shown
    win = store.window("2026-12-01", "2026-12-10")
    people_nodes = [n for n in win["nodes"] if n["type"] == "person"]
    assert [n["label"] for n in people_nodes] == ["friend"]

    # Macro zoom (>90d): only Tier 1 milestones & eras (meal logs & Tier-2 decisions hidden)
    win_year = store.window("2026-01-01", "2026-12-10")
    assert [e["title"] for e in win_year["eras"]] == ["Demo Era"]
    assert [m["title"] for m in win_year["milestones"]] == ["Hackathon 1st"]

    # Meso/micro zoom (<=90d): includes manual decision, still excludes meal logs
    ms_titles = [m["title"] for m in win["milestones"]]
    assert "Major architecture decision" in ms_titles
    assert "Dec 7 meal 1: Whey" not in ms_titles

    # Milestone detail resolves linked brain_note
    ev = store.calendar_event(ms_id)
    assert ev is not None and ev["category"] == "win" and ev["linked_title"] == "Major architecture decision"

    friend_cid = people_nodes[0]["id"].split(":")[1]
    strip = store.person_strip(friend_cid, "2026-12-01", "2026-12-10")
    assert strip is not None and strip["buckets"] == [{"d": "2026-12-08", "total": 2, "email": 2}]

    hrs = store.hours("2026-12-07", "2026-12-09")
    code_blocks = [b for b in hrs["blocks"] if b["lane"] == "code"]
    assert len(code_blocks) == 1 and code_blocks[0]["n"] == 2
    assert code_blocks[0]["human"] == 1 and code_blocks[0]["agent"] == 1

    with pytest.raises(ValueError):
        store.hours("2026-12-01", "2026-12-20")


def test_note_log_filters_facets_and_conversation_links(tmp_path):
    import datetime as dt
    from contextlib import closing

    from defter.timeline import db as cdb
    from defter.timeline.ingest import Batch
    from defter.site import record_search

    cited = "conversations/claude-code/2026/11/20261110-1606-aaaa.md"
    missing = "conversations/codex/2026/11/20261111-0900-bbbb.md"
    path = cdb.init_db(tmp_path / "notes.sqlite")
    with closing(cdb.connect(path)) as conn, conn:
        chats = Batch(conn, "brain-archive:archive", tmp_path / "archive/conversations", "test")
        chat_id = chats.event("claude-code:aaaa", "brain_conversation", dt.datetime(2026, 11, 10, 13, tzinfo=dt.timezone.utc),
                              title="Bilun planning", body="We planned the pilot.",
                              payload={"brain_ref": "session:archive:claude-code:aaaa", "archive_path": cited})
        # An older export whose path ends the same way: the archive root keeps it apart.
        older = Batch(conn, "brain-legacy:legacy", tmp_path / "archive/legacy", "test")
        older_id = older.event("path:old", "brain_conversation", dt.datetime(2025, 1, 1, tzinfo=dt.timezone.utc),
                               title="Old export", body="Old text.",
                               payload={"brain_ref": "session:legacy:old", "archive_path": "legacy/" + cited})
        notes = Batch(conn, "brain-notes", tmp_path / "vault", "test")

        def note(name, day, origin, kind, topic, body="Details.", conversation=None):
            payload = {"brain_ref": f"note:{name}", "note_path": f"log/2026/{name}", "note_origin": origin,
                       "note_kind": kind, "topic": topic}
            if conversation:
                payload["source_conversation"] = conversation
            notes.event(name, "brain_note", dt.datetime(2026, 11, day, 10, tzinfo=dt.timezone.utc),
                        title=f"Note {name}", body=body, payload=payload)

        for day, kind in enumerate(("fact", "lesson", "fact", "event", "fact", "lesson", "fact"), start=1):
            note(f"d{day}", day, "distilled", kind, "defter" if day == 7 else "bilun", conversation=cited)
        note("lost", 8, "distilled", "fact", "bilun", conversation=missing)
        note("agent", 9, "agent", "decision", "fitness")
        note("hand", 10, "manual", "decision", "bilun", body="Liman toplantısı kararı.")
        notes.event("path:topics/bilun", "brain_note", dt.datetime(2026, 11, 11, tzinfo=dt.timezone.utc),
                    title="Bilun", body="Curated page.", payload={"brain_ref": "note:topics/bilun", "note_path": "topics/bilun"})

    def counts(result, facet):
        return {f["value"]: f["count"] for f in result["facets"][facet]}

    store = Store(path, Decisions(tmp_path / "d.sqlite"))
    with closing(store.checked_conn()) as conn:
        find = lambda query="", page=0, **filters: record_search.find_notes(conn, query, "brain", "log", page, filters)
        everything = find()
        assert everything["total"] == 10 and len(everything["results"]) == 10
        assert counts(everything, "origin") == {"distilled": 8, "agent": 1, "manual": 1}
        assert counts(everything, "topic") == {"bilun": 8, "defter": 1, "fitness": 1}
        first = everything["results"][0]
        assert (first["note_origin"], first["note_kind"], first["topic"]) == ("manual", "decision", "bilun")

        distilled = find(origin="distilled")
        assert distilled["total"] == 8 and {r["note_origin"] for r in distilled["results"]} == {"distilled"}
        # A facet ignores its own filter, so every origin still shows what choosing it would list.
        assert counts(distilled, "origin") == {"distilled": 8, "agent": 1, "manual": 1}
        assert counts(distilled, "kind") == {"fact": 5, "lesson": 2, "event": 1}
        assert [r["title"] for r in find(origin="agent")["results"]] == ["Note agent"]
        assert find(kind="decision")["total"] == 2
        assert find(topic="fitness")["total"] == 1
        assert [r["title"] for r in find(origin="distilled", topic="defter")["results"]] == ["Note d7"]
        assert find("liman toplantisi")["total"] == 1
        assert find(origin="all", kind="", topic="all")["total"] == 10
        assert "facets" not in find(page=1) and "total" not in find(page=1)

        by_chat = find(conversation=cited)
        assert by_chat["total"] == 7
        assert by_chat["conversation"]["id"] == chat_id and by_chat["conversation"]["title"] == "Bilun planning"
        assert find(conversation=missing)["conversation"] is None

        for filters in ({"origin": "bogus"}, {"kind": "Decision"}, {"topic": "x" * 301}, {"colour": "red"}):
            with pytest.raises(ValueError):
                find(**filters)
        with pytest.raises(ValueError):
            record_search.find_notes(conn, "", "all", "active", 0, {"origin": "distilled"})

        # Both directions: a distilled note opens its conversation, the conversation lists its newest five notes.
        d1 = next(r for r in distilled["results"] if r["title"] == "Note d1")
        view = record_search.read(conn, d1["id"], d1["key"], "", None)
        source = view["source_conversation"]
        assert source["path"] == cited and source["record"]["id"] == chat_id
        assert record_search.read(conn, chat_id, source["record"]["key"], "", None)["kind"] == "brain_conversation"
        lost = next(r for r in distilled["results"] if r["title"] == "Note lost")
        assert record_search.read(conn, lost["id"], lost["key"], "", None)["source_conversation"] == {
            "path": missing, "record": None}

        chat = record_search.read(conn, chat_id, source["record"]["key"], "", None)["distilled_notes"]
        assert chat["path"] == cited and chat["total"] == 7
        assert [n["title"] for n in chat["items"]] == ["Note d7", "Note d6", "Note d5", "Note d4", "Note d3"]
        old = record_search.find(conn, "old text", "chat", "", "", 0)["results"][0]
        assert old["id"] == older_id
        assert record_search.read(conn, older_id, old["key"], "", None)["distilled_notes"]["total"] == 0

    with running_server(store, tmp_path) as port:
        response, _ = login(port)
        headers = {"Cookie": response.getheader("Set-Cookie").split(";", 1)[0]}
        response, body = req(port, "GET", "/api/notes?" + urlencode(
            {"view": "log", "source": "brain", "origin": "distilled", "kind": "all", "topic": "all", "conversation": ""}),
            headers=headers)
        assert response.status == 200 and json.loads(body)["total"] == 8
        for query in ({"view": "active", "origin": "distilled"}, {"view": "log", "kind": "nope"}):
            response, _ = req(port, "GET", "/api/notes?" + urlencode(query), headers=headers)
            assert response.status == 400


def test_notes_files_view_separates_asset_cards_from_active_notes(tmp_path):
    from contextlib import closing
    import datetime as dt
    from defter.timeline import db as cdb
    from defter.timeline.ingest import Batch
    from defter.site import record_search

    path = cdb.init_db(tmp_path / "files_view.sqlite")
    with closing(cdb.connect(path)) as conn, conn:
        notes = Batch(conn, "brain-notes", tmp_path / "vault", "test")
        notes.event("path:personal/dating", "brain_note", dt.datetime(2026, 10, 19, tzinfo=dt.timezone.utc),
                    title="Dating & Relationships", body="Curated personal page.",
                    payload={"brain_ref": "note:personal/dating", "note_path": "personal/dating"})
        notes.event("path:files/cv-pdf", "brain_note", dt.datetime(2026, 12, 16, tzinfo=dt.timezone.utc),
                    title="Safa CV PDF", body="Asset card.",
                    payload={"brain_ref": "note:files/cv-pdf", "note_path": "files/cv-pdf"})
    store = Store(path, Decisions(tmp_path / "d.sqlite"))
    with closing(store.checked_conn()) as conn:
        active = record_search.find_notes(conn, "", "brain", "active", 0)["results"]
        files = record_search.find_notes(conn, "", "brain", "files", 0)["results"]
        assert [r["title"] for r in active] == ["Dating & Relationships"]
        assert [r["title"] for r in files] == ["Safa CV PDF"]


def test_conversations_browse_filters_facets_and_turn_parsing(tmp_path):
    import datetime as dt
    from contextlib import closing
    from defter.timeline import db as cdb
    from defter.timeline.ingest import Batch
    from defter.site import record_search

    cited = "conversations/claude-code/2026/12/20261210-0900-aaaa.md"
    modern_body = (
        "\n# Pilot review\n\n"
        "**user** · 09:00Z\n\nCheck the rule count.\n\n"
        "**assistant** · 09:00Z\n\n- `Bash` — ls -la\n\n"
        "**assistant** · 09:00Z\n\n- `Read` — rules.py\n\n"
        "**assistant** · 09:01Z\n\nThere are **47 rules**.\n"
    )
    legacy_body = (
        "\n**User** (2025-11-22 1:29 PM): How does macro inflation affect ratios?\n\n"
        "**Assistant** (2025-11-22 1:30 PM): Nominal ratios expand under inflation.\n"
    )
    plain_body = "\n# Raw note\n\nNo speaker markers in this old transcript.\n"

    path = cdb.init_db(tmp_path / "convos.sqlite")
    with closing(cdb.connect(path)) as conn, conn:
        chats = Batch(conn, "brain-archive:archive", tmp_path / "archive/conversations", "test")
        cc_id = chats.event(
            "claude-code:aaaa", "brain_conversation", dt.datetime(2026, 12, 10, 9, tzinfo=dt.timezone.utc),
            title="Pilot review", body=modern_body,
            payload={"brain_ref": "session:archive:claude-code:aaaa", "archive_path": cited, "model": "claude-opus-5-5"},
        )
        chats.event(
            "antigravity:bbbb", "brain_conversation", dt.datetime(2026, 12, 12, 11, tzinfo=dt.timezone.utc),
            title="HW4 review", body=plain_body,
            payload={"brain_ref": "session:archive:antigravity:bbbb",
                     "archive_path": "conversations/antigravity/2026/12/20261212-1100-bbbb.md"},
        )
        legacy = Batch(conn, "brain-legacy:legacy", tmp_path / "archive/legacy", "test")
        leg_id = legacy.event(
            "path:chatgpt-1", "brain_conversation", dt.datetime(2025, 11, 22, 13, tzinfo=dt.timezone.utc),
            title="Inflation ratios", body=legacy_body,
            payload={"brain_ref": "session:legacy:chatgpt-1", "harness": "chatgpt",
                     "archive_path": "legacy/conversations/chatgpt/2025-11-22.md"},
        )
        notes = Batch(conn, "brain-notes", tmp_path / "vault", "test")
        for idx in (1, 2):
            notes.event(
                f"d{idx}", "brain_note", dt.datetime(2026, 12, 10, 12, tzinfo=dt.timezone.utc),
                title=f"Distilled {idx}", body="Extracted fact.",
                payload={"brain_ref": f"note:d{idx}", "note_path": f"distillations/2026/d{idx}",
                         "note_origin": "distilled", "note_kind": "fact", "topic": "bilun",
                         "source_conversation": cited},
            )

    def facet_map(res, name):
        return {f["value"]: f["count"] for f in res["facets"][name]}

    store = Store(path, Decisions(tmp_path / "d.sqlite"))
    with closing(store.checked_conn()) as conn:
        all_res = record_search.find_conversations(conn)
        assert all_res["total"] == 3 and all_res["next"] is None
        assert [r["title"] for r in all_res["results"]] == ["HW4 review", "Pilot review", "Inflation ratios"]
        assert facet_map(all_res, "harness") == {"antigravity": 1, "chatgpt": 1, "claude-code": 1}
        assert facet_map(all_res, "distilled") == {"yes": 1, "no": 2}

        by_title = {r["title"]: r for r in all_res["results"]}
        assert by_title["Pilot review"]["harness"] == "claude-code"
        assert by_title["Pilot review"]["model"] == "claude-opus-5-5"
        assert by_title["Pilot review"]["distilled_count"] == 2
        assert "Check the rule count." in "".join(by_title["Pilot review"]["preview"])
        assert by_title["Inflation ratios"]["harness"] == "chatgpt"
        assert by_title["Inflation ratios"]["distilled_count"] == 0

        only_dist = record_search.find_conversations(conn, distilled="yes")
        assert only_dist["total"] == 1 and only_dist["results"][0]["id"] == cc_id
        # Distilled facet ignores its own filter; harness facet respects distilled=yes.
        assert facet_map(only_dist, "distilled") == {"yes": 1, "no": 2}
        assert facet_map(only_dist, "harness") == {"claude-code": 1}

        only_chatgpt = record_search.find_conversations(conn, harness="chatgpt")
        assert only_chatgpt["total"] == 1 and only_chatgpt["results"][0]["id"] == leg_id
        assert facet_map(only_chatgpt, "harness") == {"antigravity": 1, "chatgpt": 1, "claude-code": 1}

        q_res = record_search.find_conversations(conn, query="47 rules")
        assert q_res["total"] == 1 and q_res["results"][0]["id"] == cc_id
        assert record_search.find_conversations(conn, start="2026-12-11")["total"] == 1

        # Turn parsing: modern with merged consecutive tool calls, legacy, and plain fallback.
        cc_view = record_search.read(conn, cc_id, by_title["Pilot review"]["key"], "", None)
        assert [t["role"] for t in cc_view["turns"]] == ["user", "tools", "assistant"]
        assert len(cc_view["turns"][1]["lines"]) == 2
        assert "<strong>47 rules</strong>" in cc_view["turns"][2]["html"]

        leg_view = record_search.read(conn, leg_id, by_title["Inflation ratios"]["key"], "", None)
        assert [t["role"] for t in leg_view["turns"]] == ["user", "assistant"]
        assert leg_view["turns"][0]["time"] == "2025-11-22 1:29 PM"

        plain_view = record_search.read(conn, by_title["HW4 review"]["id"], by_title["HW4 review"]["key"], "", None)
        assert "turns" not in plain_view

        for kwargs in ({"harness": "../etc"}, {"distilled": "maybe"}, {"start": "2026-12-10", "end": "2026-12-01"}):
            with pytest.raises(ValueError):
                record_search.find_conversations(conn, **kwargs)

    with running_server(store, tmp_path) as port:
        r, _ = login(port)
        headers = {"Cookie": r.getheader("Set-Cookie").split(";", 1)[0]}
        r, body = req(port, "GET", "/api/conversations?distilled=yes", headers=headers)
        assert r.status == 200 and json.loads(body)["total"] == 1
        r, _ = req(port, "GET", "/api/conversations?distilled=bogus", headers=headers)
        assert r.status == 400
