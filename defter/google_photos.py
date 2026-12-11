"""Import links captured by the local Google Photos browser extension."""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

from cfv.ingest import Batch, drop_other_snapshots
from cfv.timeutil import DEFAULT_TZ

_ITEM_URL = re.compile(r"https://photos\.google\.com/(?:u/[0-9]+/)?photo/([A-Za-z0-9_-]+)")
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def ingest(conn, folder: Path) -> int:
    records = {}
    for path in sorted(folder.glob("google-photos-*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            raise ValueError(f"Invalid Google Photos record in {path.name}")
        url, day, kind = (record.get(key) for key in ("url", "day", "kind"))
        item = _ITEM_URL.fullmatch(url) if isinstance(url, str) else None
        if not item or not isinstance(day, str) or not _DAY.fullmatch(day) or kind not in ("photo", "video"):
            raise ValueError(f"Invalid URL, date or media type in {path.name}")
        try:
            taken = dt.date.fromisoformat(day)
        except ValueError:
            raise ValueError(f"Invalid capture date in {path.name}") from None
        records[item[1]] = (url, taken, kind)

    batch = Batch(conn, "google-photos", folder, "defter.google_photos@1")
    drop_other_snapshots(conn, batch.kind, batch.source_id)
    for item_id, (url, taken, kind) in records.items():
        batch.event(item_id, kind, dt.datetime.combine(taken, dt.time(), DEFAULT_TZ),
                    day=taken.isoformat(), time_quality="day", title="Google Fotoğraflar",
                    payload={"google_photos_url": url})
    return batch.count
