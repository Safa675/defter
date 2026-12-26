"""What calendar entries say about the owner's own time: availability and suggested semester bands.

Pure functions over event rows; nothing here is written to the database.
"""
from __future__ import annotations

import datetime as dt
import json
from collections import defaultdict

from defter.timeline.db import fold_tr

READ_ONLY_ROLES = {"reader", "freebusyreader", "none"}
MIN_OCCURRENCES = 4
MIN_WEEKS, MAX_WEEKS = 4, 18
MAX_GAP_DAYS = 21  # a holiday or an exam week may drop two meetings in a row
MIN_REGULARITY = 0.5  # meetings per week of the run; every second week still passes


def availability(payload: dict | None) -> str:
    """'busy', 'free' (transparent) or 'readonly' (a calendar the owner can only read). Unknown counts as busy."""
    payload = payload or {}
    if str(payload.get("access_role") or "").lower() in READ_ONLY_ROLES:
        return "readonly"
    return "free" if str(payload.get("transparency") or "").lower() == "transparent" else "busy"


def _weeks(days: list[dt.date]) -> int:
    return (days[-1] - days[0]).days // 7 + 1


def weekly_series(rows) -> list[dict]:
    """Same title on the same day of the week, Monday to Friday, for one term. rows: title, day, all_day, payload."""
    meetings: dict[tuple[str, int], dict] = defaultdict(lambda: {"title": "", "days": set()})
    for title, day, all_day, payload in rows:
        title = " ".join((title or "").split())
        date = dt.date.fromisoformat(day)
        # A read-only calendar may still be the owner's timetable feed. Free, all-day and cancelled entries are not classes.
        if (not title or all_day or date.weekday() > 4 or payload.get("transparency") == "transparent"
                or str(payload.get("status") or "").upper() == "CANCELLED"):
            continue
        item = meetings[fold_tr(title).casefold(), date.weekday()]
        item["title"] = title
        item["days"].add(date)
    series = []
    for (_, weekday), item in meetings.items():
        days = sorted(item["days"])
        cuts = [i for i in range(1, len(days)) if (days[i] - days[i - 1]).days > MAX_GAP_DAYS]
        for a, b in zip([0, *cuts], [*cuts, len(days)]):
            run = days[a:b]
            weeks = _weeks(run)
            if (len(run) >= MIN_OCCURRENCES and MIN_WEEKS <= weeks <= MAX_WEEKS
                    and len(run) / weeks >= MIN_REGULARITY):
                series.append({"title": item["title"], "weekday": weekday, "start": run[0], "end": run[-1],
                               "count": len(run)})
    return sorted(series, key=lambda s: (s["start"], s["end"], s["title"]))


def semesters(rows) -> list[dict]:
    """Weekly series that share a term become one band: start, end, term, year and the titles inside it."""
    groups: list[dict] = []
    for item in weekly_series(rows):
        for group in groups:
            start, end = min(group["start"], item["start"]), max(group["end"], item["end"])
            shared = (min(group["end"], item["end"]) - max(group["start"], item["start"])).days
            shorter = min((group["end"] - group["start"]).days, (item["end"] - item["start"]).days)
            if shared * 2 >= shorter and _weeks([start, end]) <= MAX_WEEKS:
                group.update(start=start, end=end)
                group["series"].append(item)
                break
        else:
            groups.append({"start": item["start"], "end": item["end"], "series": [item]})
    out = []
    for group in groups:
        middle = group["start"] + (group["end"] - group["start"]) / 2
        term = "spring" if 2 <= middle.month <= 5 else "summer" if 6 <= middle.month <= 8 else "fall"
        titles = list(dict.fromkeys(item["title"] for item in group["series"]))
        out.append({"start": group["start"].isoformat(), "end": group["end"].isoformat(), "term": term,
                    # The end of a fall term in January still belongs to the year before.
                    "year": group["start"].year - (term == "fall" and group["start"].month == 1), "titles": titles,
                    "meetings": sum(item["count"] for item in group["series"])})
    return out


def payload_of(raw: str | None) -> dict:
    return json.loads(raw) if raw else {}
