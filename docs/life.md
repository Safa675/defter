# Personal life sources (WhatsApp, mail, calendar, contacts)

The CFV site draws people, groups, calendar events and a WhatsApp and mail density from these. They are read by
`defter refresh --life DIR` on **the laptop only**. The VPS refresh never gets this folder, the VPS database holds none of
it, and the change log hides `whatsapp` and `email` from `delta`, so agents served from the VPS see none of it.

## The life folder

Default `data/private/life` (outside git, mode 700):

| Path | Content | Where it comes from |
|---|---|---|
| `whatsapp/*.txt`, `*.zip` | one file per chat | WhatsApp > chat menu > More > Export chat > Without media |
| `mail/*.mbox`, `mail/<address>/**/*.eml` | mail exports | Google Takeout > Mail (`.mbox`), or Proton Mail Export Tool (`.eml` + `.metadata.json`) |
| `gmail/accounts`, `gmail/<address>/` | mail, kept current | `defter mail-sync` (Gmail/Google Workspace IMAP or Proton Mail Bridge IMAP); use this or exports, not both |
| `calendar/*.ics` | calendars | Google Takeout > Calendar |
| `contacts/*.vcf` | contacts | Google Takeout > Contacts |
| `me.txt` | optional: your WhatsApp display names and e-mail addresses, one per line | you |
| `strava/`, `youtube-music/`, `linkedin/`, `instagram/` | official exports | see [exports.md](exports.md) |

What is stored: every WhatsApp message (text, and `[medya]` for media), for mail only the headers and a 200-character
snippet, never a whole body, for calendar the events, for contacts name, phone numbers and addresses. Media files and
attachments are not read.

## Steps

1. **Google Takeout** (takeout.google.com): select only Calendar, Mail and Contacts, export once, download the zip.
   `defter life-unpack ~/Downloads/takeout-*.zip` copies just those three kinds into the life folder.
2. **WhatsApp**: export each chat without media and put the files in `whatsapp/`. A chat exported twice (a zip and a
   text file, or an older and a newer export) counts once. Put your own WhatsApp name in `me.txt` so your messages are
   marked; two-person chats work out the other side from the file name.
3. `defter refresh --db data/private/processed/cfv.sqlite --vault ~/second-brain --archive ~/second-brain-archive/conversations
   --source-name archive --legacy ~/second-brain-archive/legacy --life data/private/life`, then reload the site.

## Mail sync, kept current (laptop only)

`defter mail-sync` reads mail over IMAP (Gmail / Google Workspace on `imap.gmail.com:993`, Proton Mail Bridge on
`127.0.0.1:1143` via STARTTLS, or generic `imaps://` / `imap+starttls://` servers) with one password per account in the
system keyring. It opens All Mail read-only and fetches with BODY.PEEK, so nothing is marked as read, and keeps headers,
labels, thread and a 200-character snippet per message, never attachments. Each run fetches only mail newer than the
last. The one exception to the snippet: mail that belongs to a job, accelerator, grant or competition application also
has its full text kept in `gmail/<address>/applications.jsonl`, because verdicts often come after the snippet. `refresh`
does not load that file; only the Career page and this command read it.

1. `sudo apt install libsecret-tools`
2. **Gmail / Google Workspace:** Create an App Password per account (myaccount.google.com/apppasswords) and store it in
   the keyring from your own terminal: `secret-tool store --label "brain mail personal" service brain-mail account personal`
   (and `work`). It prompts for the password, so it never appears on screen, in shell history or in a file.
3. **Proton Mail (paid plan, live hourly sync):** Install and sign into Proton Mail Bridge (`127.0.0.1:1143`), add
   `proton you@protonmail.invalid proton-bridge` to `gmail/accounts`, and store the **Bridge password** with
   `secret-tool store --label "brain mail proton" service brain-mail account proton`.
4. **Proton Mail (free plan, periodic export):** Run Proton's official `proton-mail-export-cli` into
   `data/private/life/mail/you@protonmail.invalid/`; `defter refresh --life` reads the `.eml` + `.metadata.json` files
   directly.
5. `gmail/accounts` lists `<label> <address> [server]` per line; the label matches the keyring entry.
6. The hourly laptop job `ops/laptop/defter-life.sh` in the notes repo runs mail-sync, then refresh and embed.

An App Password opens the whole mailbox, including sending; read-only here is the connector's choice, not a limit of the
credential. Revoke it at the same page if the laptop is lost.

## Moving vectors to the VPS

The laptop database now holds personal data, so never copy it to another machine. Export only the embedding cache:
`defter export-vectors /tmp/vectors.sqlite`, copy that file, then on the VPS `defter copy-vectors /path/vectors.sqlite`.

## Not done yet

- **Whole WhatsApp history from an Android phone.** Per-chat export is the simple route. The full history lives in the
  phone's `msgstore.db.crypt15` backup, which can only be decrypted with the key of an end-to-end encrypted backup
  (WhatsApp > Settings > Chats > Chat backup > End-to-end encrypted backup, choose the 64-digit key and keep it in a
  password manager). There is no importer for the decrypted `msgstore.db` yet; it needs a real file to test against.
- **Photos.** CFV's photo importer reads an iPhone library. An Android folder reader (date and place from the image
  files) is not written.
