"""Applications read from mail and filed records. Every company, programme, person and mail here is invented."""
import json
import re
from datetime import date
from email.message import EmailMessage

import pytest

from defter import applications as A
from defter import mail

ME = "me@example.invalid"
FILLER = "We read every application with care and we enjoyed learning about your background and your motivation. " * 3
assert len(FILLER) > 200


def letter(day, sender, title, text="", out=False, thread=None):
    to = "Acme <jobs@acme.test>" if out else ME
    return A.mail(f"{day}T10:00:00Z", day, title, sender, to, text, "out" if out else "in", thread, href="#")


def test_the_copy_with_words_wins_over_one_padded_with_invisible_characters():
    title, sender = "New message for Built by the Sea: a harbour hackathon", "Harbour <info@harbour.test>"
    padded = letter("2027-01-05", sender, title, "A host sent you a message. " + "\u200c\u200b" * 100)
    full = letter("2027-01-05", sender, title, "Thank you for applying to the Harbour Hackathon.")
    for mails in ([padded, full], [full, padded]):
        assert [r["company"] for r in A.build([], mails, {})] == ["harbour hackathon"]


def ledger(tmp_path, rows=""):
    path = tmp_path / A.LEDGER
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("date,company,role,type,status,channel,mail,note\n" + rows, encoding="utf-8")
    return A.read_ledger(path)


def brief(rows):
    return [(r["company"], r["group"], r["status"]) for r in rows if not r.get("removed")]


CONFIRMED = letter("2027-01-05", "Acme Careers <jobs@acme.test>", "Thank you for applying to Acme",
                   "We received your application for the Data Analyst position.")


# ------------------------------------------------------------------ new applications
def test_one_confirmation_makes_one_row_however_often_it_is_read():
    twice = letter("2027-01-05", "Acme Careers <jobs@acme.test>", "Thank you for applying to Acme")  # another mailbox
    first = A.build([], [CONFIRMED], {})
    again = A.build([], [twice, CONFIRMED, CONFIRMED], {})
    assert brief(first) == brief(again) == [("Acme", "job", "applied")]
    assert (first[0]["role"], first[0]["auto"]) == ("Data Analyst", again[0]["auto"])
    assert re.fullmatch(r"app:[0-9a-f]{16}", first[0]["auto"])


@pytest.mark.parametrize("sender, title, text, company, role", [
    ("Workable <noreply@candidates.workablemail.com>", "Thanks for applying to Nimbus Labs", "Your application for the "
     "Research Intern job was submitted successfully.", "Nimbus Labs", "Research Intern"),
    ("orbita@myworkday.com", "Thank you for submitting your application.", "We have received your CV.", "Orbita", ""),
    ("Kuzey Holding İnsan Kaynakları <ik@kuzey.test>", "Başvurunuz alındı", "Stajyer pozisyonuna yaptığınız başvuru bize ulaştı.",
     "Kuzey Holding", ""),
    ("bilgi@deniz.com.tr", "Deniz Otel şirketindeki Resepsiyonist başvurunuz başarıyla alınmıştır", "", "Deniz Otel", "Resepsiyonist"),
    ("TalentBench <hiring@mavi-consult.test>", "Application Received: Junior Analyst", "", "Mavi Consult", "Junior Analyst"),
])
def test_company_and_role_come_from_the_confirmation(sender, title, text, company, role):
    (row,) = A.build([], [letter("2027-01-05", sender, title, text)], {})
    assert (row["company"], row["role"], row["group"]) == (company, role, "job")


@pytest.mark.parametrize("sender, title, name, kind", [
    ("Aurora <apply@aurora.test>", "Aurora Winter 2027 Application Submitted", "Aurora Winter 2027", "accelerator"),
    ("Etkinlik <info@etkinlik.test>", "Başvurunu aldık: Liman Hackathonu", "Liman Hackathonu", "competition"),
    ("Vakıf <bilgi@vakif.test>", "Yeşil Hibe Programı Başvurunuz Alınmıştır", "Yeşil Hibe Programı", "grant"),
])
def test_programmes_and_grants_are_their_own_group(sender, title, name, kind):
    text = "Your application to the batch for your startup was received. Girişiminiz için teşekkürler."
    (row,) = A.build([], [letter("2027-01-05", sender, title, text)], {}, ignore=["aurora", "etkinlik", "vakif"])
    assert (row["company"], row["type"], row["group"], row["status"]) == (name, kind, "program", "applied")


def test_mail_ignore_still_hides_job_mail():
    assert A.build([], [CONFIRMED], {}, ignore=["acme"]) == []


@pytest.mark.parametrize("sender, title, text", [
    ("JobBoard <jobs-noreply@linkedin.com>", "’Data Analyst - Acme’ iş ilanına başvuru yapın", "Kaydedilen iş ilanlarına başvurun."),
    ("JobBoard Alerts <jobalerts-noreply@linkedin.com>", "“data analyst” pozisyonlarına başvurun", "Acme ve diğer şirketler işe alım yapıyor"),
    ("Acme Talent <jobs@acme.test>", "Your personalized job recommendations from Acme", "Apply to these positions today."),
    ("Kampüs <hello@kampus.test>", "Başvuru için SON GÜN: Acme ve daha fazlası burada!", "Staj başvurunu tamamla."),
    ("Kampüs <hello@kampus.test>", "Maaş Beklentini Belirle, İş Tekliflerini Al!", "Başvurun alındı say, 30 saniye yeter."),
    ("Hub <news@hub.test>", "Liman Hızlandırma Programı Başvuruları Başladı", "Startup başvurunuz için teşekkürler demek isteriz."),
    ("Hub <news@hub.test>", "Applications are open for the Aurora accelerator", "Apply before Friday."),
    ("Aurora <info@aurora.test>", "Finish your application to Aurora", "You're only a few steps away."),
    ("Mavi Banka <bilgi@mavibanka.test>", "Kredi kartı başvurunuz alındı", "Başvurunuz değerlendiriliyor."),
    ("Mavi Banka <bilgi@mavibanka.test>", "Hesap özetiniz hazır", "Başvurunuz için teşekkürler."),
    ("Yeşil Hava <no-reply@yesilhava.test>", "Biletiniz hazır", "Rezervasyon başvurunuz alındı. İyi uçuşlar, kariyer sayfamıza bakın."),
    ("Dükkan <siparis@dukkan.test>", "Siparişiniz alındı", "İade başvurunuz alınmıştır."),
    ("Yurt <noreply@okul.test>", "Yurt Başvurusu Bilgilendirme", "Başvurunuz alınmıştır, kayıt hakkı kazandınız."),
    ("CodeHost <noreply@codehost.test>", "A third-party OAuth application has been added", "The application was submitted successfully."),
    ("Careers Summit <info@summit.test>", "Career Summit başvurunuz alındı", "Etkinlikte görüşmek üzere."),
    ("Acme <jobs@acme.test>", "Verify your candidate account", "Thank you for applying."),
    ("Acme <jobs@acme.test>", "Reset your password for your candidate account", "Thanks for your application."),
    ("Bir Arkadaş <arkadas@gmail.com>", "Fwd: Thank you for applying to Acme", "We received your application for the role."),
])
def test_adverts_banks_tickets_shops_and_accounts_make_nothing(sender, title, text):
    assert A.build([], [letter("2027-01-05", sender, title, text)], {}) == []


# ------------------------------------------------------------------ what a mail says
@pytest.mark.parametrize("group, title, text, said", [
    ("job", "Application update", FILLER + "Unfortunately, we have decided to move forward with other candidates.", "rejected"),
    ("job", "Update", "After careful review you were not selected for the role.", "rejected"),
    ("job", "Your application", "We regret to inform you that the position has been filled.", "rejected"),
    ("job", "Başvuru sürecin hakkında", FILLER + "Değerlendirmemiz sonucunda başvurunuzu maalesef olumlu sonuçlandıramadık.", "rejected"),
    ("job", "Başvurunuz hk.", "Bu pozisyon için farklı adaylarla ilerleme kararı aldık.", "rejected"),
    ("job", "Başvurunuz hk.", "Süreciniz olumsuz sonuçlanmıştır.", "rejected"),
    ("program", "Your application", "We're sorry to say that your startup was not selected this time.", "rejected"),
    ("program", "Update: We couldn’t approve your Aurora application", "", "rejected"),
    ("job", "Next steps", "We would like to invite you to an interview next week.", "in_process"),
    ("job", "Complete your Acme assessment", "The test takes one hour.", "in_process"),
    ("job", "Video Mülakat Aşaması", "", "in_process"),
    ("job", "Başvurunuz", "Sizi teknik mülakata davet etmek istiyoruz.", "in_process"),
    ("job", "Good news", "We are pleased to offer you the Analyst position.", "offer"),
    ("job", "Teklif mektubunuz", "Ekteki belgeyi imzalayın.", "offer"),
    ("program", "Liman Bootcamp – Başvurunuz Kabul Edildi!", "", "offer"),
    ("program", "Aurora", "Congratulations, you have been selected.", "offer"),
    # Set phrases of an ordinary confirmation, which are about a case that has not happened.
    ("job", "Thank you for applying to Acme", "If you are not selected for this position, keep an eye on our jobs page.", "applied"),
    ("job", "Thank you for applying to Acme", "Unfortunately, we cannot reply to every candidate. If we move forward, "
     "we will invite you to an interview.", "applied"),
    ("job", "Başvurunuz alındı", "Maalesef tüm adaylara dönüş yapamıyoruz. Olumsuz olması halinde bilgi vereceğiz.", "applied"),
    ("job", "Başvurunuz alındı", "Uygun görülürse mülakata davet edileceksiniz.", "applied"),
    ("job", "Re: Tuesday", "Unfortunately my train is late.", ""),
    # A reply quotes the mail it answers; the quoted verdict is old news.
    ("job", "Re: Your application", "Thanks for the note.\n\nOn Mon, 4 Jan 2027 at 10:00, Acme wrote:\n> You were not selected.", ""),
])
def test_signals_in_english_and_turkish(group, title, text, said):
    assert A.signal(letter("2027-01-05", "Acme <jobs@acme.test>", title, text), group) == said


def test_a_verdict_after_the_snippet_needs_the_full_text():
    whole = FILLER + "Unfortunately, we have decided to move forward with other candidates."
    for text, status in ((whole[:200], "applied"), (whole, "rejected")):
        update = letter("2027-01-20", "Acme Careers <jobs@acme.test>", "Your application to Acme: an update", text)
        assert brief(A.build([], [CONFIRMED, update], {})) == [("Acme", "job", status)]


# ------------------------------------------------------------------ which row a mail belongs to
def test_a_second_application_after_the_first_ended_is_a_new_row():
    no = letter("2027-01-12", "Acme Careers <jobs@acme.test>", "Application update", "You were not selected.")
    later = letter("2027-01-15", "Acme Careers <jobs@acme.test>", "Thank you for applying to Acme", "Data Analyst position")
    assert brief(A.build([], [CONFIRMED, no, later], {})) == [("Acme", "job", "applied"), ("Acme", "job", "rejected")]


def test_two_roles_at_one_company_are_two_rows_and_a_status_mail_is_not_a_third():
    other = letter("2027-01-06", "Acme Careers <jobs@acme.test>", "Thank you for applying to Acme",
                   "We received your application for the Warehouse Planner position.")
    late = letter("2027-04-20", "Acme Careers <jobs@acme.test>", "Acme application: status update",
                  "Thank you for your application for the position of Data Analyst. We are still reviewing.")
    rows = A.build([], [CONFIRMED, other, late], {})
    assert sorted(r["role"] for r in rows) == ["Data Analyst", "Warehouse Planner"]


def test_an_organisers_newsletter_does_not_touch_the_application():
    mails = [letter("2027-01-05", "Liman <info@liman.test>", "Başvurunu aldık: Liman Hackathonu", "Hackathon başvurun bize ulaştı."),
             letter("2027-01-06", "Liman <info@liman.test>", "Haftalık haberler", "Bu hafta maalesef etkinlik programımız yok."),
             letter("2027-01-07", "Liman <info@liman.test>", "Liman Hackathonu başvuruları kapanıyor, son gün", "")]
    (row,) = A.build([], mails, {})
    assert row["status"] == "applied" and [m["date"] for m in row["mails"]] == ["2027-01-05"]


def test_a_private_mail_never_sets_the_status_of_an_automatic_row():
    friend = letter("2027-01-08", "Bir Arkadaş <arkadas@gmail.com>", "Re: Acme", "You were not selected for the role, right?")
    assert brief(A.build([], [CONFIRMED, friend], {})) == [("Acme", "job", "applied")]


def test_the_ledger_takes_over_an_automatic_row(tmp_path):
    for row in ("2027-01-05,Acme,Analyst,job,applied,,,\n",      # no mail terms given
                "2027-01-09,Acme Inc,Analyst,job,applied,,acme,\n",  # dated some days after the confirmation
                "2026-11-01,Acme,Analyst,job,draft,,acme,\n"):       # prepared long before it was sent
        rows = A.build(ledger(tmp_path, row), [CONFIRMED], {})
        assert [(r["auto"], r["status"], len(r["mails"])) for r in rows] == [("", "applied", 1)], row


# ------------------------------------------------------------------ undo
def test_a_removed_row_stays_away_and_can_come_back(tmp_path):
    path = A.undone_path(tmp_path)
    no = letter("2027-01-12", "Acme Careers <jobs@acme.test>", "Application update", "You were not selected.")
    key = A.build([], [CONFIRMED], {})[0]["auto"]
    A.write_undone(path, key, True)
    assert path.stat().st_mode & 0o777 == 0o600
    assert brief(A.build([], [CONFIRMED, no], A.read_undone(path))) == []  # later mail does not make the row again
    A.write_undone(path, key, False)
    assert brief(A.build([], [CONFIRMED, no], A.read_undone(path))) == [("Acme", "job", "rejected")]
    with pytest.raises(ValueError):
        A.write_undone(path, "../../etc", True)


def test_an_undone_status_returns_to_the_one_before(tmp_path):
    test = letter("2027-01-08", "Acme Careers <jobs@acme.test>", "Your Acme interview", "")
    no = letter("2027-01-12", "Acme Careers <jobs@acme.test>", "Application update", "You were not selected.")
    rows = A.build(ledger(tmp_path, "2027-01-05,Acme,Analyst,job,applied,,acme,\n"), [CONFIRMED, test, no], {})
    assert (rows[0]["status"], rows[0]["status_auto"]) == ("rejected", f"status:{no['key']}")
    rows = A.build(ledger(tmp_path, "2027-01-05,Acme,Analyst,job,applied,,acme,\n"), [CONFIRMED, test, no],
                   {rows[0]["status_auto"]: ""})
    assert (rows[0]["status"], rows[0]["status_auto"]) == ("in_process", f"status:{test['key']}")
    assert rows[0]["undone"][0]["key"] == f"status:{no['key']}"


# ------------------------------------------------------------------ filed records
def test_filed_records_add_applications_without_mail_and_their_outcome():
    sent = A.record("r1", "2027-01-05", "Liman Hackathon 2027 application submitted", "projects", "event")
    twin = A.record("r2", "2027-01-05", "Submitted the Liman Hackathon application", "projects", "event")
    other = [A.record("r3", "2027-01-05", "Aurora grant application saved as draft, not submitted", "opportunities", "event"),
             A.record("r4", "2027-01-05", "The new rule is not applied to lab tests", "projects", "fact"),
             A.record("r5", "2027-01-05", "Blue palette rejected for the website", "projects", "decision")]
    (row,) = A.build([], [], {}, records=[sent, twin, *other])
    assert (row["company"], row["type"], row["status"], row["record"]) == ("Liman Hackathon 2027", "competition", "applied", "r1")
    lost = A.record("r6", "2027-01-20", "Liman Hackathon application rejected", "projects", "event")
    assert brief(A.build([], [], {}, records=[sent, twin, lost])) == [("Liman Hackathon 2027", "program", "rejected")]


def test_filed_deadlines_skip_homework_known_dates_and_sent_applications():
    records = [A.record("d1", "2026-12-20", "Liman 2027 competition: deadline 15 Jan 2027, finals in May", "projects", "fact"),
               A.record("d2", "2026-12-20", "Aurora thesis group: 10 seats, due 31 Jan 2027", "opportunities", "fact"),
               A.record("d3", "2026-12-20", "Compulsory internship: winter window closes 3 Jan", "school", "fact"),
               A.record("d4", "2026-12-20", "ECON 1 HW2 due 9 Jan 2027", "school", "fact"),
               A.record("d5", "2026-12-20", "Demir hackathon application due 2027-01-12", "opportunities", "todo"),
               A.record("d6", "2026-12-20", "Chatbot deadline test fails at 30 ms", "projects", "fact")]
    known = [{"date": "2027-01-31", "title_en": "Aurora thesis application"},
             {"date": "2026-12-31", "title_en": "Internship form", "note_en": "Hard limit 3 Jan."}]
    rows = [{"date": "2026-12-28", "company": "Demir Hackathon Application", "status": "applied"}]
    assert [(d["date"], d["title"]) for d in A.deadlines(records, known, rows)] == [("2027-01-15", "Liman 2027 competition")]
    assert {d["date"] for d in A.deadlines(records, [], [])} == {"2027-01-15", "2027-01-31", "2027-01-03", "2027-01-12"}


def test_filed_wins_join_the_path_once():
    records = [A.record("w1", "2027-01-05", "Won 1st place at the Liman Simulation Hackathon (4 Jan 2027)", "projects", "event"),
               A.record("w2", "2027-01-06", "Team won the Liman Simulation Hackathon", "projects", "event"),
               A.record("w3", "2027-01-06", "Started work as a data analyst at Acme", "career", "event"),
               A.record("w4", "2027-01-06", "Second place on the shopping list goes to oats", "projects", "preference")]
    assert [(p["lane"], p["start"], p["auto"][:5]) for p in A.milestones(records, [])] == [
        ("award", "2027-01-04", "path:"), ("work", "2027-01-06", "path:")]
    known = [{"lane": "award", "title_en": "1st place, Liman Simulation Hackathon", "start": "2027-01-04"}]
    assert [p["lane"] for p in A.milestones(records, known)] == ["work"]


def test_records_are_read_from_front_matter(tmp_path):
    folder = tmp_path / "distillations" / "2027"
    folder.mkdir(parents=True)
    (folder / "a.md").write_text('---\ntype: note\ntitle: "Liman: deadline 15 Jan 2027"\nkind: Fact\ntopic: career\n'
                                 "date: 2027-01-02\nid: abc\n---\n\n# Body\nid: other\n", encoding="utf-8")
    (folder / "b.md").write_text("no front matter\n", encoding="utf-8")
    assert A.read_records(tmp_path) == [A.record("abc", "2027-01-02", "Liman: deadline 15 Jan 2027", "career", "fact")]


# ------------------------------------------------------------------ full text over IMAP (a fake server; no real mailbox)
def raw(subject, sender, body, day, html=None):
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, sender, ME
    msg["Date"] = f"{day} 10:00:00 +0300"
    msg["Message-ID"] = f"<{abs(hash((subject, day)))}@example.invalid>"
    msg.set_content(body)
    if html:
        msg.add_alternative(html, subtype="html")
    msg.add_attachment(b"%PDF" * 50, maintype="application", subtype="pdf", filename="form.pdf")
    return msg.as_bytes()


class FakeImap:
    """Answers like imaplib for Gmail and records every FETCH."""

    def __init__(self, messages):
        self.messages, self.fetches, self.readonly, self.shift = messages, [], None, 0

    def login(self, user, password):
        return "OK", [b""]

    def list(self):
        return "OK", [b'(\\All) "/" "[Gmail]/All Mail"']

    def select(self, mailbox, readonly=False):
        self.readonly = readonly
        return "OK", [b"1"]

    def response(self, code):
        return code, [b"7"]

    def uid(self, command, *args):
        if command == "SEARCH":
            low = int(args[1].split()[1].split(":")[0])
            return "OK", [" ".join(str(u) for u in sorted(self.messages) if u >= low).encode()]
        uids, spec = [int(x) for x in args[0].split(",")], args[1]
        self.fetches.append((uids, spec))
        limit, out = int(re.search(r"<0\.(\d+)>", spec)[1]), []
        for n, uid in enumerate(uids, 1):
            header, _, text = self.messages[uid].partition(b"\n\n")
            head = b"%d (UID %d X-GM-MSGID %d X-GM-THRID %d X-GM-LABELS (\\Inbox) BODY[HEADER] {9}" % (n, uid, 1000 + uid + self.shift, uid)
            out += [(head, header + b"\n\n"), (b" BODY[TEXT]<0> {9}", text[:limit]), b")"]
        return "OK", out

    def logout(self):
        return "BYE", [b""]


@pytest.fixture
def synced(tmp_path, monkeypatch):
    life, vault = tmp_path / "data" / "life", tmp_path / "vault"
    (life / "gmail").mkdir(parents=True)
    (life / "gmail" / "accounts").write_text(f"personal {ME}\n")
    ledger(vault, "2027-01-04,Beta,Intern,internship,applied,,beta.test,\n")
    server = FakeImap({
        1: raw("Thank you for applying to Acme", "Acme Careers <jobs@acme.test>", "We received your application for the role.", "Tue, 05 Jan 2027"),
        2: raw("Your order", "Shop <shop@shop.test>", "Private shopping list. " * 30, "Wed, 06 Jan 2027"),
        3: raw("Your application to Acme: an update", "Acme Careers <jobs@acme.test>",
               FILLER + "Unfortunately, we have decided to move forward with other candidates.", "Wed, 20 Jan 2027"),
        4: raw("A note from Beta", "Beta <people@beta.test>", "Open this mail in an HTML client.", "Thu, 21 Jan 2027",
               html=f"<style>p{{color:red}}</style><!-- 96 --><p>{FILLER}</p><p>We regret to inform you &amp; wish you luck.</p>")})
    monkeypatch.setattr(mail, "keyring_password", lambda label: "x")

    class Life:
        folder = life / "gmail" / ME

        @staticmethod
        def sync():
            return mail.sync(life, connect=lambda: server, vault=vault)

        @staticmethod
        def texts():
            return [json.loads(line) for line in (Life.folder / mail.TEXTS).read_text(encoding="utf-8").splitlines()]
    Life.server, Life.life, Life.vault = server, life, vault
    return Life


def test_only_application_mail_gets_its_full_text_and_only_once(synced):
    assert synced.sync() == {"personal": {"new": 4, "full_read": True, "application_texts": 3}}
    texts = {t["id"]: t["text"] for t in synced.texts()}
    assert set(texts) == {"1001", "1003", "1004"}  # the shop mail stays a 200-character snippet
    assert texts["1003"].endswith("move forward with other candidates.") and "%PDF" not in texts["1003"]
    assert texts["1004"].endswith("We regret to inform you & wish you luck.") and "color" not in texts["1004"]
    assert (synced.folder / mail.TEXTS).stat().st_mode & 0o777 == 0o600
    assert synced.server.readonly is True
    assert all("BODY.PEEK[" in spec and "BODY[" not in spec for _, spec in synced.server.fetches)
    assert "Private shopping list. " * 10 not in (synced.folder / "messages.jsonl").read_text()
    before = len(synced.server.fetches)
    assert synced.sync() == {"personal": {"new": 0, "full_read": False, "application_texts": 0}}
    assert len(synced.server.fetches) == before


def test_full_texts_change_the_status_that_the_snippet_could_not(synced):
    synced.sync()
    texts = mail.application_texts(synced.life)
    lines = [json.loads(x) for x in (synced.folder / "messages.jsonl").read_text(encoding="utf-8").splitlines()]

    def rows(use):
        mails = [A.mail(m["time"], m["time"][:10], m["subject"], m["from"], m["to"], m["snippet"]) for m in lines]
        for m in mails:
            m["text"] = use.get(m["key"]) or m["text"]
        return dict((r["company"], r["status"]) for r in A.build(A.read_ledger(synced.vault / A.LEDGER), mails, {}))
    assert rows({}) == {"Acme": "applied", "Beta": "applied"}
    assert rows(texts) == {"Acme": "rejected", "Beta": "rejected"}


def test_removing_an_application_drops_its_text(synced):
    synced.sync()
    key = A.build([], [A.mail("2027-01-05T07:00:00Z", "2027-01-05", "Thank you for applying to Acme",
                              "Acme Careers <jobs@acme.test>", ME, "We received your application for the role.")], {})[0]["auto"]
    A.write_undone(A.undone_path(synced.life.parent), key, True)
    synced.sync()
    assert [t["id"] for t in synced.texts()] == ["1004"]


def test_a_renumbered_mailbox_never_stores_the_wrong_text(synced, monkeypatch):
    original = mail.fetch_texts

    def renumbered(conn, *args, **kwargs):
        conn.shift = 5
        return original(conn, *args, **kwargs)
    monkeypatch.setattr(mail, "fetch_texts", renumbered)
    assert synced.sync()["personal"]["application_texts"] == 0
    assert not (synced.folder / mail.TEXTS).exists()


def test_a_failed_text_fetch_keeps_the_synced_mail(synced, monkeypatch):
    def broken(*args, **kwargs):
        raise mail.imaplib.IMAP4.error("connection lost")
    monkeypatch.setattr(mail, "fetch_texts", broken)
    report = synced.sync()
    assert report["personal"]["new"] == 4 and report["application texts"].startswith("error: error: connection lost")
    monkeypatch.undo()
    monkeypatch.setattr(mail, "keyring_password", lambda label: "x")
    assert synced.sync()["personal"] == {"new": 0, "full_read": False, "application_texts": 3}


def test_today_is_the_floor_of_an_empty_ledger():
    assert A.since([], date(2027, 1, 10)) == "2026-01-10"
