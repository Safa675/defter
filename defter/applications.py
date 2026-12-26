"""Read applications out of mail and filed records with fixed rules; no text leaves the machine.

The ledger (`applications.csv` in the vault) belongs to whoever edits it, and nothing here writes to it. Automatic rows,
statuses and deadlines are worked out again from the same mail every time, so a second sync cannot add a second row, and
an automatic row gives way as soon as the ledger lists the same application. The only thing stored is what the owner
undid: a list of keys (`read_undone`). A key is made from the mail or record itself, so it survives a rebuilt database.
"""
from __future__ import annotations

import csv
import functools
import hashlib
import html
import json
import os
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from email.utils import parseaddr
from pathlib import Path

LEDGER = Path("notes/personal/career/applications.csv")
CAREER = Path("notes/personal/career/career.json")
STATUSES = ("draft", "applied", "in_process", "offer", "answered", "rejected", "no_reply", "withdrawn")
WAITING = ("draft", "applied", "in_process")
PROGRAM_TYPES = ("accelerator", "grant", "competition", "program")
UNDO_KEY = re.compile(r"(app|status|due|path):[0-9a-f]{16}")
SAME_DAYS = 45   # a second confirmation this long after the first is a new application
EARLY_DAYS = 14  # a ledger row may be dated this long after the mail that confirms it


# ------------------------------------------------------------------ text
@functools.lru_cache(maxsize=40000)
def fold(text: str) -> str:
    """Lower case without Turkish or other accents, invisible characters or HTML entities."""
    text = html.unescape(text or "").replace("İ", "i").replace("I", "i").lower().replace("ı", "i").replace("’", "'")
    if text.isascii():
        return re.sub(r"\s", " ", text)
    return "".join(" " if c.isspace() else c for c in unicodedata.normalize("NFKD", text)
                   if not unicodedata.combining(c) and unicodedata.category(c) != "Cf")


def _rx(*parts: str) -> re.Pattern:
    return re.compile("|".join(parts))


def own_words(text: str) -> str:
    """The new part of a mail: quoted earlier mail below a reply is not news."""
    text = re.split(r"\n\s*(?:On .{5,200}wrote:|.{0,200}(?:şunu yazdı|tarihinde.{0,120}yazdı)\s*:|-{2,}\s*(?:Original|Forwarded|"
                    r"Özgün|Orijinal|İletilen).{0,40}-{2,}|(?:From|Kimden):\s.+\n)", text or "", maxsplit=1)[0]
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(">"))


# ------------------------------------------------------------------ rules (all patterns run on folded text)
NOISE = _rx(r"confirm your (identity|email)", r"verify your", r"one-?time (pass|code)", r"passcode", r"password", r"sifre",
            r"candidate account", r"job (alert|recommendation)", r"profile .*(created|deleted)", r"^(?!.*program).*hos ?geldin")
# Calls to apply, job adverts and reminders about an unfinished form. Checked on the subject.
NEWS = _rx(r"is ilan", r"job alert", r"jobs? (for you|you may|matching)", r"pozisyonlarina basvur", r"basvuru yapin",
           r"basvuru\w*( surec\w*| sure\w*)?( icin)? .{0,12}(basladi|devam ediyor|uzatildi|acildi|kapaniyor|son cagri|son gun)",
           r"\bson (cagri|gun|basvuru|saatler)", r"basvuru (cagrisi|daveti)", r"applications? (are |is )?(now )?(open|clos)",
           r"apply (now|today|by|before)", r"last (chance|reminder|call)", r"incomplete", r"dikkatine", r"newsletter",
           r"bulten", r"(finish|complete|continue)( to)? your .{0,20}application", r"basvurunuzu tamamlayin",
           r"running out", r"help with your application", r"is teklif\w+ .{0,30}al", r"hiring now", r"firsati")
# Forms that also answer "your application was received" but are not a job, a programme or a grant.
VETO = _rx(r"\byurt\b", r"\bdorm", r"\bcimer\b", r"erasmus", r"hakem heyeti", r"\bvize\b", r"pasaport", r"kredi (kart|basvuru)",
           r"credit card", r"\bloan\b", r"sigorta", r"insurance", r"abonelik", r"subscription", r"waitlist", r"wait list",
           r"(early|upgraded|beta) access", r"oauth", r"github application", r"mentorluk", r"mentorship", r"etkinligi icin",
           r"\bsummit\b", r"webinar", r"\bzirve", r"konferans", r"conference", r"uyelik", r"membership", r"loyalty",
           r"anket", r"survey", r"kayit hakki", r"\btickets?\b", r"\bbilet", r"siparis", r"your order", r"\brma\b", r"refund",
           r"\biade\b", r"\babone", r"scholarship portal", r"ogrenci bilgi sistemi", r"sinav\w* basvuru", r"visa application")
CONFIRM = _rx(r"(thanks|thank you) for (applying|completing your application|your (recent )?(job )?application|"
              r"submitting (your|an) (application|cv|resume))",
              r"applications? (was |has been |is |have been )?(successfully )?(received|submitted)",
              r"application .{0,60}(has|was) (been )?(successfully )?(received|submitted|sent)",
              r"received your (online |job )?(application|cv|resume)", r"congratulations on applying",
              r"completed your application", r"your application (at|to) .{2,60} as a guest",
              r"basvuru\w* (basariyla |basarili (bir )?sekilde |tarafimiza |bize )?"
              r"(alindi|alinmis|ulasti|ulasmis|iletildi|iletilmis|gonderildi|tamamlandi|tamamlanmis|aldik)",
              r"basvuru (asamasi |sureci )?tamamlan", r"basvurunu(zu)? (basariyla )?aldik", r"basvuru\w* icin (cok )?tesekkur")
# A subject that reports on an application already sent; it never starts a second one at the same place.
OUTCOME = _rx(r"\b(update|status|outcome|result|results|decision|reminder|action (required|needed))\b", r"^re:", r"sonuc", r"durumu?\b",
              r"hatirlatma")

CONDITION = _rx(r"\b(if|should you|in case|unless|whether|eger|halinde|durumunda|takdirde)\b", r"\bonly\b.{0,60}\bcontact",
                r"\b(?!course|universe|nurse|purse|horse|reverse|diverse|adverse|parse)\w*[aeiu]rs[ae](n|niz|k|lar|ler)?\b",
                r"\w+m[ae]zs[ae]\w*")
NO_ANSWER_TO_ALL = _rx(r"(respond|reply|contact|feedback|write back|donus|yanit|cevap).{0,60}\b(every|all|each|individual\w*|tum|her)\b",
                       r"\b(every|all|each|tum|her)\b.{0,60}(respond|reply|contact|feedback|donus|yanit|cevap)")
REJECTED = _rx(
    r"regret to (inform|let|tell|say|advise)", r"sorry to (say|inform|tell|let)",
    r"(decided|chosen|elected|opted) (not to|to not) (move|proceed|progress|continue|advance|select|pursue|go)",
    r"(move|moving|go|going|proceed|proceeding|progress|progressing|forward|continue|continuing) (forward |ahead )?with "
    r"((an)?other|different) (candidate|applicant|startup|team|compan)",
    r"not be (moving|proceeding|progressing|advancing|taking|continuing|considered|able to (move|offer|proceed|accept))",
    r"(was|were|is|are|been|been|wasn't|weren't) (unfortunately )?not (been )?(selected|successful|shortlisted|accepted|chosen|approved|admitted)",
    r"(wasn't|weren't|has not been|have not been|hasn't been) (selected|successful|shortlisted|accepted|chosen|approved)",
    r"\bunsuccessful\b", r"unable to (offer you|move|proceed|accept your|approve)",
    r"(couldn't|could not|can't|cannot) (approve|accept|offer you|move|proceed)",
    r"no longer (being considered|under consideration|in consideration|considering)",
    r"(position|role|vacancy) (has been|was|is) (now )?(filled|closed|cancell?ed)", r"application .{0,30}(declined|rejected)",
    r"olumsuz (sonuc|deger|yanit|donus|olarak|bir)", r"olumsuz\w*\s*$", r"uygun (bulunma|gorulme|degil)", r"reddedil",
    r"(secil|kabul edil|onaylan|degerlendirmeye alin)(e?m[ae])(di|mis|dig)",
    r"(diger|baska|farkli) aday\w*( ile| uzerinden)? .{0,40}(devam|ilerle|surdur)", r"(ilerle|devam ed)[ey]em[ei]",
    r"olumlu .{0,30}(sonuclanm[ae]|donus yapam|yanit verem|degerlendirilem|degerlendirem)")
WEAK_NO = _rx(r"\bunfortunately\b", r"\bmaalesef\b", r"\buzulerek\b")
ABOUT = _rx(r"\b(application|applying|applied|candida\w+|position|role|interview\w*|recruit\w*|hiring|internship|shortlist\w*)\b",
            r"\bbasvur\w*", r"\baday(lar|lig|in|imiz)\w*", r"pozisyon", r"mulakat", r"\bstaj\w*", r"degerlendir", r"\bsecil",
            r"\bsecem", r"ilerle", r"\bstartup", r"programi?miz", r"yer vere?m")
STEP_TITLE = _rx(r"\bassessment\b", r"\binterview\b", r"mulakat", r"teknik test", r"casebot", r"ingilizce testi",
                 r"case study", r"online test", r"on degerlendirme", r"next (steps?|stage|round)")
STEP = _rx(r"(like|pleased|happy|excited|delighted|glad) to invite you",
           r"invite you to (an? |the |our |your )?.{0,30}(interview|assessment|call|test|round|stage|meeting)",
           r"been (selected|shortlisted|invited|chosen) (for|to) .{0,50}(interview|assessment|next|stage|round|test|final)",
           r"(advanced|moved|progressed|passed|made it|moving you|move you|selected) .{0,30}(next|final|second|following|further) (stage|round|step|phase)",
           r"(schedule|book) (a|an|your) .{0,20}(interview|call)", r"interview (is |has been )?(confirmed|scheduled)",
           r"(mulakat|gorusme|test|sinav|sunum)\w* .{0,30}davet", r"davet (ed|et)\w* .{0,40}(mulakat|gorusme|test)",
           r"(sonraki|ikinci|son|final|yeni) (asama|tur|adim)\w* .{0,30}(gec|davet|kal|hak kazan|yuksel)",
           r"son asamaya kadar geldi", r"on eleme\w* gec", r"bir adim daha yaklas", r"yari ?final")
OFFER = _rx(r"(pleased|happy|delighted|excited|thrilled|glad) to (offer|extend)", r"\boffer letter\b",
            r"(job|formal|employment|internship) offer\b", r"offer(ing)? you (the|a|an|our) .{0,60}(position|role|internship|job)",
            r"teklif mektub", r"is teklifi(miz|nizi|niz)", r"pozisyon\w* .{0,30}teklif et")
ACCEPTED = _rx(r"application (has been|was|is) (accepted|approved)", r"(you|you've|you have|team|startup) (been )?accepted (in)?to",
               r"(you're|you are|you've been|you have been|has been) (selected|accepted)", r"basvuru\w* (kabul edil(di|mis)|onaylan(di|mis))",
               r"kabul edildin", r"tebrikler.{0,60}programi?\w* hos geldin", r"^(tebrikler|congratulations).{0,80}(selected|accepted|kabul|basvuru)")

JOB = _rx(r"\b(position|role|jobs?|vacancy|internships?|intern|trainee|recruit\w*|hiring|talent acquisition|candidate|careers?|resume|cv)\b",
          r"\bstaj\w*", r"pozisyon", r"kariyer", r"\baday(imiz|lik)", r"ozgecmis", r"insan kaynaklari", r"human resources",
          r"resourcing team", r"people team", r"(sirketindeki|bunyesindeki) ")
GRANT = _rx(r"\bgrants?\b", r"\bhibe", r"tubitak", r"\bbigg", r"kosgeb", r"cloud program", r"startup credits?",
            r"destek programi", r"\bstartups (application|basvuru)")
COMPETITION = _rx(r"hackathon", r"yarisma", r"competition", r"challenge", r"ideathon", r"creathon", r"\bcup\b", r"\bodul")
ACCELERATOR = _rx(r"accelerat", r"incubat", r"hizlandirma", r"kulucka", r"founder", r"\bbatch\b", r"y combinator", r"techstars",
                  r"demo day", r"bootcamp", r"\bventures?\b", r"girisim\w*", r"your startup", r"for startups", r"melekleri",
                  r"angel (network|investor)", r"teknopark", r"tekmer")

# Hosts that send mail for many employers or organisers: their address says nothing about who is writing.
PLATFORMS = {
    "myworkday": "Workday", "workday": "Workday", "workablemail": "Workable", "workable": "Workable", "lever": "Lever",
    "greenhouse": "Greenhouse", "greenhouse-mail": "Greenhouse", "ashbyhq": "Ashby", "smartrecruiters": "SmartRecruiters",
    "successfactors": "SuccessFactors", "sapsf": "SuccessFactors", "recruitee": "Recruitee", "teamtailor": "Teamtailor",
    "teamtailor-mail": "Teamtailor", "breezy": "Breezy", "icims": "iCIMS", "jobvite": "Jobvite", "taleo": "Taleo",
    "oraclecloud": "Oracle", "personio": "Personio", "bamboohr": "BambooHR", "peoplise": "Peoplise", "hrpeak": "HRPeak",
    "recruspace": "Recruspace", "talentbench": "TalentBench", "kariyer": "Kariyer.net", "youthall": "Youthall",
    "linkedin": "LinkedIn", "indeed": "Indeed", "indeedemail": "Indeed", "pinpointhq": "Pinpoint", "eightfold": "Eightfold"}
SHARED = {*PLATFORMS, "coderspace", "formresponse", "airtable", "tally", "typeform", "google", "f6s", "devpost", "eventbrite",
          "luma", "calendly"}
PERSONAL = {"gmail", "googlemail", "hotmail", "outlook", "live", "yahoo", "icloud", "proton", "protonmail", "yandex", "me"}
SECOND_LEVEL = {"com", "co", "org", "net", "edu", "gov", "ac", "k12", "bel", "gen"}

_ROLE_WORDS = (r"human resources?|talent acquisition|people (team|ops|operations)|resourcing team|recruit(ing|ment|er|ers)?( team)?|"
               r"hiring( team)?|careers?|jobs?|insan kaynaklar[ıi]|kariyer|ekibi|no-?reply|notifications?|admissions?|apply|team|hr|ik")


# ------------------------------------------------------------------ names
_parse = functools.lru_cache(maxsize=20000)(parseaddr)  # the same few senders write most of the mail


def host(address: str) -> str:
    """The part of a mail domain that names its owner: `hire.lever.co` gives `lever`, `mail.acme.com.tr` gives `acme`."""
    labels = address.rpartition("@")[2].lower().split(".")
    if len(labels) > 2 and labels[-2] in SECOND_LEVEL:
        return labels[-3]
    return labels[-2] if len(labels) > 1 else labels[0]


_COMMON = set("the a an and of for to in at as inc ltd llc gmbh co corp company group sirketi ve ile icin program programi "
              "programme internship intern staj application basvuru basvurusu global turkiye turkey istanbul izmir".split())


@functools.lru_cache(maxsize=40000)
def tokens(name: str) -> frozenset[str]:
    words = frozenset(w for w in re.split(r"[^a-z0-9]+", fold(name)) if len(w) > 1 or w.isdigit())
    return words - _COMMON or words


def _near(a: str, b: str) -> bool:
    """Same word up to a Turkish ending ("hackathon" and "hackathonu"); numbers must be equal."""
    if a == b:
        return True
    short, long = sorted((a, b), key=len)
    return len(short) >= 4 and not short.isdigit() and long.startswith(short) and len(long) - len(short) <= 4


def same_name(a: str, b: str) -> bool:
    left, right = sorted((tokens(a), tokens(b)), key=len)
    return bool(left) and all(any(_near(x, y) for y in right) for x in left)


def shares(a: str, b: str) -> int:
    left, right = tokens(a), tokens(b)
    return sum(any(_near(x, y) for y in right) for x in left)


def _clean(name: str) -> str:
    name = re.sub(r"\s+", " ", re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]", "", name)).strip(" \t\"'’.,:;!|–—-")
    name = re.sub(r"^(an?|the|our|your) ", "", name)  # lower case only: "a spring hackathon", but "The Harbour"
    return name if 1 < len(name) <= 80 else ""


def sender_name(sender: str) -> str:
    """Who writes, without "Careers", "HR team" and the like; empty when the sender is only a platform or an address."""
    display, address = _parse(sender)
    display = re.split(r"\s[|:]\s|/|:\s| via | at ", display)[0]
    name = _clean(re.sub(rf"\b({_ROLE_WORDS}|{'|'.join(PLATFORMS)})\b", " ", display, flags=re.I))
    if name and "@" not in name and re.sub(r"\W", "", fold(name)) not in SHARED | {fold(v) for v in PLATFORMS.values()}:
        return name
    owner, local = host(address), address.partition("@")[0]
    if owner in SHARED:
        plain = re.fullmatch(r"[a-z][a-z-]{2,30}", local.lower())
        generic = re.search(rf"^({_ROLE_WORDS}|notifier|mailer|info|hello|system|careers|jobs|support|contact|hiring)$", local, re.I)
        return local.replace("-", " ").title() if plain and not generic else ""
    return owner.replace("-", " ").title() if owner not in PERSONAL else ""


_TO = re.compile(r"\b(?:applying|application|applied|candidacy)\s+(?:to|at|with|for a job at)\s+(?:the\s+)?(.+?)"
                 r"(?:\s+(?:as|for|was|has|is|and|we)\b|\s[-–|]\s|[!.,|:]|$)", re.I)
_FOR = re.compile(r"\b(?:applying|application|applied|apply|interest)\s+(?:for|in)\s+(?:the\s+)?(?:(?:position|role|job)\s+(?:of|as|for)\s+)?"
                  r"(.+?)(?:\s+(?:at|with|was|has|is|position|role|and|we)\b|\s[|]\s|[!.,|]|$)", re.I)
_AFTER = re.compile(r"(?:application received|application submitted|başvurunu(?:zu)? aldık|başvurunuz alındı|"
                    r"başvurun(?:uz)? alındı[^!:]*)\s*[:!]\s*(.+)$", re.I)
_BEFORE = re.compile(r"^(.+?)\s+(?:(?:job|staj)\s+)?(?:application\s+(?:was |has been )?(?:successfully )?(?:submitted|received)|"
                     r"(?:için\s+)?(?:staj\s+)?başvuru\w*)\b", re.I)


_YOUR = re.compile(r"\byour (.+?) application\b(?! (?:to|at|for)\b)", re.I)
_AT = re.compile(r"^(?P<company>.+?) (?:şirketindeki|bünyesindeki) (?P<role>.+?) (?:pozisyonu(?:na)? )?(?:için )?başvuru", re.I)


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", "".join(c for c in html.unescape(text or "") if unicodedata.category(c) != "Cf"))


def name_in_title(title: str) -> str:
    """The programme a subject names in so many words, or nothing."""
    title = re.sub(r"^((re|ynt|fwd|fw|ilt)\s*:\s*)+", "", _plain(title), flags=re.I)
    if m := _AFTER.search(title):
        return _clean(m[1])
    for pattern in (_TO, _FOR, _YOUR):
        if (m := pattern.search(title)) and _clean(m[1]):
            return _clean(m[1])
    if (m := _BEFORE.search(title)) and tokens(m[1]) - {"your", "tebrikler", "the", "for", "thanks"}:
        return _clean(re.sub(r"^(tebrikler|congratulations|your)\b[!:,]?\s*", "", m[1], flags=re.I))
    return ""


def name_program(title: str, sender: str) -> str:
    if name := name_in_title(title):
        return name
    title = _plain(title)
    for part in re.split(r"\s[|–—]\s|:\s|!\s", title):
        if (COMPETITION.search(fold(part)) or GRANT.search(fold(part)) or ACCELERATOR.search(fold(part))) and _clean(part):
            return re.sub(r"['’]?\s*n?[ae] hoş geldin\w*.*$", "", _clean(part), flags=re.I)
    return sender_name(sender)


def name_job(title: str, text: str, sender: str) -> tuple[str, str]:
    """(company, role) from a confirmation; either may be empty."""
    title, text = _plain(title), _plain(text)
    if m := _AT.search(title):
        return _clean(m["company"]), _clean(m["role"])
    from_title = _TO.search(title)
    company = (_clean(from_title[1]) if from_title else "") or sender_name(sender)
    if not company:
        found = _TO.search(text)
        company = _clean(found[1]) if found else ""
    role = ""
    for source, pattern in ((title, _AFTER), (title, _FOR), (title, _BEFORE), (text, _FOR)):
        m = pattern.search(source)
        candidate = _clean(m[1]) if m else ""
        candidate = re.sub(r"\s+(position|role|job|pozisyonu)$", "", candidate, flags=re.I)
        if candidate and not same_name(candidate, company or " ") and not re.match(r"(your?|a|our|joining|working|this|bir|başvuru\w*|tebrikler|thanks?)\b", candidate, re.I):
            role = candidate
            break
    return company, role


# ------------------------------------------------------------------ one mail
def mail_key(start_utc: str, title: str, sender: str) -> str:
    """The same for one mail in two mailboxes, and after the database is rebuilt."""
    instant = datetime.fromisoformat(start_utc)
    instant = (instant if instant.tzinfo else instant.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    raw = "\0".join((instant.isoformat(timespec="seconds"), title or "", _parse(sender or "")[1].lower()))
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def mail(start_utc: str, day: str, title: str, sender: str, to: str, text: str, direction: str = "in",
         thread: str | None = None, **extra) -> dict:
    """The common form of a mail, from the database or from a sync file. `text` is the full text when there is one."""
    title, sender = title or "", sender or ""
    display, address = _parse(to if direction == "out" else sender)
    return {"address": address.lower(), "owner": host(address), "display": display if direction != "out" else "",
            **{"key": mail_key(start_utc, title, sender), "at": start_utc, "date": day, "title": title, "from": sender,
            "to": to or "", "text": text or "", "out": direction == "out", "thread": thread}, **extra}


def _sentences(text: str) -> list[str]:
    flat = fold(re.sub(r"[ \t]+", " ", own_words(text)).replace("\n", " \u2029 "))
    # A line break inside a sentence is only wrapping, so a break ends a sentence only when a blank line follows.
    flat = re.sub(r"\s*\u2029\s*\u2029[\s\u2029]*", ". ", flat).replace("\u2029", " ")
    return [re.sub(r"\s+", " ", s).strip() for s in re.split(r"(?<=[.!?…;])\s+|\s[•|]\s", flat) if s.strip()]


def is_rejection(title: str, text: str) -> bool:
    for sentence in [fold(title), *_sentences(text)]:
        if CONDITION.search(sentence) or NO_ANSWER_TO_ALL.search(sentence):
            continue
        if REJECTED.search(sentence) or WEAK_NO.search(sentence) and ABOUT.search(sentence):
            return True
    return False


def signal(item: dict, group: str) -> str:
    """What a mail says about an application: rejected, offer, in_process, applied, or nothing."""
    title = fold(item["title"])
    if NOISE.search(title) or NEWS.search(title):
        return ""
    if is_rejection(item["title"], item["text"]):
        return "rejected"
    said = [s for s in [title, *_sentences(item["text"])] if not CONDITION.search(s)]
    confirms = bool(CONFIRM.search(title))
    if any(OFFER.search(s) for s in said):
        return "offer"
    if not confirms and (STEP_TITLE.search(title) or any(STEP.search(s) for s in said)):
        return "in_process"
    if group == "program" and any(ACCEPTED.search(s) for s in said):
        return "offer"
    return "applied" if confirms or any(CONFIRM.search(s) for s in said) else ""


_MAYBE = re.compile(r"appl|ba[sş]vur|\bcv\b|resume|programı|programi", re.I)


def classify(item: dict) -> tuple[str, str] | None:
    """(group, type) of the application a mail talks about, or None when it is not about one."""
    if item["out"] or item["owner"] in PERSONAL or not (_MAYBE.search(item["title"]) or _MAYBE.search(item["text"])):
        return None
    title, sender, text = fold(item["title"]), fold(item["from"]), fold(item["text"][:1500])
    head = f"{title} {sender}"
    if NOISE.search(title) or NEWS.search(title) or VETO.search(head) \
            or VETO.search(text[:400]) and not JOB.search(head):
        return None
    platform = item["owner"] in PLATFORMS
    for where in (head, text):
        if platform or JOB.search(where) and not (GRANT.search(where) or COMPETITION.search(where)):
            return "job", "internship" if re.search(r"\bintern(ship)?s?\b|\bstaj", f"{title} {text}") else "job"
        for kind, pattern in (("competition", COMPETITION), ("grant", GRANT), ("accelerator", ACCELERATOR)):
            if pattern.search(where):
                return "program", kind
    # Nothing else is confirmed with these words, even when the mail says no more than that.
    return ("job", "job") if re.search(r"(thanks|thank you) for applying to ", title) else None


# ------------------------------------------------------------------ the ledger and what was undone
def read_ledger(path: Path) -> list[dict]:
    out = []
    for row in read_rows(path, {"date", "company", "role", "type", "status", "channel", "mail", "note"}):
        date.fromisoformat(row["date"])
        if not row["company"] or row["status"] not in STATUSES:
            raise ValueError(f"invalid application: {row['company'] or row['date']}")
        terms = [t.strip().casefold() for t in row.pop("mail").split("|") if t.strip()]
        out.append({**row, "group": "program" if row["type"] in PROGRAM_TYPES else "job", "terms": terms, "mails": [],
                    "auto": "", "status_auto": ""})
    return sorted(out, key=lambda a: a["date"], reverse=True)


def read_rows(path: Path, required: set[str]) -> list[dict]:
    try:
        f = path.open(encoding="utf-8-sig", newline="")
    except FileNotFoundError:
        return []
    with f:
        reader = csv.DictReader(f, strict=True)
        if not required.issubset(reader.fieldnames or []):
            raise ValueError(f"invalid {path.name} header")
        rows = []
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"invalid {path.name} row {reader.line_num}")
            rows.append({k: v.strip() for k, v in row.items()})
        return rows


def undone_path(data_dir: Path) -> Path:
    return data_dir / "config" / "career-undone.json"


def read_undone(path: Path) -> dict[str, str]:
    """Key -> time of every automatic change the owner undid."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("invalid career-undone.json")
    return {k: str(v) for k, v in data.items() if UNDO_KEY.fullmatch(k)}


def write_undone(path: Path, key: str, undone: bool) -> None:
    if not UNDO_KEY.fullmatch(key):
        raise ValueError("invalid key")
    data = read_undone(path)
    if undone:
        data[key] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    else:
        data.pop(key, None)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


# ------------------------------------------------------------------ matching
def _days(a: str, b: str) -> int:
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def _mentions(row: dict, item: dict) -> bool:
    """The subject or sender names the company or programme; a year in the name may be missing or short ("'26")."""
    words = tokens(f"{item['title']} {item['display']}")
    name = tokens(row["company"])
    name = {w for w in name if not re.fullmatch(r"(19|20)\d\d", w)} or name
    return all(any(_near(w, x) for x in words) for w in name)


def _belongs(row: dict, item: dict) -> bool:
    """Is a later mail about this application? A ledger row says how to find its mail; other rows know their sender."""
    if row["terms"]:
        return any(t in f"{item['title']}\n{item['from']}\n{item['to']}".casefold() for t in row["terms"]) \
            and not (NOISE.search(title := fold(item["title"])) or NEWS.search(title))
    address, owner = item["address"], item["owner"]
    threaded = item["thread"] and item["thread"] in row.get("threads", ())
    named = _mentions(row, item)
    if not (threaded or named or address and address == row.get("address") or owner and owner == row.get("owner")):
        return False
    title = fold(item["title"])
    if NEWS.search(title) or NOISE.search(title):
        return False
    if threaded:
        return True
    about = bool(ABOUT.search(f"{title} {fold(item['text'][:600])}"))
    if address and address == row.get("address"):
        return named or owner not in SHARED and (row["group"] == "job" or bool(re.search(r"\bapplication\b|basvuru", title)))
    if row["group"] == "job" and owner and owner == row.get("owner") and owner not in SHARED | PERSONAL:
        return about
    return named and about and owner not in PERSONAL


def _other_program(row: dict, item: dict) -> bool:
    """The subject names a different programme of the same organiser: "Acme Weekend" is not "Acme"."""
    name = name_in_title(item["title"]) if row["group"] == "program" else ""
    return bool(name) and len(tokens(name)) - shares(name, row["company"]) >= 2 and not same_name(row["company"], name) \
        or bool(name) and len(tokens(row["company"])) == 1 and len(tokens(name)) >= 3


def _confirms(row: dict, item: dict, company: str, role: str) -> bool:
    """Does a confirmation belong to this row, rather than to a new application at the same place?"""
    if not (_belongs(row, item) or same_name(row["company"], company)):
        return False
    if row["status"] == "draft":
        return True
    if row.get("closed") and row["closed"] <= item["date"]:
        return False
    gap = _days(row.get("confirmed") or row["date"], item["date"])
    if gap < (-EARLY_DAYS if not row["auto"] else 0) or gap > SAME_DAYS and not OUTCOME.search(fold(item["title"])):
        return False
    # Roles are compared only between two mails; a ledger may name the role in another language.
    return not (role and row.get("mail_role")) or shares(role, row["mail_role"]) > 0


def _apply(row: dict, status: str, key: str, day: str, undone: dict, filed: dict | None = None) -> None:
    now = row["status"]
    moves = ((status == "applied" and now == "draft") or (status == "in_process" and now in ("draft", "applied", "no_reply"))
             or (status == "offer" and now in (*WAITING, "answered", "no_reply"))
             or (status == "rejected" and now in (*WAITING, "answered", "no_reply")))
    if not moves:
        return
    if f"status:{key}" in undone:
        row.setdefault("undone", []).append({"key": f"status:{key}", "company": row["company"], "status": status, "date": day})
        return
    row["status"], row["status_auto"] = status, f"status:{key}"
    if filed:
        row["record"] = filed["id"]
    if status == "rejected":
        row["closed"] = day


def build(ledger: list[dict], mails: list[dict], undone: dict, ignore: list[str] = (), records: list[dict] = ()) -> list[dict]:
    """Every application, newest first: ledger rows plus the ones only mail or filed records know about.

    Rows are changed in place. A row the owner removed stays in the result with `removed`, so its later mail still
    lands there instead of making the row again.
    """
    rows = ledger
    # One mail can sit in more than one mailbox; the copy with the most words wins, not the one padded with invisible characters.
    best: dict[str, dict] = {}
    for m in mails:
        if m["key"] not in best or sum(map(str.isalnum, m["text"])) > sum(map(str.isalnum, best[m["key"]]["text"])):
            best[m["key"]] = m
    events = [(m["at"], "mail", m) for m in best.values()] + [(f"{r['date']}T23:59:59+00:00", "record", r) for r in records]
    for _, source, item in sorted(events, key=lambda e: (datetime.fromisoformat(e[0]), e[1])):
        if source == "record":
            _file_record(rows, item, undone)
            continue
        kind = classify(item)
        said = signal(item, kind[0]) if kind else ""
        row = None
        # A verdict starts a row only when its subject names the application: some places never confirm one.
        starts = said == "applied" or said in ("offer", "rejected") and re.search(r"\bapplication\b|basvuru|programi", fold(item["title"]))
        if kind and said and row is None and starts:
            company, role = (name_job(item["title"], item["text"], item["from"]) if kind[0] == "job"
                             else (name_program(item["title"], item["from"]), ""))
            fits = [r for r in rows if r["group"] == kind[0] and (_confirms(r, item, company, role) if said == "applied" else
                    r["date"] <= item["date"] and not r.get("closed") and not _other_program(r, item)
                    and (_belongs(r, item) or same_name(r["company"], company)))]
            row = max(fits, key=lambda r: (shares(role, r["role"]) if role else 0, not r.get("confirmed"), r["date"]), default=None)
            ignored = kind[0] == "job" and any(t in f"{item['title']}\n{item['from']}".casefold() for t in ignore)
            if row is None and company and not ignored:
                row = _new_row(item, kind, company, role, undone)
                rows.append(row)
            if row is not None and said == "applied":
                row["confirmed"], row["mail_role"] = item["date"], role or row.get("mail_role", "")
        if row is None:
            fits = [r for r in rows if r["date"] <= item["date"] and _belongs(r, item)]
            row = max(fits, key=lambda r: (item["thread"] in r.get("threads", ()), not r.get("closed"), r["date"]), default=None)
        if row is None:
            continue
        row["mails"].append(item)
        if item["thread"]:
            row.setdefault("threads", set()).add(item["thread"])
        if not item["out"] and (row["terms"] or item["owner"] not in PERSONAL):
            _apply(row, signal(item, row["group"]), item["key"], item["date"], undone)
    return sorted(rows, key=lambda r: r["date"], reverse=True)


def _new_row(item: dict, kind: tuple[str, str], company: str, role: str, undone: dict) -> dict:
    key = f"app:{item['key']}"
    return {"date": item["date"], "company": company, "role": role, "type": kind[1], "group": kind[0], "status": "applied",
            "channel": PLATFORMS.get(item["owner"], ""), "note": "", "terms": [], "mails": [], "auto": key, "status_auto": "",
            "removed": key in undone, "address": item["address"], "owner": item["owner"], "threads": set()}


# ------------------------------------------------------------------ filed records
_FIELD = re.compile(r"^(id|title|date|kind|topic):[ \t]*(.*)$", re.M)


def read_records(vault: Path) -> list[dict]:
    """Id, title, day, topic and kind of every filed record in the vault; the body is not read."""
    out = []
    for path in sorted((vault / "distillations").rglob("*.md")):
        with path.open(encoding="utf-8", errors="replace") as f:
            head = f.read(1500).split("\n---", 1)[0]
        meta = {k: v.strip().strip('"') for k, v in _FIELD.findall(head)}
        if meta.get("id") and meta.get("title") and re.fullmatch(r"\d{4}-\d\d-\d\d", meta.get("date", "")):
            out.append(record(meta["id"], meta["date"], meta["title"], meta.get("topic", ""), meta.get("kind", "")))
    return out


def record(ident: str, day: str, title: str, topic: str = "", kind: str = "") -> dict:
    return {"key": hashlib.sha256(ident.encode()).hexdigest()[:16], "id": ident, "date": day, "title": title,
            "topic": topic.lower(), "kind": kind.lower()}


_MONTHS = {m: i for i, names in enumerate(("jan ocak", "feb subat", "mar mart", "apr nisan", "may mayis", "jun haziran",
           "jul temmuz", "aug agustos", "sep eylul", "oct ekim", "nov kasim", "dec aralik"), 1) for m in names.split()}
_DAY = r"(?:(\d{4})-(\d\d)-(\d\d)|(\d{1,2}) ([a-z]{3,8})\.?(?: (\d{4}))?)"
_DUE = re.compile(r"(?:\bdeadline(?: is| on)?|\bdue(?: by| on)?|\bson (?:basvuru|gun|tarih)|\bclos(?:e|es|ing)(?: on)?|"
                  r"\bapply by)\s*:?\s*" + _DAY)
_CAREER_TOPICS = {"opportunities", "job-search", "career", "competitions", "internship"}
_OPEN_CALL = _rx(r"application", r"basvuru", r"internship", r"\bstaj", r"thesis", r"\btez\b", r"fellowship", r"scholarship", r"\bburs")
_HOMEWORK = _rx(r"homework", r"\bhw ?\d", r"\bodev", r"\bquiz", r"midterm", r"\bpr #")
_NOT_A_PROGRAM = _rx(r"api key", r"\bvideo\b", r"\bpdf\b")
_FILED = [re.compile(p, re.I) for p in (
    r"^(?P<name>.+?)\s+(?:job |internship )?application (?:was |has been )?(?P<verb>submitted|sent|rejected|declined|accepted|approved)\b",
    r"^(?:\w+ )?applied (?:to|for) (?:the )?(?P<name>.+?)(?: as | for | through | via |[;,:(]|$)",
    r"^submitted (?:the |an? )?application (?:to|for) (?:the )?(?P<name>.+?)(?: as | through | via |[;,:(]|$)",
    r"^submitted (?:the )?(?P<name>.+?) application\b",
    r"^(?P<name>.+?) başvurusu (?P<verb>yapıldı|gönderildi|tamamlandı|reddedildi|kabul edildi)")]
_VERBS = {"rejected": "rejected", "declined": "rejected", "reddedildi": "rejected", "accepted": "offer", "approved": "offer",
          "kabul edildi": "offer"}
_WON = _rx(r"\bwon\b", r"\b(1st|2nd|3rd|first|second|third) place\b", r"\bbirinci(si|lik|ligi)?\b", r"\b[123]\. ?l?ik\b", r"\bkazandi\b")
_STARTED = _rx(r"\bstarted (work|a job|an internship|as (a|an) )", r"\bhired (as|by)\b", r"\bise basladi", r"\bstaja basladi")


def _day_of(groups: tuple, filed: str) -> str | None:
    year, month, day, day2, name, year2 = groups
    try:
        if year:
            return date(int(year), int(month), int(day)).isoformat()
        number = next((i for m, i in _MONTHS.items() if name.startswith(m)), None)
        if not number:
            return None
        found = date(int(year2 or filed[:4]), number, int(day2))
        # "due 3 Jan" filed in December means the next January.
        return (found if year2 or found.isoformat() >= filed else found.replace(year=found.year + 1)).isoformat()
    except ValueError:
        return None


def _headline(title: str) -> str:
    """A record title without the deadline part, so the list shows what the deadline is for."""
    head = re.split(r":\s|;\s|,\s", title)[0]
    head = re.sub(r"\s+\(?(application\s+)?(deadline|due|closes?|son başvuru|son gün)\b.*$", "", head, flags=re.I)
    return _clean(head) or _clean(title[:80])


def _same_matter(a: str, b: str) -> bool:
    return shares(a, b) > 0 or any(p.search(fold(a)) and p.search(fold(b)) for p in (_rx(r"internship", r"\bstaj"), _rx(r"thesis", r"\btez\b")))


def _days_named(entry: dict, filed: str) -> set[str | None]:
    """The day of an entry and the days its note mentions ("hard limit 3 Jan")."""
    notes = fold(f"{entry.get('note_en') or ''} {entry.get('note_tr') or ''}")
    return {entry.get("date"), *(_day_of(m.groups(), filed) for m in re.finditer(_DAY, notes))}


def deadlines(records: list[dict], known: list[dict], rows: list[dict]) -> list[dict]:
    """Deadlines named in filed titles that neither the owner's list nor a sent application already covers."""
    out: list[dict] = []
    for r in sorted(records, key=lambda r: r["date"], reverse=True):
        title = fold(r["title"])
        found = _DUE.search(title)
        day = _day_of(found.groups(), r["date"]) if found else None
        if not day or day < r["date"] or _HOMEWORK.search(title) or not (r["topic"] in _CAREER_TOPICS or _OPEN_CALL.search(title)
                or not _NOT_A_PROGRAM.search(title) and (COMPETITION.search(title) or ACCELERATOR.search(title) or GRANT.search(title))):
            continue
        name = _headline(r["title"])
        taken = [u for u in (*known, *out) if day in _days_named(u, r["date"]) and any(
            _same_matter(name, u.get(k) or "") for k in ("title", "title_en", "title_tr"))]
        sent = [a for a in rows if a["date"] >= r["date"] and a["status"] != "draft" and shares(a["company"], name) >= 2]
        if not taken and not sent:
            out.append({"date": day, "title": name, "auto": f"due:{r['key']}", "record": r["id"]})
    return out


def _file_record(rows: list[dict], filed: dict, undone: dict) -> None:
    """A filed record can add an application that sent no mail, or say how one ended."""
    title = filed["title"]
    m = next((m for p in _FILED if (m := p.search(title))), None)
    folded = fold(title)
    if m is None or VETO.search(folded) or re.search(r"\bnot (yet )?(submitted|sent)\b|\bdraft", folded):
        return
    name = _clean(m["name"])
    program = GRANT.search(folded) or COMPETITION.search(folded) or ACCELERATOR.search(folded) or re.search(r"\bfunding\b|\byc\b", folded)
    if not name or not (program or filed["topic"] in _CAREER_TOPICS or JOB.search(folded)):
        return
    group = "program" if program else "job"
    status = _VERBS.get(fold(m.groupdict().get("verb") or ""), "applied")
    fits = [r for r in rows if r["group"] == group and same_name(r["company"], name)
            and -EARLY_DAYS <= _days(r["date"], filed["date"]) <= (SAME_DAYS if status == "applied" else 365)]
    if fits:
        row = max(fits, key=lambda r: r["date"])
        return _apply(row, status, filed["key"], filed["date"], undone, filed)
    if status != "applied":  # an outcome without a known application is history, not something to track
        return
    kind = next((k for k, p in (("competition", COMPETITION), ("grant", GRANT)) if p.search(folded)), "accelerator") if program else "job"
    key = f"app:{filed['key']}"
    rows.append({"date": filed["date"], "company": name, "role": "", "type": kind, "group": group, "status": "applied",
                 "channel": "", "note": "", "terms": [], "mails": [], "auto": key, "status_auto": "", "removed": key in undone,
                 "record": filed["id"], "address": "", "owner": "", "threads": set()})


def milestones(records: list[dict], known: list[dict]) -> list[dict]:
    """Wins and new jobs filed as events that the path does not list yet."""
    out: list[dict] = []
    for r in sorted(records, key=lambda r: r["date"]):
        title = fold(r["title"])
        lane = "award" if _WON.search(title) else "work" if _STARTED.search(title) else ""
        if r["kind"] != "event" or not lane or re.search(r"\b(prize|odul\w*) (payment|share|tax)|\(try ", title):
            continue
        found = re.search(_DAY, title)
        day = (_day_of(found.groups(), r["date"]) if found else None) or r["date"]
        day = min(day, r["date"])
        name = _clean(re.sub(r"\s*\([^)]*\)\s*$", "", r["title"])[:80]) or _clean(r["title"][:80])
        if not any(_close(p, day) and shares(name, " ".join(str(p.get(k) or "") for k in ("title", "title_en", "title_tr", "org", "org_en"))) >= 2
                   for p in (*known, *out)):
            out.append({"lane": lane, "title": name, "start": day, "auto": f"path:{r['key']}", "record": r["id"]})
    return out


def _close(entry: dict, day: str) -> bool:
    start = str(entry.get("start") or entry.get("end") or "")
    if len(start) < 10:
        return start[:4] == day[:4]
    return abs(_days(start, day)) <= 60


# ------------------------------------------------------------------ which mail needs its full text
def since(ledger: list[dict], today: date) -> str:
    """Mail older than the ledger's first row is history that the owner already sorted."""
    return min((a["date"] for a in ledger), default=(today - timedelta(days=365)).isoformat())


def wanted_mail(vault: Path, mails: list[dict], undone: dict, today: date) -> set[str]:
    """Keys of the mails that belong to an application on the list; a removed row's mail is not wanted."""
    ledger = read_ledger(vault / LEDGER)
    try:
        ignore = [str(t).casefold() for t in json.loads((vault / CAREER).read_text(encoding="utf-8")).get("mail_ignore") or []]
    except FileNotFoundError:
        ignore = []
    first = since(ledger, today)
    rows = build(ledger, [m for m in mails if m["date"] >= first], undone, ignore,
                 [r for r in read_records(vault) if r["date"] >= first])
    return {m["key"] for r in rows if not r.get("removed") for m in r["mails"]}
