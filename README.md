# Defter

Defter is a single-repo personal timeline, local web UI, and curated memory engine for AI agents. Started from ideas and the SQLite timeline layout of [@tunapro1234](https://github.com/tunapro1234)'s [central-finite-vault](https://github.com/tunapro1234/central-finite-vault) — shoutout to my dawg tunapro. An existing agent queries everything through a local, read-only MCP server.

The current integration imports calendar exports, Codex traces and redacted conversation archives. It indexes decisions filed through the maintenance inbox and follows their evidence references. Curated notes without log frontmatter, such as indexes, timelines and topic pages, are indexed by their vault path and cited as `note:<path>`; their date comes from a `date` or `updated` field, otherwise from the file's last git commit when the vault is a git checkout, otherwise from its modification time. The bundled demo uses synthetic data.

## Run the bundled local frontend

From this checkout, run `./defter-site set-password` once and enter a password
of at least 12 characters. Then run `./defter-site serve` and open
`http://localhost:3050`. The server stays in the foreground; Ctrl+C stops it.

The launcher sets the frontend module path automatically. By default it reads
`data/private/processed/cfv.sqlite` and stores password hashes/session state in
`~/brain/state/cfv-site`. Override `CFV_DATA`, `CFV_DB` or `CFV_SITE_STATE` when
using another store. No password is accepted as a command-line argument.
The site opens on the timeline (**Zaman çizgisi**).
Drag the bar at the bottom to move through the whole history. Hatched parts of a
lane lie before that source's first record, so nothing was imported for them.
Zoomed in to about four days or less, hover or click a block to see what followed
within 90 minutes. Weekly calendar entries that run for 4 to 18 weeks appear as
dashed, suggested semester bands. Calendar entries marked free, or from a
calendar you can only read, stay visible but do not count as busy time. An .ics
file does not say which calendars are read-only: list them in `calendars.json`
beside the .ics files, for example `{"Team fixtures": "reader"}`, or save
Google's `calendarList` response there.
Open **Arama** to search WhatsApp messages, AI conversations, notes, and email by
keyword and date. Select a result to see the original indexed record, with the
matching passage highlighted and its source shown. The frontend reads from the
selected local SQLite database.

Open **Todo** at `http://localhost:3050/#todo` for the owner's own list. It works like a
Google Keep checklist: click a line and type, Enter adds an item, Backspace removes an empty
one, items are dragged by their handle, and ticked ones move to a completed section. There is
no save button. The list is one Markdown file, `notes/personal/lists/todo.md` in the vault
selected by `BRAIN_REPO`: each `# ` title starts a list with its own card, and the `- [ ]` items
stand under its `##` headings. Agents may edit it directly. Items can be dragged between lists.

- Every pause in typing writes the file. The commit follows 10 seconds after the last change,
  or after 60 seconds of steady editing.
- A save is refused if the file changed since the page read it. The page then combines both
  versions line by line and saves again. A line reworded on both sides is kept twice.
- An edit the server could not take stays in the browser until it can.

**Notlar** brings together Second Brain Markdown notes and locally imported
Google Keep notes. To refresh Keep from a Takeout export, run
`uv run python -m defter life-unpack <takeout.zip>` and then your local
`defter refresh --life` command with the same life folder and database. The
import keeps text, checklists, labels, and pinned or archived status.

Open **Kariyer** at `http://localhost:3050/#career`. It starts with deadlines and
open applications, then closed ones; the career path and education are the next two
tabs. It reads `applications.csv`, `courses.csv` and `career.json` from
`notes/personal/career/` in the vault selected by `BRAIN_REPO` whenever the tab opens.

The page keeps itself up to date from two sources, with fixed rules in Turkish and
English and no model:

- **Mail in the database.** A confirmation adds an application; an answer moves it
  to in process, rejected or accepted. Newsletters, job alerts and shop, bank or
  ticket mail add nothing. An application with no news for 45 days counts as
  unanswered. Accelerators, grants and competitions form their own group.
- **Records filed under `distillations/`.** They add applications that sent no mail,
  deadlines and path entries.

These rows are worked out on every page load and never written into `applications.csv`,
so a row an agent adds there simply takes over the automatic one. Each is marked
automatic and can be removed or undone; the page stores only that choice, in
`config/career-undone.json` in the data folder, and lists it for restoring.

The database keeps the first 200 characters of a mail, and a verdict often comes later.
`defter mail-sync` therefore also fetches the full text of mail that belongs to an
application, read-only, into `applications.jsonl` next to that account's mail in the
life folder. `--vault` names the vault with `applications.csv` (default `BRAIN_REPO`).
The synthetic demo serves an empty ledger.

Open **Finans** at `http://localhost:3050/#finances`. It keeps two books, one for you and
one for the company, each in its own folder of the vault: `notes/personal/finance/` and
`notes/bilun/finance/`. A book is two files:

- **`finance.json`** lists the money in and out of each month, what comes later and, until
  the company is registered, what it needs to start. An item without an amount is shown as
  missing and never counted as zero.
- **`balances.csv`** has one dated row per balance of an account, card, debt or bill. The
  newest row counts, and a payment turns overdue by itself once its day has passed.

Every item lives in one book. A company cost that you still pay is marked `"paid_by": "me"`
in the company's book and counts in your month as well. Once the company pays for itself,
the mark goes and the two books share nothing. A book that cannot be read says why and
leaves the other one alone. The synthetic demo serves two empty books.

Open **Fitness** at `http://localhost:3050/#fitness` to compare today’s intake with
your targets. Select a date in the month calendar for meal details, and scroll
down for body measurements and blood pressure. It reads `notes/personal/fitness/macros.csv`,
optional `body.csv` (weight and waist), and `macros-targets.json` from the vault
selected by `BRAIN_REPO` (default `~/brain/repo`) whenever the tab opens. Dated totals from earlier journals use the meal breakdown in the adjacent
`macros-history-meals.csv`. A tracked day closes at midnight in Europe/Istanbul or
when its last meal is explicitly marked closed. The synthetic demo serves an empty ledger.

Open **Tansiyon ve nabız** within Fitness for home blood pressure and pulse.
Add `notes/personal/fitness/blood-pressure.csv` within the private vault selected by `BRAIN_REPO`:

```csv
date,time,systolic,diastolic,pulse,arm,posture,note,source
```

Use `YYYY-MM-DD` and optional local `HH:MM`. Systolic and diastolic are required,
pulse is optional, and each numeric reading accepts integers from 1 to 300.
Systolic must exceed diastolic. Multiple readings may share a date or time.
Consecutive readings up to 15 minutes apart on the same date form a session.
Readings without a time appear in their own group for that date. The 7- and 30-day
averages count each reading in those calendar windows through today in
Europe/Istanbul. Pulse averages use only readings that include pulse.
The authenticated `/api/bp` endpoint reads the file when the tab opens.
A missing ledger displays an empty state.

**Gym ilerleme** within Fitness tracks training progress from three optional ledgers in the same
private vault folder, `notes/personal/fitness/`. Each is read when the tab opens, a missing file is
simply skipped, and a malformed row makes the whole section report an error instead of guessing.

```csv
progress.csv         date,photo,comparable,arm_cm,chest_cm,thigh_cm,shoulders_cm,note
lifts.csv            date,lift,weight_kg,reps,note
muscle-estimates.csv from,to,change_kg,low_kg,high_kg,method,basis,note
```

- `progress.csv` has one row per check-in date. `photo` is a plain image file name (`.jpg`, `.jpeg`,
  `.png` or `.webp`), `comparable` is `yes`, `no` or empty, and the tape measures are optional.
  The nearest weight and waist from `body.csv` within seven days are shown beside each check-in.
  Pick two dates to compare photos side by side; one marked `no` shows a warning.
- `lifts.csv` holds the sets worth tracking. The panel shows each lift's first, best and latest
  estimated one-rep max (Epley, best set of each day, sets over 12 reps excluded) with a trend line.
- `muscle-estimates.csv` is for hand-written estimates of lean-mass change. They are always labeled
  as estimates and keep their range, and a range that includes zero shows "Sıfırdan ayırt edilemiyor".
  Nothing is derived from photos automatically, and no estimate is stored as a measurement.

Photos stay out of the vault's git history: they are read from `gym-progress/` inside `BRAIN_ASSETS`
(default `assets/` beside the vault, so `~/brain/assets/gym-progress/`) through the authenticated
`/api/progress/photo?name=` endpoint, which serves only plain image names from that one folder.
The synthetic demo serves empty ledgers and no photos.

Open **People** at `http://localhost:3050/#people` for about 20 people you have been in touch with
lately. Nobody keeps this list: a person can be on it once you have both written to each other
(WhatsApp or e-mail), and messages and filed records of the last 120 days decide the order, newest
and most frequent first. Newsletters, companies and people who only share a group with you are left
out. Each person has a page with a permanent address (`#people/<id>`): last contact and its channel,
and the newest filed records that name them. A first name alone counts as a mention only when nobody
else you talked to in the last year has it. Everything is computed on this machine. The page does
not list promises: the installed local model missed too many and rarely noticed when one was kept.

**Same person?** at the bottom of that page (the old `#mx` address still opens it) reviews which e-mail
and WhatsApp identities belong to the same person. `./defter-site automatch` settles pending suggestions
from exact evidence and prints what it would decide without writing anything; add `--apply`
to record those decisions. A WhatsApp number in that sender's e-mail, or the e-mail address
in that contact's own WhatsApp message, merges the two. A shared sender address (`noreply@`,
`info@`, `bilgi@`, `invitations@`), first names whose surnames don't overlap, or a second
WhatsApp number for someone already linked to one keeps them apart. Everything else, such as
a first name alone, stays for review. Auto decisions show under **Automatic** and **Kept apart
automatically** with the rule and its confidence. Undo them one by one, or a whole run with
`--undo BATCH`. The command never changes a pair that already has a decision, including one
you undid.

Cards show how often the two sides turn up together: shared WhatsApp groups, shared contacts and days
on which both were active. That evidence raises a doubtful name match and puts the cards that would
join the most records first, but it never merges anyone by itself. Near names (a typo, a missing
middle name, a trailing tag such as "İTÜ") are suggested and never merged without a decision.

Every person has a permanent ID (`k` and 12 hex digits), kept with the decisions in
`people.sqlite` next to `decisions.sqlite`, outside the database that `refresh` rebuilds. Back the
two files up together. After a merge the old IDs still open the joined person, and undoing the merge
gives each side its own ID back.

Open **Bağlantılar** at `http://localhost:3050/#connections` for a live overview of
every connected source (email accounts, WhatsApp, second-brain notes, AI archives,
semantic vector coverage, macros, calendar, contacts, and photos).

## Run the demo

Use Python 3.12+, SQLite 3.43+ with FTS5, and uv. From the repository root:

```sh
uv sync --locked
uv run python -m defter load
```

The demo runs CFV's ICS importer, parses the conversation with the second-brain extractor, files a decision through its inbox and consolidator, and builds a CFV database at `data/processed/cfv.sqlite`.

Start Codex with Defter for this session:

```sh
codex -c 'mcp_servers.defter.command="uv"' \
  -c 'mcp_servers.defter.args=["run","--locked","--offline","python","-m","defter","serve"]'
```

Ask “Was the October 30 demo review held as planned, and what did we decide about future demo reviews? Use lookup and cite its references.”

The returned records describe the original plan, the owner's reported rescheduling and the standing Monday decision. Actual attendance is unknown. Ask about the November 6 release review to exercise the calendar-only case.

Any stdio MCP host can launch `uv run --locked --offline python -m defter serve` with this repo as its working directory. The available tools are `recall`, `read`, `delta`, `lookup`, `search`, `when`, `timeline`, `digest`, `people`, `photos` and `week_page`. All are read-only. Photo results and weekly pages require the corresponding CFV imports and generated views.

### Live Google Photos for agents

This optional connection requires Node.js 22+ and Chrome on the same computer as Defter.
You can use your current signed-in Chrome session if remote debugging is enabled and Chrome writes
`DevToolsActivePort` in its user-data directory. Use that directory as the value of `--google-photos-profile`.

To use a dedicated profile, launch Chrome from the repo root on Linux and sign in to Google Photos once.

```sh
mkdir -p -m 700 data/private/chrome-photos
google-chrome --user-data-dir="$PWD/data/private/chrome-photos" \
  --remote-debugging-address=127.0.0.1 --remote-debugging-port=0 https://photos.google.com/
```

Keep Chrome open. For the dedicated profile above, add
`--google-photos-profile /absolute/path/to/data/private/chrome-photos` to your local Defter MCP server's `serve` arguments. A host with image support can try “Search my Google Photos for mountains
and open one result.”

- `search_google_photos` uses Google's desktop search and returns matching labels and private item links.
- `open_google_photo` returns a viewable JPEG of one selected photo to the calling agent.

Search and open share one Chrome connection for the lifetime of the MCP server. Each call opens a temporary
foreground tab and closes it on completion. With Chrome’s built-in debugging approval, a new MCP server
process can trigger a new Chrome prompt. Defter fetches items on demand.
Use the flag only for MCP clients you authorize to receive the selected photos. If Google signs out, sign back in
in that Chrome session.

To run the browser regression test with a local Chrome or Chromium installation, use
`uv run --with playwright --with pillow pytest tests/test_google_photos.py`. The test uses a temporary
profile and synthetic search results.

## Use a private vault

Choose separate paths for personal data. These commands assume an explicitly selected local calendar file and directory of redacted conversation Markdown produced by the imported extractor:

```sh
uv run python -m defter refresh \
  --db data/private/processed/cfv.sqlite \
  --vault data/private/vault \
  --calendar /absolute/path/calendar.ics \
  --archive /absolute/path/redacted-conversations \
  --source-name archive
```

Use `--sessions /absolute/path/codex-traces --source-name laptop` for raw Codex traces in the extractor's supported format. Use `--legacy /absolute/path/legacy` for older conversation exports (Claude web, ChatGPT, Hermes, Cursor) whose YAML frontmatter has a `title` and a `date` or `updated_at`; they are cited as `session:legacy:<path>`. Each source name identifies one capture directory. Reimport the same directory under the same name. Calendar ingestion uses CFV's existing ICS recurrence and timezone handling.

Write a durable entry with the imported maintenance CLI. Replace the example evidence reference with one returned by lookup:

```sh
uv run python -m defter memory --vault data/private/vault add \
  --kind decision --topic reviews --title "Monday review schedule" \
  --context "The owner changed the review schedule." \
  --result "Future reviews are scheduled on Mondays." \
  --evidence session:archive:codex:SESSION_ID
uv run python -m defter memory --vault data/private/vault consolidate
uv run python -m defter refresh \
  --db data/private/processed/cfv.sqlite --vault data/private/vault
```

Pending inbox entries become searchable after consolidation and refresh. Rebuilding selected sources retains the other sources in the database. Failed staged imports leave the published snapshot intact. A deleted supporting record appears in lookup's `missing_references`. A private refreshed database is protected from replacement by the synthetic loader.

Serve that store with `uv run python -m defter serve --db data/private/processed/cfv.sqlite`. The server reads the selected database. The host agent and its model receive the retrieved excerpts.

To review how agents use the server, set `DEFTER_QUERY_LOG` to a file path. Each `recall`, `read`, `delta` or `lookup` call then appends one JSON line with the time, `DEFTER_CLIENT` (a label you set per agent), the arguments, the number of results, the top references, the latency and any error. The log contains the questions asked, so keep it with the private data.

## Ask in plain language

`recall` answers a question in any wording, English or Turkish. It ranks curated notes first, fusing FTS5 keyword matches with bge-m3 passage similarity by reciprocal rank, then conversations by bge-m3 similarity. Dotted and dotless i and Turkish diacritics are folded, and words longer than five letters match by their first five, so suffixed forms still match.

Notes are searched in overlapping windows of 220 words. Conversations are searched in pieces of up to 400 words cut between exchanges, an exchange being one user turn and the replies to it. Short exchanges share a piece; a longer one is cut between paragraphs, and its later pieces repeat the start of its question. Every piece starts with the conversation's title, and the extractor's one-line tool-call summaries are left out. A conversation is ranked by its best piece. Its excerpt comes from that piece, and `offset` gives where the piece starts, so `read` can continue from there. A conversation whose best piece is word for word the same as an earlier result's, such as a second export of one chat, is shown once.

Conversations are ranked by meaning alone because, on 32 reworded and 7 exact-term questions aimed at known chats, adding keyword ranks at any weight made both sets worse. Keyword search over the pieces stands in where meaning is blind: for conversations with pieces not yet embedded, and for all of them when there are no vectors or the embedding server fails.

Passage vectors come from a separate step, so refresh never calls a model:

```sh
uv run python -m defter embed --db data/private/processed/cfv.sqlite
uv run python -m defter recall "When did the review schedule change?" --db data/private/processed/cfv.sqlite
```

`embed` sends passages to an OpenAI-compatible `/v1/embeddings` endpoint: by default a local Ollama at `http://localhost:11434/v1/embeddings` with the `bge-m3` model. Set `DEFTER_EMBED_URL` and `DEFTER_EMBED_MODEL` to change them. The endpoint receives note and conversation text, so keep it local ([Privacy](docs/privacy.md)). Notes go first, then conversations, newest first. `--limit N` stops after N passages and reports how many remain for a later run, which keeps a CPU-only machine's scheduled run short. Vectors are cached in the database by passage text and model. A later run embeds only new or changed passages and removes vectors no passage uses. Appending to a conversation changes only its last pieces, so the rest keep their vectors. Without vectors, or with the endpoint unreachable, recall returns keyword results with `semantic: false` and a `warning`.

Embedding the whole archive is much faster on a GPU. Vectors depend only on passage text, so another machine's database can supply them:

```sh
uv run python -m defter copy-vectors /path/to/gpu-embedded/cfv.sqlite --db data/private/processed/cfv.sqlite
```

This copies the vectors that this database's passages use and lack. Both databases must be refreshed from the same notes and archive content; the files may sit at different paths.

`read` returns a record's full stored text by a reference from recall, lookup or delta, or a note by its vault path such as `topics/bilun`, in windows of up to 50,000 characters. It works when the agent cannot open the server's files, for example over ssh.

`delta` lists records added, changed or removed since an ISO date or time, oldest first, with a cursor to continue or to ask again later. Each refresh compares every record with the previous one, so change times are refresh times. The first refresh has nothing to compare with and marks every record `initial`, dated by a note's last git commit or otherwise the record's own timestamp. The first import of a new source does the same for that source's records, so adding an old export does not list it as new.

```sh
uv run python -m defter delta --since 2026-11-13 --db data/private/processed/cfv.sqlite
uv run python -m defter read topics/harbour --db data/private/processed/cfv.sqlite
```

The distillation, extraction, brain CLI, and context compiler tools live under `defter/tools/`. The distiller writes through the bundled maintenance CLI into the vault selected by `BRAIN_REPO` (default `~/brain/repo`). Its archive and state paths use `BRAIN_ARCHIVE` and `BRAIN_DISTILL_STATE`. Running it requires a configured model backend. Scheduled jobs and model calls are operator actions.

### Checks on the notes

`brain facts` looks for facts that stand in the notes with two different values. Plain code reads the values with the words around them and keeps a short list; the AI (`agy`) only judges that list. Python then holds the answer to a fixed order of trust (official document, the owner's own newer statement, what an agent worked out), edits the source page and makes one commit per correction with both values and the reason. A pair that no source settles is listed as unclear and nothing changes. Dated measurements and changed opinions are left alone. Generated files such as `core/digest.md` are rebuilt from their source, never edited.

```bash
python3 defter/tools/brain/brain.py facts            # dry run: show the candidates, no AI, nothing written
python3 defter/tools/brain/brain.py facts --apply    # judge and correct, at most 5 AI calls
python3 defter/tools/brain/brain.py facts --undo ID  # put the old text back
```

The list is under Brain → Corrections, with an undo button. An undone correction is not made again. The ledger is `checks/facts.json` in the vault; changes are only accepted on the computer that ran the check, because every other copy is overwritten by the sync.

`brain decisions` keeps a short list of the big decisions. Once a month is over, the AI picks at most five of its filed decisions, each with a check date and a line on what would show that it worked. Plain code then looks for later records, commits and mail about the same subject. The verdict is "held", "reversed" or, by default, "no evidence yet"; a verdict that names no later source is dropped, and a decision that a later one replaces is closed on that day with a link to it.

```bash
python3 defter/tools/brain/brain.py decisions          # dry run: show the shortlist, no AI, nothing written
python3 defter/tools/brain/brain.py decisions --apply  # pick, check and write the list, at most 6 AI calls
```

The list is under Brain → Decisions, where a verdict can be corrected or a decision taken off the list; the check never overwrites that. The ledger is `checks/decisions.json` in the vault.

## Verify

```sh
uv run pytest -q
uv run python defter/tools/brain/brain.py selftest
uv run python defter/tools/extract/brain_extract.py --selftest
```

## Project docs

- [Architecture](docs/architecture.md)
- [Project thesis](docs/thesis.md)
- [Second-brain architecture](docs/second-brain-architecture.md)
- [CFV architecture](docs/cfv-architecture.md)
- [Evaluation](docs/evaluation.md)
- [Privacy](docs/privacy.md)
- [Landscape](docs/landscape.md)
- [Source inventory and local adaptations](docs/source-inventory.md)

Keep personal exports, archives, vaults, media, databases, credentials and generated logs outside Git. All committed fixtures are synthetic.
