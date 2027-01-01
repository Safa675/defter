"""The Finances tab: two separate books, the owner's own and the company's, each in its own folder of the vault.

A book is `finance.json` (money in and out, now and later) and `balances.csv` (dated balances; the newest row of an
account counts). Every item lives in one book. The books meet in one place: a company cost the owner still pays stays in
the company's book, marked `"paid_by": "me"`, and counts in the owner's month as well. Once the company pays for itself
the mark goes, and the two books share nothing.

Every sum is a `[low, high]` pair in lira, because a plan is often a range. An item without an amount is shown as
missing, never counted as zero.
"""

import csv
import json
from calendar import monthrange
from datetime import date, timedelta
from pathlib import Path

from defter.applications import read_rows

BOOKS = {"personal": Path("notes/personal/finance"), "bilun": Path("notes/bilun/finance")}
LISTS = ("income", "costs", "later_income", "later_costs")
MONTHS = {"month": 1, "quarter": 3, "year": 12, "once": 0}
KEYS = {"name", "name_en", "name_tr", "amount", "amount_max", "currency", "period", "day", "date", "about", "state",
        "loan", "kept", "shared", "paid_by", "note", "note_en", "note_tr"}
CHOICES = {"period": set(MONTHS), "state": {"won", "planned"}, "paid_by": {"me", "company"}}
COLUMNS = {"date", "name", "type", "amount", "limit", "pay", "due", "rate", "note_en", "note_tr", "source"}
TYPES = {"cash", "overdraft", "card", "loan", "person", "bill"}
SOON = 31  # days ahead that the list of next payments covers


def empty() -> dict:
    return {key: {"updated": "", "accounts": [], **{name: [] for name in LISTS}} for key in BOOKS}


def total(ranges) -> list[float]:
    ranges = [r for r in ranges if r]
    return [round(sum(r[0] for r in ranges), 2), round(sum(r[1] for r in ranges), 2)]


def minus(a: list[float], b: list[float]) -> list[float]:
    return [round(a[0] - b[1], 2), round(a[1] - b[0], 2)]


def check_day(name: str, text: str) -> None:
    try:
        plain = date.fromisoformat(text).isoformat() == text  # days are compared as text
    except ValueError:
        plain = False
    if not plain:
        raise ValueError(f"{name}: date {text}")


def read_item(raw: dict, rates: dict, period: str | None = None) -> dict:
    """One line of `finance.json`, checked, with its lira amount (`lira`) and its share of one month (`monthly`)."""
    item = dict(raw)
    name = item.get("name") or item.get("name_en")
    if not name:
        raise ValueError("an item has no name")
    if unknown := set(item) - KEYS:
        raise ValueError(f"{name}: unknown field {', '.join(sorted(unknown))}")
    if period:
        item["period"] = period
    if "period" not in item:
        raise ValueError(f"{name}: no period")
    for key, allowed in CHOICES.items():
        if key in item and item[key] not in allowed:
            raise ValueError(f"{name}: {key} {item[key]}")
    if item.get("date"):
        check_day(name, item["date"])
    if "day" in item and item["day"] not in range(1, 32):
        raise ValueError(f"{name}: day {item['day']}")
    currency = item.get("currency", "TRY")
    if currency != "TRY" and currency not in rates:
        raise ValueError(f"{name}: no rate for {currency}")
    if item.get("amount") is not None:
        low, high = item["amount"], item.get("amount_max", item["amount"])
        if not all(isinstance(n, (int, float)) for n in (low, high)) or not 0 <= low <= high < float("inf"):
            raise ValueError(f"{name}: amount {low} {high}")
        rate = 1 if currency == "TRY" else rates[currency]
        item["lira"] = [round(low * rate, 2), round(high * rate, 2)]
        if months := MONTHS[item["period"]]:
            item["monthly"] = [round(n / months, 2) for n in item["lira"]]
    item["about"] = bool(item.get("about")) or currency != "TRY"
    return item


def read_balances(path: Path) -> list[dict]:
    newest: dict[tuple, dict] = {}
    for row in read_rows(path, COLUMNS):
        key = (row["name"], row["type"])
        if not row["name"] or row["type"] not in TYPES:
            raise ValueError(f"{path.name}: {row['name']} {row['type']}")
        check_day(row["name"], row["date"])
        if row["due"]:
            check_day(row["name"], row["due"])
        numbers = {k: float(row[k]) if row[k] else None for k in ("amount", "limit", "pay", "rate")}
        if numbers["amount"] is None or any(n is not None and not 0 <= n < float("inf") for n in numbers.values()):
            raise ValueError(f"{path.name}: {row['name']}: amount")
        if key not in newest or row["date"] >= newest[key]["date"]:
            newest[key] = {**{k: v for k, v in row.items() if v and k != "source"}, **numbers}
    return [a for a in newest.values() if a["amount"] or a["limit"]]  # a paid bill or a closed account leaves the page


def read_book(folder: Path) -> dict:
    try:
        info = json.loads((folder / "finance.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        info = {}
    rates = info.get("rates") or {}
    if "updated" in info:
        check_day("updated", info["updated"])
    if rates:
        check_day("rates", rates.get("date", ""))
    book = {"rates": rates, "accounts": read_balances(folder / "balances.csv"),
            **{name: [read_item(i, rates) for i in info.get(name) or []] for name in LISTS}}
    for item in book["income"] + book["costs"]:
        if item["period"] == "once":
            raise ValueError(f"{item.get('name') or item['name_en']}: a one-off belongs in later_income or later_costs")
    if start := info.get("start"):  # what the company needs before it exists; goes once it is registered
        book["start"] = {side: [read_item(i, rates, "once") for i in start.get(side) or []] for side in ("needs", "has")}
    book["updated"] = max([info.get("updated", ""), *(a["date"] for a in book["accounts"])])
    return book


def in_month(year: int, month: int, day: int) -> date:
    """`day` of a month counted from January = 0, which may run into later years; a short month ends earlier."""
    year, month = divmod(year * 12 + month, 12)
    return date(year, month + 1, min(day, monthrange(year, month + 1)[1]))


def next_payment(item: dict, today: date) -> date | None:
    """An item's own date, moved on by whole periods once it has passed, or the next time its day of the month comes."""
    months = MONTHS[item["period"]]
    if item.get("date"):
        first = when = date.fromisoformat(item["date"])
        passed = 0
        while months and when < today:
            passed += months
            when = in_month(first.year, first.month - 1 + passed, first.day)
        return when
    if item.get("day") and months == 1:
        when = in_month(today.year, today.month - 1, item["day"])
        return when if when >= today else in_month(today.year, today.month, item["day"])
    return None


def due(accounts: list[dict], items: list[dict], today: date) -> list[dict]:
    """What has to be paid in the coming weeks, overdue first."""
    rows = [{**{k: a[k] for k in ("name", "type", "note_en", "note_tr") if k in a}, "date": a["due"],
             "lira": [a["pay"], a["pay"]], "overdue": a["due"] < today.isoformat()}
            for a in accounts if a["pay"] and a.get("due")]
    for item in items:
        when = next_payment(item, today)
        if when and when >= today:
            rows.append({**item, "date": when.isoformat(), "overdue": False})
    last = (today + timedelta(SOON)).isoformat()
    return sorted((r for r in rows if r["date"] <= last), key=lambda r: (not r["overdue"], r["date"]))


def add_sums(book: dict, today: date) -> dict:
    debts = [a for a in book["accounts"] if a["type"] != "cash"]
    interest = round(sum(a["amount"] * (a["rate"] or 0) / 100 for a in debts), 2)
    for name in LISTS:
        book[name].sort(key=(lambda i: i.get("date") or "9") if name.startswith("later") else
                        (lambda i: -i.get("monthly", [-1])[0]))
    mine = [i for i in book["costs"] if i.get("paid_by") == "me"]
    book["due"] = due(book["accounts"], [i for i in book["costs"] if i not in mine]  # what I pay is on my own list
                      + [i for i in book["later_costs"] if i["period"] == "once"], today)
    book["totals"] = {
        "owed": round(sum(a["amount"] for a in debts), 2),
        "overdue": round(sum(r["lira"][0] for r in book["due"] if r["overdue"]), 2),
        "interest": interest,
        "cash": round(sum(a["amount"] for a in book["accounts"] if a["type"] == "cash"), 2),
        "in": total(i.get("monthly") for i in book["income"]),
        "out": total([[interest, interest], *(i.get("monthly") for i in book["costs"])]),
        "mine": total(i.get("monthly") for i in mine),
        "shared": total(i.get("monthly") for i in book["costs"] if i.get("shared")),
        "about": bool(interest) or any(i["about"] for i in book["costs"] if "monthly" in i),
    }
    return book


def add_runway(company: dict) -> None:
    """What the company still has to find before it starts, what it starts with, and how many months that lasts."""
    totals, start = company["totals"], company.get("start")
    money = [[totals["cash"]] * 2, *(i.get("lira") for i in company["later_income"] if i.get("state") == "won")]
    if start:
        missing = minus(total(i.get("lira") for i in start["needs"]), total(i.get("lira") for i in start["has"]))
        start["missing"] = [max(0, n) for n in missing]
        money += [i.get("lira") for i in start["needs"] if i.get("kept")]
    totals["money"] = total(money)
    totals["burn"] = burn = minus(total([totals["out"], *(i.get("monthly") for i in company["later_costs"])]), totals["in"])
    if totals["money"][1] and burn[0] > 0:
        totals["lasts"] = [round(totals["money"][0] / burn[1], 1), round(totals["money"][1] / burn[0], 1)]


def add_company_costs(mine: dict, company: dict, today: date) -> None:
    """Count the company costs the owner still pays in the owner's month and next payments."""
    paid = [i for i in company["costs"] if i.get("paid_by") == "me"]
    mine["company"] = {"items": paid, "monthly": company["totals"]["mine"],
                       "missing": company.get("start", {}).get("missing", [0, 0])}
    mine["totals"]["out"] = total([mine["totals"]["out"], company["totals"]["mine"]])
    mine["totals"]["about"] |= any(i["about"] for i in paid if "monthly" in i)
    bills = [{**b, "company": True} for b in due([], paid, today)]
    mine["due"] = sorted(mine["due"] + bills, key=lambda r: (not r["overdue"], r["date"]))


def load(vault: Path, today: date) -> dict:
    """Both books. A book that cannot be read says why and leaves the other one alone."""
    books = {}
    for key, folder in BOOKS.items():
        try:
            books[key] = add_sums(read_book(vault / folder), today)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, csv.Error) as exc:
            books[key] = {"error": str(exc) or type(exc).__name__}
    mine, company = books["personal"], books["bilun"]
    if "error" not in company:
        add_runway(company)
        if "error" not in mine:
            add_company_costs(mine, company, today)
    for book in books.values():
        if "error" not in book:
            book["totals"]["left"] = minus(book["totals"]["in"], book["totals"]["out"])
    return books
