"""Co-occurrence evidence for undecided matches, counted between the two groups of records a card would join.

  groups    WhatsApp groups both appear in (the same chat, or an export and the live chat with one title)
  days      days on which both were active through different sources, against what chance alone would give
  contacts  people both share a small event with: a calendar event, an e-mail or a WhatsApp group of at most 10

Evidence only lifts a doubtful name match and orders the queue. It stays below the automatic threshold, so a merge still
needs a phone number, an address, an exact name or a decision.
"""

from __future__ import annotations

import datetime as dt
import math
from collections import defaultdict

from defter.site import match, names

SMALL = 10          # an event with more people than this says nothing about who knows whom
CEILING = 0.89      # always below match.AUTO_MIN
MIN_DAYS = 3
_KIND_SOURCE = {"video": "photo"}


class Evidence:
    def __init__(self, model, conn):
        self.m = model
        by_event: dict[int, set] = defaultdict(set)
        for eid, pid in conn.execute(
                "SELECT event_id, person_id FROM event_person WHERE event_id IN (SELECT event_id FROM event_person "
                "GROUP BY event_id HAVING count(DISTINCT person_id) BETWEEN 2 AND ?)", (SMALL,)):
            cid = model.canon_of_person.get(pid)
            if cid is not None:
                by_event[eid].add(cid)
        self.contacts: dict[str, set] = defaultdict(set)
        self.groups: dict[str, dict[str, str]] = defaultdict(dict)  # person → {chat key: title}
        circles = list(by_event.values())
        for jid, people in model.chat_members.items():
            title = model.chat_name.get(jid) or ""
            norm = match.norm_name(title)
            for cid in people:
                self.groups[cid][norm if len(norm) >= 4 else jid] = title
            if 2 <= len(people) <= SMALL:
                circles.append(set(people))
        for people in circles:
            for cid in people:
                self.contacts[cid] |= people - {cid}

    def _account(self, cid) -> set[str]:
        """Real WhatsApp accounts of a person: two different ones in a group are two members, not one person."""
        return {k[1] for k in self.m.members[cid] if k[0] == "whatsapp" and not k[1].startswith("export:")}

    def _days(self, cid) -> dict[str, set[str]]:
        out: dict[str, set[str]] = defaultdict(set)
        for day, kind, _ in self.m.pday.get(cid, ()):
            out[day].add(_KIND_SOURCE.get(kind, kind))
        return out

    def between(self, a, b) -> dict:
        """{groups, days, expected_days, contacts, names}: counts, and a few names for the card."""
        da, db = self._days(a), self._days(b)
        days = sum(1 for d in da.keys() & db.keys() if len(da[d] | db[d]) > 1)
        expected = 0.0
        if da and db:
            lo, hi = max(min(da), min(db)), min(max(da), max(db))
            if lo <= hi:
                span = (dt.date.fromisoformat(hi) - dt.date.fromisoformat(lo)).days + 1
                expected = sum(lo <= d <= hi for d in da) * sum(lo <= d <= hi for d in db) / span
        shared = self.groups[a].keys() & self.groups[b].keys()
        people = (self.contacts[a] & self.contacts[b]) - self.m.self_cids - {a, b}
        return {"groups": len(shared), "days": days, "expected_days": round(expected, 1), "contacts": len(people),
                "names": {"groups": sorted(self.groups[a][g] for g in shared)[:3],
                          "contacts": sorted(self.m.name[c] for c in people)[:3]}}

    def lift(self, confidence: float, ev: dict, a, b) -> float:
        """The confidence with the evidence counted in; never enough to merge on its own."""
        miss = 1.0
        if not (self._account(a) and self._account(b)):
            miss *= 0.8 ** min(ev["groups"], 3)
        miss *= 0.85 ** min(ev["contacts"], 4)
        if ev["days"] >= MIN_DAYS and ev["days"] >= 2 * ev["expected_days"]:
            miss *= 0.8
        return round(max(confidence, CEILING - (CEILING - confidence) * miss), 2) if confidence < CEILING else confidence


def impact(model, a, b) -> float:
    """How much joining the two would change: the records of the smaller side, on a log scale."""
    totals = [sum(n for _, _, n in model.pday.get(cid, ())) for cid in (a, b)]
    return round(math.log2(2 + min(totals)), 2)


def apply(model, conn) -> None:
    """Add evidence, tag clashes and a rank to every pending candidate of the model, in place."""
    pending = [c for c in model.candidates if model.status.get((c.a, c.b)) == "pending"]
    if not pending:
        return
    ev = Evidence(model, conn)
    for c in pending:
        a, b = model.canon_of_key[c.a], model.canon_of_key[c.b]
        found = ev.between(a, b)
        base = c.confidence
        clash = names.tag_clash(model.aliases[c.a].name, model.aliases[c.b].name)
        if clash:
            base = max(0.05, base - names.TAG_CLASH_PENALTY)
        c.evidence = {**c.evidence, "together": found, "tag_clash": clash, "base": c.confidence}
        c.confidence = ev.lift(base, found, a, b)
        c.rank = round(impact(model, a, b) * c.confidence, 3)
