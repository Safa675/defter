# Official export files (Strava, YouTube Music, LinkedIn, Instagram)

Each source has a folder in the life folder (`data/private/life/`). Drop the downloaded zip there, or its unpacked
files, then run `defter refresh --life data/private/life` as for the other [life sources](life.md). Running it again
never duplicates anything. Keep older exports in the folder: what an import holds is what the files there hold.

A file with a layout the importer does not know is refused: the reason is printed and shown on the Connections card,
the source keeps its earlier records, and the rest of the refresh goes on.

None of these formats has a published specification. They were taken from public parsers and help pages and tested
on made-up files only, so the first real export may still be refused.

## Strava

1. On strava.com set the language to **English (US)**. Column names and dates follow the account language.
2. Settings > My Account > Download your account > **Get Started** > **Request download**. The zip arrives by mail,
   which can take a few hours.
3. Put the zip in `data/private/life/strava/`.

Only `activities.csv` is read. Route files are never opened, so no GPS track is stored. Calories are Strava's own
estimate and are labelled so.

The import also writes `notes/personal/fitness/activities.csv` in the vault named by `BRAIN_REPO` (else the vault of
the refresh), one row per activity, keyed by the Strava id in `source`. Your `note` text, extra columns and rows you
add by hand are kept. Fitness > Body & Gym lists the last 7 or 30 days; Nutrition shows activity beside intake and
the net of intake − maintenance − activity. If your maintenance figure already includes training, that net counts
the training twice.

## YouTube Music

1. At takeout.google.com choose **Deselect all**, then only **YouTube and YouTube Music**. Under its data types keep
   only **history**, and under multiple formats set history to **JSON**.
2. `defter life-unpack <takeout.zip>` copies the watch history into `data/private/life/youtube-music/`. Or put
   `watch-history.json` / `watch-history.html` there yourself.

Only entries filed under YouTube Music are imported, as `play` events with a track each. Takeout gives the start time
only, so there is no play duration and no album, and skips cannot be told from full listens. Repeats of one track
within 60 seconds count once. Titles must be worded in English or Turkish. Plays show on the timeline's music lane, and
the `digest` tool returns a period's most played tracks. Some large JSON exports have been reported cut short; if the
count looks low, export HTML as well and put both in the folder (the same play is counted once).

## LinkedIn

1. On a computer: Me > Settings & Privacy > Data privacy > **Download your data** (formerly "Get a copy of your
   data"). Choose the larger archive, or at least **Messages** and **Connections**, then **Request archive**. The
   link comes by mail within 24 hours and works for 72 hours.
2. Put the zip in `data/private/life/linkedin/`.
3. If the import says it cannot tell which profile is yours, add your profile address
   (`https://www.linkedin.com/in/…`) or your name as LinkedIn shows it to `me.txt`.

`messages.csv` gives the messages (drafts and spam left out), `Connections.csv` one dated connection per person. New
people get the alias `linkedin:<profile slug>`.

Since 2026-12-20 LinkedIn's connections export holds only name, profile address and connection date: no e-mail,
company or position ([LinkedIn help](https://www.linkedin.com/help/linkedin/answer/a1339364)). Those three are read
from an older export when one is in the folder, so keep it there.

## Instagram

1. Instagram > Settings > Accounts Center > Your information and permissions > **Export your information** > Create
   export > Export to device. Choose only **Messages**, the date range **All time**, and the format **JSON**, not HTML.
   The file is offered for 4 days ([Instagram help](https://help.instagram.com/181231772500920)).
2. Put the zip (every part, if there are several) in `data/private/life/instagram/`.
3. If the import cannot tell which participant is you, add your Instagram display name to `me.txt`.

Direct messages are read from the inbox, requests, archived and hidden folders. Whether Meta's export holds vanish mode,
unsent and end-to-end encrypted messages was not verified. The export carries no usernames: a new person's
alias is `instagram:<handle>`, taken from the chat folder's name. Watch and saved history are not imported.

LinkedIn, Instagram and YouTube Music records stay in the laptop database like WhatsApp and mail: they are never
listed by `delta`, and a VPS refresh never gets the life folder. Workouts are kept out of `delta` too.
