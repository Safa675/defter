"""YouTube Music listening history from Google Takeout's watch history, JSON or HTML.

Plain YouTube watches in the same file are left out: an entry counts when Takeout files it under "YouTube Music"
or its address is music.youtube.com. Takeout records when a track was started, not for how long, and no album, so
`played_ms` and `album` stay empty. Repeats of one track within 60 seconds count once.

Takeout words titles and HTML dates in the account's language; English and Turkish are read.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from defter.timeline.ingest import Batch, drop_other_snapshots
from defter.timeline.timeutil import DEFAULT_TZ

from .export_files import export_files

SOURCE = "youtube-music-takeout"
IMPORTER = "defter.youtube_music@1"
# The history file's name in an English and in a Turkish export; life-unpack puts the zip's name in front.
EXPORT = re.compile(r"(watch[-_ ]history|[iİ]zleme[-_ ]ge[çc]mi[şs]i)[^/]*\.(json|html?)$", re.I)
REPEAT = dt.timedelta(seconds=60)
_PREFIXES = ("Watched ", "Listened to ")
_SUFFIXES = (" adlı videoyu izlediniz", " başlıklı videoyu izlediniz", " izlediniz")
_TOPIC = re.compile(r"\s+-\s+(topic|konu)$", re.I)
_MONTHS = {name: number for names in ("jan feb mar apr may jun jul aug sep oct nov dec",
                                      "oca şub mar nis may haz tem ağu eyl eki kas ara")
           for number, name in enumerate(names.split(), 1)}
_ZONES = {"UTC": 0, "GMT": 0, "TRT": 180, "BST": 60, "CET": 60, "CEST": 120, "EET": 120, "EEST": 180,
          "EST": -300, "EDT": -240, "CST": -360, "CDT": -300, "PST": -480, "PDT": -420}
_US_DATE = re.compile(r"([^\W\d_]{3})[^\W\d_]*\.? (\d{1,2}), (\d{4}),? (\d{1,2}):(\d\d):(\d\d) ?([AP]M)? (\S+)$")
_DAY_DATE = re.compile(r"(\d{1,2}) ([^\W\d_]{3})[^\W\d_]*\.? (\d{4}),? (\d{1,2}):(\d\d):(\d\d) ?([AP]M)? (\S+)$")
_LINK = re.compile(r'<a href="([^"]*)">(.*?)</a>', re.S)


def _text(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", fragment)).split())


def _spoken_time(text: str) -> dt.datetime:
    """A time as the HTML export writes it, in either order of day and month."""
    if match := _US_DATE.match(text):
        month, day, year, hour, minute, second, half, zone = match.groups()
    elif match := _DAY_DATE.match(text):
        day, month, year, hour, minute, second, half, zone = match.groups()
    else:
        raise ValueError(f"unknown date {text[:40]!r}; export as JSON, or set the account language to English")
    offset = _ZONES.get(zone)
    if offset is None and (by_hours := re.fullmatch(r"(?:GMT|UTC)([+-])(\d{1,2})(?::?(\d\d))?", zone)):
        sign, hours, minutes = by_hours.groups()
        offset = (-1 if sign == "-" else 1) * (int(hours) * 60 + int(minutes or 0))
    number = _MONTHS.get(month.lower())
    if offset is None or number is None:
        raise ValueError(f"unknown month or time zone in {text[:40]!r}; export the history as JSON instead")
    hour = int(hour)
    if half:
        hour = hour % 12 + (12 if half == "PM" else 0)
    return dt.datetime(int(year), number, int(day), hour, int(minute), int(second),
                       tzinfo=dt.timezone(dt.timedelta(minutes=offset)))


def _html_records(page: str) -> list[dict]:
    """The HTML export's cells in the shape of the JSON export's records."""
    records = []
    cells = page.split('<div class="outer-cell')[1:]
    for cell in cells:
        header = re.search(r'mdl-typography--title">([^<]*)<', cell)
        body = re.search(r'mdl-typography--body-1">(.*?)</div>', cell, re.S)
        if not header or not body:
            raise ValueError("unknown HTML layout: a history cell has no heading or no text")
        record = {"header": _text(header[1])}
        lines = [line.strip() for line in re.split(r"<br\s*/?>", body[1]) if line.strip()]
        video = _LINK.search(lines[0]) if lines else None
        if video:
            around = lines[0][:video.start()], lines[0][video.end():]
            before, after = (html.unescape(part).replace("\xa0", " ") for part in around)
            record["titleUrl"] = html.unescape(video[1])
            record["title"] = f"{before.lstrip()}{_text(video[2])}{after.rstrip()}"
            channel = next((m for line in lines[1:] if (m := _LINK.search(line))), None)
            record["subtitles"] = [{"name": _text(channel[2])}] if channel else []
            record["time"] = _spoken_time(_text(lines[-1]))
            if "Google Ads" in cell or "Google Reklam" in cell:
                record["details"] = [{"name": "Google Ads"}]
        records.append(record)
    if not cells:
        raise ValueError("unknown HTML layout: no history cells")
    return records


def _video_id(url: str) -> str | None:
    parts = urlsplit(url)
    if not parts.netloc.endswith("youtube.com") or parts.path != "/watch":
        return None
    return parse_qs(parts.query).get("v", [None])[0]


def _track_title(title: str) -> tuple[str, bool]:
    """The title without Takeout's "Watched …" wording, and whether that wording was recognised."""
    for prefix in _PREFIXES:
        if title.startswith(prefix):
            return title[len(prefix):].strip(), True
    for suffix in _SUFFIXES:
        if title.endswith(suffix):
            return title[:-len(suffix)].strip(), True
    return title.strip(), False


def parse_history(text: str, name: str = "watch-history.json") -> list[dict]:
    """YouTube Music plays of one history file as {time, video, title, artist}; ValueError for an unknown layout."""
    try:
        if name.lower().endswith((".html", ".htm")):
            records = _html_records(text)
        else:
            records = json.loads(text)
            if not isinstance(records, list) or not all(isinstance(r, dict) and "header" in r for r in records):
                raise ValueError("unknown JSON layout: expected a list of activity records")
        plays, music, unrecognised = [], 0, 0
        for record in records:
            url = record.get("titleUrl") or ""
            if record["header"] != "YouTube Music" and urlsplit(url).netloc != "music.youtube.com":
                continue
            video = _video_id(url)
            ad = any("Ads" in d.get("name", "") or "Reklam" in d.get("name", "") for d in record.get("details") or [])
            if not video or ad:  # a removed video has no address, a search is not a play
                continue
            title, recognised = _track_title(record["title"])
            if title.startswith(("http://", "https://")):  # a video that is gone keeps only its address
                continue
            music += 1
            unrecognised += not recognised
            channel = (record.get("subtitles") or [{}])[0].get("name") or ""
            when = record["time"]
            if isinstance(when, str):
                when = dt.datetime.fromisoformat(when.replace("Z", "+00:00"))
            if when.tzinfo is None:
                raise ValueError("a time has no time zone")
            plays.append({"time": when.astimezone(dt.timezone.utc).replace(microsecond=0), "video": video,
                          "title": title, "artist": _TOPIC.sub("", channel).strip() or None})
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"{name}: unknown layout ({type(exc).__name__}: {exc})") from exc
    except ValueError as exc:
        raise ValueError(f"{name}: {exc}") from exc
    if unrecognised * 2 > music:
        raise ValueError(f"{name}: the titles are in a language this does not read; set the Google account language "
                         "to English or Turkish and export again")
    return plays


def read_exports(folder: Path) -> list[dict] | None:
    """Plays of every history file in the folder, oldest first; None when there is no export."""
    found, plays = False, {}
    for _, name, content in export_files(folder, EXPORT):
        found = True
        for play in parse_history(content.decode("utf-8-sig"), name):
            plays[(play["video"], play["time"])] = play
    if not found:
        if any(p.suffix.lower() in (".zip", ".json", ".html") for p in folder.iterdir()):
            raise ValueError("no watch-history.json or watch-history.html here; export the YouTube history")
        return None
    return sorted(plays.values(), key=lambda p: (p["time"], p["video"]))


def collapse_repeats(plays: list[dict]) -> list[dict]:
    """Drop a play that follows one of the same track by less than a minute. `plays` must be in time order."""
    kept, last = [], {}
    for play in plays:
        track = (play["title"].casefold(), (play["artist"] or "").casefold())
        if track in last and play["time"] - last[track] < REPEAT:
            continue
        last[track] = play["time"]
        kept.append(play)
    return kept


def _track_id(conn, title: str, artist: str | None) -> int:
    row = conn.execute("SELECT id FROM track WHERE title=? AND artist IS ? AND album IS NULL", (title, artist)).fetchone()
    return row[0] if row else conn.execute("INSERT INTO track (title, artist) VALUES (?,?)", (title, artist)).lastrowid


def ingest(conn, folder: Path) -> dict | None:
    plays = read_exports(folder)
    if plays is None:
        return None
    kept = collapse_repeats(plays)
    batch = Batch(conn, SOURCE, folder, IMPORTER)
    drop_other_snapshots(conn, SOURCE, batch.source_id)
    tracks: dict[tuple, int] = {}
    for play in kept:
        key = (play["title"], play["artist"])
        if key not in tracks:
            tracks[key] = _track_id(conn, *key)
        event = batch.event(
            f"{play['video']}@{play['time']:%Y-%m-%dT%H:%M:%SZ}", "play", play["time"], title=play["title"],
            body=play["artist"], tz_offset_min=int(play["time"].astimezone(DEFAULT_TZ).utcoffset().total_seconds() // 60),
            payload={"source": "youtube-music", "video_id": play["video"], "artist": play["artist"],
                     "url": f"https://music.youtube.com/watch?v={play['video']}"},
        )
        conn.execute("INSERT INTO event_track (event_id, track_id) VALUES (?,?)", (event, tracks[key]))
    conn.execute("DELETE FROM track WHERE apple_id IS NULL AND isrc IS NULL "
                 "AND id NOT IN (SELECT track_id FROM event_track)")
    return {"plays": len(kept), "tracks": len(tracks), "repeats_collapsed": len(plays) - len(kept)}
