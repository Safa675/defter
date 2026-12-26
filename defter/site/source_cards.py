"""Connections cards for the official-export sources. Each card carries its own English and Turkish text."""
from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path

from defter.export_files import ERROR_FILE

STRAVA = {
    "en": {"unit": "activities", "none": "No export yet", "waiting": "Export file found, waiting for a refresh",
           "failed": "Last import failed: {reason}", "detail": "Strava bulk export",
           "setup": "On strava.com set the language to English (US). Then Settings > My Account > Download your "
                    "account > Get Started > Request download. Put the emailed zip in data/private/life/strava/. "
                    "Only activities.csv is read; GPS routes are not."},
    "tr": {"unit": "aktivite", "none": "Henüz dışa aktarım yok", "waiting": "Dosya bulundu, yenileme bekleniyor",
           "failed": "Son içe aktarma başarısız: {reason}", "detail": "Strava toplu dışa aktarımı",
           "setup": "strava.com'da dili English (US) yapın. Sonra Settings > My Account > Download your account > "
                    "Get Started > Request download. E-postayla gelen zip'i data/private/life/strava/ klasörüne "
                    "bırakın. Yalnız activities.csv okunur; GPS rotaları okunmaz."},
}


YOUTUBE_MUSIC = {
    "en": {"unit": "plays", "none": "No export yet", "waiting": "History file found, waiting for a refresh",
           "failed": "Last import failed: {reason}", "detail": "{tracks} different tracks",
           "setup": "At takeout.google.com select only YouTube and YouTube Music, include only its history, and set "
                    "the history format to JSON. Run defter life-unpack <takeout.zip>, or put watch-history.json in "
                    "data/private/life/youtube-music/. Plain YouTube watches are not imported."},
    "tr": {"unit": "dinleme", "none": "Henüz dışa aktarım yok", "waiting": "Geçmiş dosyası bulundu, yenileme bekleniyor",
           "failed": "Son içe aktarma başarısız: {reason}", "detail": "{tracks} farklı parça",
           "setup": "takeout.google.com'da yalnız YouTube ve YouTube Music'i seçin, içinden yalnız geçmişi alın ve "
                    "geçmiş biçimini JSON yapın. defter life-unpack <takeout.zip> çalıştırın ya da "
                    "watch-history.json dosyasını data/private/life/youtube-music/ klasörüne koyun. Normal YouTube "
                    "izlemeleri aktarılmaz."},
}


LINKEDIN = {
    "en": {"unit": "messages", "none": "No export yet", "waiting": "Export found, waiting for a refresh",
           "failed": "Last import failed: {reason}", "detail": "Conversations: {chats} · connections: {connections}",
           "setup": "On a computer: LinkedIn > Me > Settings & Privacy > Data privacy > Download your data, pick "
                    "the larger archive (or Messages and Connections) and Request archive. Put the zip in "
                    "data/private/life/linkedin/. If it cannot tell which profile is yours, add your profile "
                    "address to me.txt."},
    "tr": {"unit": "mesaj", "none": "Henüz dışa aktarım yok", "waiting": "Dışa aktarım bulundu, yenileme bekleniyor",
           "failed": "Son içe aktarma başarısız: {reason}", "detail": "{chats} sohbet · {connections} bağlantı",
           "setup": "Bilgisayardan: LinkedIn > Ben > Ayarlar ve Gizlilik > Veri Gizliliği > Verilerinizi indirin; "
                    "büyük arşivi (ya da Mesajlar ve Bağlantılar'ı) seçip Arşiv talep edin. Zip'i "
                    "data/private/life/linkedin/ klasörüne koyun. Hangi profilin sizin olduğunu bulamazsa profil "
                    "adresinizi me.txt'ye ekleyin."},
}
INSTAGRAM = {
    "en": {"unit": "messages", "none": "No export yet", "waiting": "Export found, waiting for a refresh",
           "failed": "Last import failed: {reason}", "detail": "Conversations: {chats}",
           "setup": "Instagram > Settings > Accounts Center > Your information and permissions > Export your "
                    "information > Create export > Export to device: only Messages, all time, format JSON. Put the "
                    "zip in data/private/life/instagram/. If it cannot tell which participant is you, add your "
                    "display name to me.txt."},
    "tr": {"unit": "mesaj", "none": "Henüz dışa aktarım yok", "waiting": "Dışa aktarım bulundu, yenileme bekleniyor",
           "failed": "Son içe aktarma başarısız: {reason}", "detail": "{chats} sohbet",
           "setup": "Instagram > Ayarlar > Hesaplar Merkezi > Bilgilerin ve izinlerin > Bilgilerini dışa aktar > "
                    "Dışa aktarım oluştur > Cihaza aktar: yalnız mesajlar, tüm zamanlar, format JSON. Zip'i "
                    "data/private/life/instagram/ klasörüne koyun. Hangi katılımcının siz olduğunu bulamazsa "
                    "görünen adınızı me.txt'ye ekleyin."},
}


def card(conn: sqlite3.Connection, life_dir: Path | None, *, ident: str, name: str, text: dict, where: str,
         tab: str, filter: str | None = None, extra: dict | None = None) -> dict:
    """A card for one export source: `where` selects its events, `text` holds its EN and TR strings, `extra` fills
    the placeholders of its detail line."""
    row = conn.execute(
        f"""SELECT COUNT(*) AS n, MIN(e.local_date) AS first, MAX(e.local_date) AS last, MAX(s.imported_at) AS updated
            FROM event e JOIN source s ON s.id = e.source_id WHERE {where}""").fetchone()
    count = int(row["n"] or 0)
    folder = life_dir / ident if life_dir else None
    files = [p for p in folder.rglob("*") if p.is_file() and p.name != ERROR_FILE] if folder and folder.is_dir() else []
    marker = folder / ERROR_FILE if folder else None
    reason = marker.read_text(encoding="utf-8", errors="replace") if marker and marker.is_file() else None
    if reason:
        status = "partial" if count else "pending"
    else:
        status = "connected" if count else "pending" if files else "disconnected"
    updated = row["updated"]
    if files and not updated:
        updated = dt.datetime.fromtimestamp(max(p.stat().st_mtime for p in files), dt.timezone.utc).isoformat()

    def strings(lang: str) -> dict:
        words = text[lang]
        if reason:
            detail = words["failed"].format(reason=reason)
        else:
            detail = words["detail"].format(**extra or {}) if count else words["waiting"] if files else words["none"]
        return {"unit": words["unit"], "detail": detail, "setup": words["setup"]}

    i18n = {lang: strings(lang) for lang in ("en", "tr")}
    return {
        "id": ident, "name": name, "status": status, "count": count, "first": row["first"], "last": row["last"],
        "updated_at": updated, "tab": tab if count else None, "filter": filter if count else None, "subitems": [],
        **i18n["tr"], "i18n": i18n,
    }


def strava(conn: sqlite3.Connection, life_dir: Path | None) -> dict:
    return card(conn, life_dir, ident="strava", name="Strava", text=STRAVA, where="e.kind = 'workout'", tab="fitness")


def youtube_music(conn: sqlite3.Connection, life_dir: Path | None) -> dict:
    tracks = conn.execute("SELECT COUNT(DISTINCT et.track_id) FROM event_track et JOIN event e ON e.id = et.event_id "
                          "WHERE e.kind = 'play'").fetchone()[0]
    return card(conn, life_dir, ident="youtube-music", name="YouTube Music", text=YOUTUBE_MUSIC,
                where="e.kind = 'play'", tab="tl", extra={"tracks": tracks})


def _chats(conn: sqlite3.Connection, kind: str) -> int:
    return conn.execute("SELECT COUNT(DISTINCT json_extract(payload, '$.chat_jid')) FROM event WHERE kind = ?",
                        (kind,)).fetchone()[0]


def linkedin(conn: sqlite3.Connection, life_dir: Path | None) -> dict:
    connections = conn.execute("SELECT COUNT(*) FROM event WHERE kind = 'linkedin_connection'").fetchone()[0]
    return card(conn, life_dir, ident="linkedin", name="LinkedIn", text=LINKEDIN, where="e.kind = 'linkedin'",
                tab="records", filter="linkedin", extra={"chats": _chats(conn, "linkedin"), "connections": connections})


def instagram(conn: sqlite3.Connection, life_dir: Path | None) -> dict:
    return card(conn, life_dir, ident="instagram", name="Instagram", text=INSTAGRAM, where="e.kind = 'instagram'",
                tab="records", filter="instagram", extra={"chats": _chats(conn, "instagram")})
