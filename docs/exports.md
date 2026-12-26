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
