"""Unified overview of every personal data source connected (or connectable) to Defter."""
from __future__ import annotations

import csv
import datetime as dt
import json
import sqlite3
from pathlib import Path

from defter.site import macros, mail_view, source_cards

PROVIDER_LABEL = {
    "gmail": "Gmail / Workspace",
    "proton-bridge": "Proton Bridge",
    "export": "Dışa aktarım",
    "imap": "IMAP",
}


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _iso_mtime(path: Path | None) -> str | None:
    if path is None or not path.exists():
        return None
    try:
        return dt.datetime.fromtimestamp(path.stat().st_mtime, tz=dt.timezone.utc).isoformat()
    except OSError:
        return None


def _dir_files(folder: Path | None, exts: tuple[str, ...]) -> list[Path]:
    if folder is None or not folder.is_dir():
        return []
    out = []
    for p in folder.iterdir():
        if p.is_file() and (not exts or p.suffix.lower() in exts):
            out.append(p)
    return sorted(out)


def _event_stats(conn: sqlite3.Connection, where: str, args: tuple = ()) -> dict:
    row = conn.execute(
        f"""SELECT COUNT(*) AS n,
                   MIN(e.local_date) AS first_day,
                   MAX(e.local_date) AS last_day,
                   MAX(COALESCE(s.snapshot, s.imported_at)) AS updated_at
            FROM event e
            JOIN source s ON s.id = e.source_id
            WHERE {where}""",
        args,
    ).fetchone()
    return {
        "count": int(row["n"] or 0),
        "first": row["first_day"],
        "last": row["last_day"],
        "updated_at": row["updated_at"],
    }


def _identity_info(life_dir: Path | None) -> dict:
    if life_dir is None:
        return {"configured": False, "entries": 0}
    me = life_dir / "me.txt"
    if not me.is_file():
        return {"configured": False, "entries": 0}
    lines = [
        ln.strip()
        for ln in me.read_text(encoding="utf-8", errors="replace").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    return {"configured": bool(lines), "entries": len(lines)}


def _embeddings_info(conn: sqlite3.Connection, tables: set[str]) -> dict:
    if "passage" not in tables or "embedding" not in tables:
        return {"passages": 0, "embedded": 0, "model": None, "pct": 0.0}
    passages = int(conn.execute("SELECT COUNT(*) FROM passage").fetchone()[0] or 0)
    distinct_hashes = int(conn.execute("SELECT COUNT(DISTINCT hash) FROM passage").fetchone()[0] or 0)
    row = conn.execute(
        """SELECT e.model, COUNT(DISTINCT p.hash) AS n
           FROM passage p
           JOIN embedding e ON e.hash = p.hash
           GROUP BY e.model
           ORDER BY n DESC
           LIMIT 1"""
    ).fetchone()
    embedded = int(row["n"] or 0) if row else 0
    model = str(row["model"]) if row and row["model"] else None
    denom = distinct_hashes or passages
    pct = round((embedded / denom) * 100.0, 1) if denom else 0.0
    return {"passages": distinct_hashes, "embedded": embedded, "model": model, "pct": pct}


def _mail_item(conn: sqlite3.Connection, life_dir: Path | None) -> dict:
    accounts = mail_view.account_summaries(conn, life_dir)
    total = sum(a["total"] for a in accounts)
    connected = sum(1 for a in accounts if a["status"] == "connected")
    first_days = [a["first"] for a in accounts if a["first"]]
    last_days = [a["last"] for a in accounts if a["last"]]
    fetches = [a["last_fetch"] for a in accounts if a["last_fetch"]]

    if connected and connected == len(accounts):
        status = "connected"
    elif connected > 0:
        status = "partial"
    elif accounts:
        status = "pending"
    else:
        status = "disconnected"

    subitems = []
    for a in accounts:
        provider = PROVIDER_LABEL.get(a["provider"], a["provider"])
        val = f"{a['total']:,}".replace(",", ".") + " e-posta" if a["total"] else "henüz eşlenmedi"
        meta_parts = [provider]
        if a["first"] and a["last"]:
            meta_parts.append(f"{a['first']} → {a['last']}")
        subitems.append({
            "label": a["account"],
            "value": val,
            "status": a["status"],
            "meta": " · ".join(meta_parts),
        })

    if accounts:
        detail = f"{connected} / {len(accounts)} hesap bağlı"
    else:
        detail = "Henüz yapılandırılmış e-posta hesabı yok"

    pending_any = any(a["status"] != "connected" for a in accounts)
    setup = None
    if status in ("disconnected", "pending", "partial") or pending_any:
        setup = (
            "Gmail/Workspace için data/private/life/gmail/accounts dosyasına hesap ekleyip "
            "şifreyi secret-tool ile anahtarlığa kaydedin; Proton Mail için Proton Bridge (127.0.0.1:1143) "
            "veya data/private/life/mail/<adres>/ dışa aktarımını kullanın."
        )

    return {
        "id": "mail",
        "name": "E-posta",
        "status": status,
        "count": total,
        "unit": "e-posta",
        "first": min(first_days) if first_days else None,
        "last": max(last_days) if last_days else None,
        "updated_at": max(fetches) if fetches else None,
        "detail": detail,
        "tab": "mail",
        "filter": None,
        "subitems": subitems,
        "setup": setup,
    }


def _whatsapp_item(conn: sqlite3.Connection, life_dir: Path | None) -> dict:
    st = _event_stats(conn, "e.kind = 'whatsapp'")
    wa_dir = life_dir / "whatsapp" if life_dir else None
    files = _dir_files(wa_dir, (".txt", ".zip"))
    web_file = wa_dir / "web-sync.jsonl" if wa_dir else None
    web_state_file = wa_dir / "web-sync-state.json" if wa_dir else None
    has_web = bool(web_file and web_file.is_file() and web_file.stat().st_size > 0)
    web_synced_at = None
    if web_state_file and web_state_file.is_file():
        try:
            web_synced_at = json.loads(web_state_file.read_text(encoding="utf-8")).get("syncedAt")
        except (OSError, ValueError):
            web_synced_at = None
    chats = int(
        conn.execute(
            "SELECT COUNT(DISTINCT json_extract(payload, '$.chat')) FROM event WHERE kind = 'whatsapp'"
        ).fetchone()[0]
        or 0
    )
    status = "connected" if st["count"] > 0 else ("pending" if (files or has_web) else "disconnected")
    parts = []
    if chats:
        parts.append(f"{chats} sohbet")
    if has_web:
        parts.append("WhatsApp Web eklentisi")
    if files:
        parts.append(f"{len(files)} dışa aktarım dosyası")
    detail = " · ".join(parts) if parts else "WhatsApp eşitlemesi bulunamadı"
    candidates = [x for x in (st["updated_at"], web_synced_at, _iso_mtime(web_file)) if x]
    candidates.extend(_iso_mtime(f) for f in files if _iso_mtime(f))
    updated = max(candidates) if candidates else None
    return {
        "id": "whatsapp",
        "name": "WhatsApp",
        "status": status,
        "count": st["count"],
        "unit": "mesaj",
        "first": st["first"],
        "last": st["last"],
        "updated_at": updated,
        "detail": detail,
        "tab": "records" if st["count"] else None,
        "filter": "whatsapp" if st["count"] else None,
        "subitems": [],
        "setup": (
            "extensions/whatsapp-web Chrome eklentisini chrome://extensions üzerinden yükleyip "
            "web.whatsapp.com sekmesinden otomatik eşitleyin; ya da WhatsApp > Sohbeti dışa aktar "
            "dosyalarını data/private/life/whatsapp/ klasörüne bırakın."
        ),
    }


def _calendar_item(conn: sqlite3.Connection, life_dir: Path | None) -> dict:
    st = _event_stats(conn, "e.kind = 'calendar'")
    files = _dir_files(life_dir / "calendar" if life_dir else None, (".ics",))
    status = "connected" if st["count"] > 0 else ("pending" if files else "disconnected")
    detail = f"{len(files)} .ics takvim dosyası" if files else (
        "Takvim etkinlikleri indekslendi" if st["count"] else "Henüz takvim bağlanmadı"
    )
    return {
        "id": "calendar",
        "name": "Google Takvim",
        "status": status,
        "count": st["count"],
        "unit": "etkinlik",
        "first": st["first"],
        "last": st["last"],
        "updated_at": st["updated_at"],
        "detail": detail,
        "tab": "tl" if st["count"] else None,
        "filter": None,
        "subitems": [],
        "setup": (
            "Google Takeout'tan Calendar (.ics) dışa aktarıp defter life-unpack <takeout.zip> "
            "ile data/private/life/calendar/ klasörüne alın."
        ),
    }


def _contacts_item(conn: sqlite3.Connection, life_dir: Path | None) -> dict:
    aliases = int(
        conn.execute("SELECT COUNT(*) FROM person_alias WHERE source_kind = 'contacts'").fetchone()[0] or 0
    )
    files = _dir_files(life_dir / "contacts" if life_dir else None, (".vcf",))
    status = "connected" if aliases > 0 else ("pending" if files else "disconnected")
    detail = f"{len(files)} .vcf rehber dosyası" if files else (
        "Kişi eşleştirme için bağlı" if aliases else "Henüz Google Kişiler (.vcf) eklenmedi"
    )
    return {
        "id": "contacts",
        "name": "Google Kişiler",
        "status": status,
        "count": aliases,
        "unit": "kişi",
        "first": None,
        "last": None,
        "updated_at": max((_iso_mtime(f) or "" for f in files), default="") or None,
        "detail": detail,
        "tab": "mx" if aliases else None,
        "filter": None,
        "subitems": [],
        "setup": (
            "Google Takeout'tan Contacts (.vcf) indirip defter life-unpack <takeout.zip> "
            "çalıştırın; e-posta ve WhatsApp kişilerini otomatik eşleştirir."
        ),
    }


def _notes_item(conn: sqlite3.Connection, tables: set[str]) -> dict:
    st = _event_stats(conn, "e.kind IN ('brain_note', 'note')")
    refs = (
        int(conn.execute("SELECT COUNT(*) FROM brain_reference WHERE ref LIKE 'note:%'").fetchone()[0] or 0)
        if "brain_reference" in tables
        else 0
    )
    status = "connected" if st["count"] > 0 else "disconnected"
    detail = f"{refs:,} indeksli not referansı".replace(",", ".") if refs else (
        "Vault notları indekslendi" if st["count"] else "Not kaynağı bulunamadı"
    )
    return {
        "id": "notes",
        "name": "Second Brain Notları",
        "status": status,
        "count": st["count"],
        "unit": "not",
        "first": st["first"],
        "last": st["last"],
        "updated_at": st["updated_at"],
        "detail": detail,
        "tab": "notes" if st["count"] else None,
        "filter": "brain" if st["count"] else None,
        "subitems": [],
        "setup": "defter refresh --vault <repo> ile Markdown notlarınızı indeksleyin.",
    }


def _keep_item(conn: sqlite3.Connection) -> dict:
    st = _event_stats(conn, "e.kind='keep_note'")
    connected = bool(st["count"])
    return {
        "id": "keep",
        "name": "Google Keep",
        "status": "connected" if connected else "disconnected",
        "count": st["count"],
        "unit": "not",
        "updated_at": st["updated_at"],
        "detail": "Yerel anlık kopya" if connected else "Henüz not aktarılmadı",
        "tab": "notes" if connected else None,
        "filter": "keep" if connected else None,
        "subitems": [],
        "setup": "Bir Google Keep Takeout arşivini life-unpack ile aktarın ve yerel indeksi yenileyin.",
    }


def _ai_chats_item(conn: sqlite3.Connection) -> dict:
    st = _event_stats(conn, "e.kind IN ('brain_conversation', 'brain_session')")
    rows = conn.execute(
        """SELECT s.kind, COUNT(*) AS n, MIN(e.local_date) AS first_day, MAX(e.local_date) AS last_day
           FROM event e
           JOIN source s ON s.id = e.source_id
           WHERE e.kind IN ('brain_conversation', 'brain_session')
           GROUP BY s.kind
           ORDER BY n DESC"""
    ).fetchall()
    subitems = []
    for r in rows:
        sk = str(r["kind"])
        if sk.startswith("brain-archive"):
            lbl = "Aktif ajan oturumları (Claude Code, Codex, Antigravity, Muse)"
        elif sk.startswith("brain-legacy"):
            lbl = "Eski sohbet arşivi (Claude Web, ChatGPT, Hermes, Cursor)"
        else:
            lbl = sk
        meta = f"{r['first_day']} → {r['last_day']}" if r["first_day"] and r["last_day"] else None
        subitems.append({
            "label": lbl,
            "value": f"{int(r['n']):,}".replace(",", ".") + " sohbet",
            "status": "connected",
            "meta": meta,
        })
    status = "connected" if st["count"] > 0 else "disconnected"
    detail = f"{len(rows)} arşiv kaynağından birleştirildi" if rows else "AI sohbet arşivi bağlı değil"
    return {
        "id": "ai-chats",
        "name": "AI Sohbet Arşivi",
        "status": status,
        "count": st["count"],
        "unit": "sohbet",
        "first": st["first"],
        "last": st["last"],
        "updated_at": st["updated_at"],
        "detail": detail,
        "tab": "records" if st["count"] else None,
        "filter": "chat" if st["count"] else None,
        "subitems": subitems,
        "setup": "defter refresh --archive <dir> --legacy <dir> ile sohbet arşivini bağlayın.",
    }


def _github_item(conn: sqlite3.Connection, life_dir: Path | None) -> dict:
    st = _event_stats(conn, "e.kind = 'commit'")
    state_path = (life_dir / "github" / "state.json") if life_dir else None
    last_sync = None
    login = None
    if state_path and state_path.is_file():
        try:
            raw = json.loads(state_path.read_text(encoding="utf-8"))
            last_sync = raw.get("last_sync")
            login = raw.get("login")
        except (OSError, ValueError):
            pass

    repos = conn.execute(
        """SELECT COALESCE(json_extract(payload, '$.repo'), 'git') AS repo,
                  COUNT(*) AS n,
                  SUM(CASE WHEN json_extract(payload, '$.actor') = 'agent' THEN 1 ELSE 0 END) AS agent_n,
                  MIN(local_date) AS first_day,
                  MAX(local_date) AS last_day
           FROM event
           WHERE kind = 'commit'
           GROUP BY repo
           ORDER BY n DESC, repo ASC"""
    ).fetchall()
    total_repos = len(repos)
    agent_total = sum(int(r["agent_n"] or 0) for r in repos)
    human_total = max(0, st["count"] - agent_total)

    subitems = []
    for r in repos[:5]:
        n = int(r["n"] or 0)
        an = int(r["agent_n"] or 0)
        meta_bits = []
        if an:
            meta_bits.append(f"{n - an} insan · {an} ajan")
        if r["first_day"] and r["last_day"]:
            meta_bits.append(f"{r['first_day']} → {r['last_day']}")
        subitems.append({
            "label": str(r["repo"]),
            "value": f"{n:,}".replace(",", ".") + " commit",
            "status": "connected",
            "meta": " · ".join(meta_bits) if meta_bits else None,
        })

    status = "connected" if st["count"] > 0 else ("pending" if last_sync else "disconnected")
    if st["count"] > 0:
        parts = [f"{total_repos} depo", f"{human_total:,} insan · {agent_total:,} ajan".replace(",", ".")]
        if login:
            parts.insert(0, f"@{login}")
        detail = " · ".join(parts)
    else:
        detail = "GitHub ve yerel git commit'leri henüz bağlanmadı"

    return {
        "id": "github",
        "name": "GitHub & Git Commit'leri",
        "status": status,
        "count": st["count"],
        "unit": "commit",
        "first": st["first"],
        "last": st["last"],
        "updated_at": last_sync or st["updated_at"],
        "detail": detail,
        "tab": "tl" if st["count"] else None,
        "filter": None,
        "subitems": subitems,
        "setup": None if st["count"] > 0 else (
            "defter github-sync --life data/private/life çalıştırıp defter refresh --life ile "
            "GitHub ve yerel git commit'lerinizi zaman çizgisine ekleyin."
        ),
    }


def _embeddings_item(emb: dict) -> dict:
    passages, embedded, model, pct = emb["passages"], emb["embedded"], emb["model"], emb["pct"]
    if passages > 0 and embedded >= passages:
        status = "connected"
    elif embedded > 0:
        status = "partial"
    else:
        status = "disconnected"
    remaining = max(0, passages - embedded)
    if passages == 0:
        detail = "Henüz vektörlenecek pasaj yok"
    elif remaining == 0:
        detail = f"{model or 'vektör modeli'} · %100 kapsam"
    else:
        detail = f"{model or 'vektör modeli'} · %{pct:g} ({remaining:,} pasaj bekliyor)".replace(",", ".")
    return {
        "id": "embeddings",
        "name": "Anlamsal Arama (Vektörler)",
        "status": status,
        "count": embedded,
        "unit": "pasaj",
        "first": None,
        "last": None,
        "updated_at": None,
        "detail": detail,
        "tab": None,
        "filter": None,
        "subitems": [],
        "setup": (
            "Yerel Ollama (bge-m3) açıkken defter embed --db data/private/processed/cfv.sqlite "
            "çalıştırarak eksik pasajları vektörleyin."
        ),
    }


def _macros_item(vault: Path | None) -> dict:
    if vault is None:
        return {
            "id": "macros",
            "name": "Makrolar & Beslenme",
            "status": "disconnected",
            "count": 0,
            "unit": "gün",
            "first": None,
            "last": None,
            "updated_at": None,
            "detail": "Örnek veri modunda kapalı",
            "tab": None,
            "filter": None,
            "subitems": [],
            "setup": None,
        }
    ledger = vault / "notes/personal/fitness/macros.csv"
    try:
        data = macros.read(vault)
    except (OSError, ValueError, KeyError, TypeError, csv.Error):
        return {
            "id": "macros",
            "name": "Makrolar & Beslenme",
            "status": "disconnected",
            "count": 0,
            "unit": "gün",
            "first": None,
            "last": None,
            "updated_at": _iso_mtime(ledger),
            "detail": "macros.csv veya hedefler bulunamadı",
            "tab": None,
            "filter": None,
            "subitems": [],
            "setup": "BRAIN_REPO altında notes/personal/fitness/macros.csv ve macros-targets.json dosyalarını tutun.",
        }
    days = data.get("days") or []
    body = data.get("body") or []
    latest = days[-1] if days else None
    detail_parts = []
    if latest:
        kcal = f"{round(latest['kcal'])} kcal" if latest.get("kcal") is not None else "—"
        prot = f"{round(latest['protein_g'])} g protein" if latest.get("protein_g") is not None else "—"
        state = "kapalı" if latest.get("closed") else "açık gün"
        detail_parts.append(f"Son gün ({latest['date']}): {kcal} · {prot} ({state})")
    latest_w = next((r for r in reversed(body) if r.get("weight_kg") is not None), None)
    latest_waist = next((r for r in reversed(body) if r.get("waist_navel_cm") is not None), None)
    if latest_w:
        detail_parts.append(f"Kilo: {latest_w['weight_kg']:g} kg ({latest_w['date']})")
    if latest_waist:
        detail_parts.append(f"Bel: {latest_waist['waist_navel_cm']:g} cm ({latest_waist['date']})")
    detail = " · ".join(detail_parts) if detail_parts else "Kayıtlı gün yok"
    return {
        "id": "macros",
        "name": "Makrolar & Beslenme",
        "status": "connected" if (days or body) else "disconnected",
        "count": len(days),
        "unit": "gün",
        "first": days[0]["date"] if days else (body[0]["date"] if body else None),
        "last": days[-1]["date"] if days else (body[-1]["date"] if body else None),
        "updated_at": _iso_mtime(ledger),
        "detail": detail,
        "tab": "fitness",
        "filter": None,
        "subitems": [],
        "setup": None,
    }


def _photos_item(conn: sqlite3.Connection, tables: set[str], life_dir: Path | None) -> dict:
    st = _event_stats(conn, "e.kind IN ('photo', 'video')")
    media_count = int(conn.execute("SELECT COUNT(*) FROM media").fetchone()[0] or 0) if "media" in tables else 0
    photos_dir = life_dir / "photos" if life_dir else None
    staged = len(list(photos_dir.iterdir())) if photos_dir and photos_dir.is_dir() else 0
    status = "connected" if st["count"] > 0 else ("pending" if staged else "disconnected")
    if st["count"] > 0:
        detail = f"{media_count:,} medya dosyası eşlendi".replace(",", ".") if media_count else "Fotoğraf zaman çizgisi bağlı"
    elif staged:
        detail = f"life/photos içinde {staged} öğe bekliyor"
    else:
        detail = "Google Fotoğraflar henüz bağlı değil"
    return {
        "id": "photos",
        "name": "Google Fotoğraflar",
        "status": status,
        "count": st["count"],
        "unit": "foto/video",
        "first": st["first"],
        "last": st["last"],
        "updated_at": st["updated_at"],
        "detail": detail,
        "tab": "tl" if st["count"] else None,
        "filter": None,
        "subitems": [],
        "setup": (
            "Google, 31 Mart 2025'te photoslibrary.readonly API kapsamını kapattığı için arka plan tam kütüphane "
            "senkronizasyonu API ile yapılamıyor. En temiz yol: geçmiş için Google Takeout (Google Fotoğraflar) "
            "arşivi + yeni çekimler için telefondan (Android DCIM / Syncthing) yerel klasör eşitlemesi."
        ),
    }


def overview(
    conn: sqlite3.Connection,
    *,
    db_path: Path | None = None,
    life_dir: Path | None = None,
    vault: Path | None = None,
    pending_matches: int = 0,
    synthetic: bool = False,
) -> dict:
    tables = _tables(conn)
    eff_life = None if synthetic else life_dir
    eff_vault = None if synthetic else vault

    totals = conn.execute(
        "SELECT COUNT(*) AS n, MIN(local_date) AS first_day, MAX(local_date) AS last_day FROM event"
    ).fetchone()
    people = int(conn.execute("SELECT COUNT(*) FROM person").fetchone()[0] or 0) if "person" in tables else 0
    emb = _embeddings_info(conn, tables)
    identity = _identity_info(eff_life)

    groups = [
        {
            "id": "comms",
            "title": "İletişim & Hesaplar",
            "items": [
                _mail_item(conn, eff_life),
                _whatsapp_item(conn, eff_life),
                source_cards.linkedin(conn, eff_life),
                source_cards.instagram(conn, eff_life),
                _calendar_item(conn, eff_life),
                _contacts_item(conn, eff_life),
            ],
        },
        {
            "id": "brain",
            "title": "İkinci Beyin & AI Hafızası",
            "items": [
                _notes_item(conn, tables),
                _keep_item(conn),
                _ai_chats_item(conn),
                _github_item(conn, eff_life),
                _embeddings_item(emb),
            ],
        },
        {
            "id": "life",
            "title": "Yaşam, Sağlık & Medya",
            "items": [
                _macros_item(eff_vault),
                source_cards.strava(conn, eff_life),
                source_cards.youtube_music(conn, eff_life),
                _photos_item(conn, tables, eff_life),
            ],
        },
    ]

    all_items = [it for g in groups for it in g["items"]]
    connected = sum(1 for it in all_items if it["status"] in ("connected", "partial"))
    pending = sum(1 for it in all_items if it["status"] in ("pending", "partial"))

    db_bytes = None
    db_updated = None
    if db_path is not None and db_path.is_file():
        try:
            st = db_path.stat()
            db_bytes = st.st_size
            db_updated = dt.datetime.fromtimestamp(st.st_mtime, tz=dt.timezone.utc).isoformat()
        except OSError:
            pass

    return {
        "summary": {
            "connected": connected,
            "pending": pending,
            "total_sources": len(all_items),
            "total_records": int(totals["n"] or 0),
            "people": people,
            "pending_matches": int(pending_matches or 0),
            "first": totals["first_day"],
            "last": totals["last_day"],
            "db_bytes": db_bytes,
            "db_updated": db_updated,
            "embeddings": emb,
            "identity": identity,
        },
        "groups": groups,
    }
