import json
import re
from contextlib import closing
from datetime import date
from pathlib import Path

from defter.site import finances

TODAY = date(2030, 1, 10)
STATIC = Path(finances.__file__).parent / "static"
HEADER = "date,name,type,amount,limit,pay,due,rate,note_en,note_tr,source\n"
RATES = {"date": "2030-01-01", "USD": 10, "EUR": 20}


def vault(root, personal=None, bilun=None, balances="", company_balances=""):
    for key, info, rows in (("personal", personal, balances), ("bilun", bilun, company_balances)):
        folder = root / finances.BOOKS[key]
        folder.mkdir(parents=True, exist_ok=True)
        if info is not None:
            (folder / "finance.json").write_text(json.dumps({"rates": RATES, **info}), encoding="utf-8")
        if rows:
            (folder / "balances.csv").write_text(HEADER + rows, encoding="utf-8")
    return root


def item(name, amount=None, period="month", **more):
    return {"name": name, "period": period, **({} if amount is None else {"amount": amount}), **more}


def test_missing_files_are_empty_books(tmp_path):
    books = finances.load(tmp_path, TODAY)
    for key in finances.BOOKS:
        assert books[key]["accounts"] == books[key]["costs"] == books[key]["due"] == [] and books[key]["updated"] == ""
    assert set(finances.empty()) == set(books)


def test_a_company_cost_i_pay_stays_in_its_book_and_counts_in_my_month_once(tmp_path):
    costs = [item("Server", 5, currency="EUR", day=20, paid_by="me"), item("Office", 300)]
    root = vault(tmp_path, {"income": [item("Grant", 1000)], "costs": [item("Rent", 600, day=15), item("Phone")]},
                 {"costs": costs})
    books = finances.load(root, TODAY)
    mine, company = books["personal"], books["bilun"]
    assert mine["totals"]["in"] == [1000, 1000] and mine["totals"]["out"] == [700, 700] and mine["totals"]["left"] == [300, 300]
    assert [i["name"] for i in mine["costs"]] == ["Rent", "Phone"]  # the missing amount is listed last and not counted
    assert mine["company"]["monthly"] == company["totals"]["mine"] == [100, 100] and company["totals"]["out"] == [400, 400]
    assert [(r["name"], r["date"], bool(r.get("company"))) for r in mine["due"]] == [
        ("Rent", "2030-01-15", False), ("Server", "2030-01-20", True)]

    costs[0]["paid_by"] = "company"
    books = finances.load(vault(tmp_path, None, {"costs": costs}), TODAY)
    assert books["personal"]["totals"]["out"] == [600, 600] and books["personal"]["company"]["items"] == []
    assert books["bilun"]["totals"]["out"] == [400, 400]


def test_the_newest_balance_counts_and_a_payment_turns_overdue_by_itself(tmp_path):
    root = vault(tmp_path, {}, None, "2030-01-02,Bank A,card,500,1000,50,2030-01-09,4,,,x\n"
                                     "2030-01-01,Bank A,card,900,1000,,,4,,,x\n"
                                     "2030-01-02,Bank A,overdraft,200,400,,,5,,,x\n"
                                     "2030-01-03,Power,bill,80,,80,2030-01-12,,,,x\n"
                                     "2029-12-01,Phone,bill,70,,70,2029-12-20,,,,x\n"
                                     "2030-01-04,Phone,bill,0,,,,,,,x\n"
                                     "2030-01-04,Savings,cash,1000,,,,,,,x\n")
    mine = finances.load(root, TODAY)["personal"]
    assert {(a["name"], a["type"]): a["amount"] for a in mine["accounts"]} == {
        ("Bank A", "card"): 500, ("Bank A", "overdraft"): 200, ("Power", "bill"): 80, ("Savings", "cash"): 1000}
    totals = mine["totals"]
    assert (totals["owed"], totals["overdue"], totals["interest"], totals["cash"]) == (780, 50, 30, 1000)
    assert totals["out"] == [30, 30] and totals["about"]  # interest is part of the month
    assert [(r["name"], r["overdue"]) for r in mine["due"]] == [("Bank A", True), ("Power", False)]
    assert mine["updated"] == "2030-01-04"


def test_next_payment_moves_on_by_whole_periods():
    def when(today, **more):
        return str(finances.next_payment(item("x", 1, more.pop("period", "month"), **more), date.fromisoformat(today)))
    assert when("2030-01-15", day=15) == "2030-01-15" and when("2030-01-16", day=15) == "2030-02-15"
    assert when("2030-02-01", day=31) == "2030-02-28" and when("2030-12-20", day=5) == "2031-01-05"
    assert when("2030-06-01", period="year", date="2028-05-27") == "2031-05-27"
    assert when("2030-06-01", period="quarter", date="2030-01-31") == "2030-07-31"
    assert when("2030-06-01", period="once", date="2030-05-27") == "2030-05-27" and when("2030-06-01") == "None"


def test_start_gap_and_how_long_the_company_money_lasts(tmp_path):
    info = {"start": {"needs": [item("Capital", 1000, kept=True), item("Notary", 100, amount_max=200)], "has": [item("Family", 400)]},
            "later_income": [item("Fund", 5000, "once", state="won"), item("Loan", 9000, "once", state="planned", loan=True)],
            "costs": [item("Server", 50, paid_by="me")],
            "later_costs": [item("Engineer", 500, amount_max=900), item("Yearly fee", 600, "year"), item("Brand", 70, "once")]}
    books = finances.load(vault(tmp_path, {}, info), TODAY)
    company = books["bilun"]
    assert company["start"]["missing"] == books["personal"]["company"]["missing"] == [700, 800]
    assert company["totals"]["money"] == [6000, 6000]        # the planned loan is not money yet
    assert company["totals"]["burn"] == [600, 1000]          # 50 now + 500 to 900 + 600 a year; the one-off is left out
    assert company["totals"]["lasts"] == [6, 10]

    info.pop("start"), info.pop("later_income")
    company = finances.load(vault(tmp_path, {}, {**info, "income": [item("Customer", 400)]},
                                  company_balances="2030-01-05,Bank B,cash,4000,,,,,,,x\n"), TODAY)["bilun"]
    assert company["totals"]["money"] == [4000, 4000]
    assert company["totals"]["burn"] == [200, 600] and company["totals"]["lasts"] == [6.7, 20]  # income comes off first


def test_one_bad_book_says_why_and_leaves_the_other(tmp_path):
    good = {"costs": [item("Rent", 600)]}
    for bad in ({"costs": [{"name": "Server", "ammount": 5, "period": "month"}]}, {"costs": [item("Server", -5)]},
                {"costs": [item("Server", "5")]}, {"costs": [item("Server", 5, currency="GBP")]}, {"costs": [item("Server", 5, "week")]},
                {"costs": [item("Server", 5, date="2030-02-30")]}, {"costs": [item("Server", 5, day=32)]},
                {"costs": [item("Server", 9, amount_max=5)]}, {"costs": [{"name": "Server", "amount": 5}]},
                {"costs": [item("Server", 5, "once")]}, {"updated": "Server"}, {"rates": {"date": "Server", "EUR": 20}}):
        books = finances.load(vault(tmp_path, good, bad), TODAY)
        assert "Server" in books["bilun"]["error"], bad
        assert books["personal"]["totals"]["out"] == [600, 600] and "company" not in books["personal"]
    for row in ("2030-01-01,Bank A,card,,1000,,,,,,x\n", "2030-01-01,Bank A,purse,5,,,,,,,x\n",
                "20300101,Bank A,card,5,,,,,,,x\n", "2030-01-01,Bank A,card,nan,,,,,,,x\n"):
        assert "Bank A" in finances.load(vault(tmp_path, good, {}, row), TODAY)["personal"]["error"], row


def test_the_page_reads_the_private_books_and_the_demo_never_does(tmp_path, monkeypatch):
    from test_web import Decisions, Store, login, req, running_server

    from defter.timeline import db

    monkeypatch.setenv("BRAIN_REPO", str(vault(tmp_path / "vault", {"costs": [item("Rent", 600)]}, {})))
    for name, private in (("demo", False), ("real", True)):
        path = db.init_db(tmp_path / f"{name}.sqlite")
        if not private:
            with closing(db.connect(path)) as conn, conn:
                conn.execute("INSERT INTO meta (key, value) VALUES ('synthetic', '1')")
        store = Store(path, Decisions(tmp_path / f"{name}-decisions.sqlite"), require_synthetic=False, life_dir=tmp_path / "life")
        with running_server(store, tmp_path / name) as port:
            response, _ = login(port)
            response, body = req(port, "GET", "/api/finances",
                                 headers={"Cookie": response.getheader("Set-Cookie").split(";", 1)[0]})
        assert response.status == 200 and response.getheader("Cache-Control") == "no-store"
        assert (b"Rent" in body) is private
        assert private or json.loads(body) == finances.empty()


def test_every_finances_string_exists_in_both_languages():
    html, page, i18n = ((STATIC / n).read_text(encoding="utf-8") for n in ("index.html", "finances.js", "i18n.js"))
    keys = set(re.findall(r"""['"]((?:fin|career|fit)\.[a-z_.]+[a-z_])['"]""", page))
    keys |= set(re.findall(r'data-i18n[a-z-]*="((?:nav\.finances|fin\.)[a-z_.]*)"', html))
    keys |= {f"fin.type.{t}" for t in finances.TYPES} | {f"fin.state.{s}" for s in finances.CHOICES["state"]}
    keys |= {f"fin.per.{p}" for p in finances.MONTHS} | {f"fin.shared.{k}" for k in finances.BOOKS}
    assert len(keys) > 40
    for key in keys:
        assert i18n.count(f"'{key}':") == 2, key
    assert ' style="' not in page  # the site's content policy blocks inline styles
