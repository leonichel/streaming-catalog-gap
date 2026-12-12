# Streaming Catalog Gap

## Find the films and shows that are invisible from where you are.

A searchable catalogue of what streams where in the world — **30,000 titles
across 139 countries, 3 million availability records** — built to answer the
one question your local streaming search cannot ask:

> *What good thing exists that my country's catalogues never show me?*

Every streaming service runs a different catalogue in every country. A film on
Netflix in Japan may be nowhere in Brazil. Searching locally, you do not see a
gap — you see nothing at all, and you never learn the title existed. Those are
the invisible ones. This finds them, and tells you which country has them.

It also works in reverse for anything you already know about: pick a title,
see every country and service that carries it.

Because the result is a SQLite file rather than a web app, the interface is
whatever you want it to be. A `CLAUDE.md` ships with the repo, so you can point
Claude Code (or any coding agent) at the directory and just ask:

> *"rom-coms in English, 2010 onwards, not available here, sorted by rating"*
> *"which of these series actually get better after season 1?"*
> *"show me the season-by-season curve for Torchwood"*

No filter UI can anticipate those. A database plus an agent can.

> **Personal, non-commercial use only.** You bring your own free TMDB key. See
> [Licensing](#licensing) before you do anything else.

```
$ ./bin/scgap report --min-rating 7.5 --genres Horror Sci-Fi

112 titles unavailable in BR -> out/unavailable_in_BR.csv

by media:
  series               62
  film                 39
  miniseries           11

by genre:
  Horror               62
  Sci-Fi               51
  Mystery              25
  …
```

## Why this exists

A streaming catalogue is not a judgement about quality. It is the residue of
licensing deals — who bought what, for which territory, until when. A film can
be a canonical classic, hold a 8.4 with half a million votes, win everything
it was nominated for, and simply never appear on any service where you live.
Not because it is bad. Because nobody bought the rights for your country.

The damage is that you never find out. A bad recommendation you can reject; a
title you have never heard of cannot even be considered. Entire national
cinemas are invisible this way — Korean, Iranian, Romanian, Indian, Nordic —
not hidden behind a paywall, just absent, with no sign that anything is
missing.

So this exists to widen what you are able to choose from. You run it, and you
end up with a list of films and series that are well-regarded, widely watched
somewhere in the world, and completely outside your field of view. Then it
tells you which country has each one, so the choice of what to do with that is
yours.

In practice that usually means a VPN. Worth knowing plainly: most services'
terms of use do not permit connecting from outside the region you subscribed
in. The data here is public information about what exists where — what you do
with it is your call, and this makes no attempt to help you do it.

## Quickstart

### The lazy way

Send this repo's URL to Claude Code, Codex, Cursor, or any coding agent:

> *"Set this up for me: https://github.com/leonichel/streaming-catalog-gap"*

A `CLAUDE.md` ships with the repo. The agent reads it, clones, walks you
through the one thing it cannot do for you — getting your key — and runs the
collection. Then you just ask it questions.

### Or four steps by hand

**1 · Clone**

```bash
git clone https://github.com/leonichel/streaming-catalog-gap
cd streaming-catalog-gap
```

Nothing to install. Python 3.10+, standard library only, no dependencies.

**2 · Get a free TMDB key** 🔑

Go to **[themoviedb.org/settings/api](https://www.themoviedb.org/settings/api)**
→ *Request an API Key* → **Developer** → fill the form (`localhost` is a fine
URL) → copy the key.

Takes two minutes. Approval is usually instant. Then:

```bash
cp .env.example .env
nano .env          # paste the key after TMDB_API_KEY=
```

Either credential works — the 32-character v3 key or the long v4 token.

**3 · Set your country**

`filters.json` ships with `"home_country": "BR"`. Change it to yours, or the
next step spends forty minutes mapping Brazil's gaps:

```json
{ "home_country": "US", "from_year": 2000, "min_rating": 6.0, "min_votes": 1000 }
```

Titles are fetched in the language of `--language` (default `pt-BR`); set it
to taste.

**4 · Collect**

```bash
./bin/scgap sync       # IMDb dumps, ~240 MB, no key needed
./bin/scgap preview    # how many titles your filter selects — free, no API calls
./bin/scgap setup      # collect everything, write the CSV
```

`preview` before `setup`. It tells you the exact count and how long `setup` will take
before you spend a single request.

```
$ ./bin/scgap preview
30,211 titles match (year >= 2000, rating >= 6.0, votes >= 1000,
                     genres = any, media = all)
estimated first collection: ~40 min, weekly refresh: ~20 min
```

### Then ask

```bash
./bin/scgap report --media tv --min-rating 8 --countries US GB
./bin/scgap seasons "The Office"
```

…or skip the flags entirely and ask your agent in plain language. That is the
point of shipping a database instead of an app.

## Staying current

```bash
./bin/scgap weekly
```

Finds newly eligible titles **and** re-checks availability, then prints what
entered and left. Changes in your home country are marked `<<<` — an `added`
there means the title is leaving your list.

Use `refresh` instead when you want availability updates without
re-downloading the dumps.

```cron
0 9 * * 1  cd ~/streaming-catalog-gap && ./bin/scgap weekly >> out/weekly.log 2>&1
```

## Picking a show to watch

A single aggregate rating hides the shape of a series. `episodes` loads
per-episode IMDb ratings for every collected show, and `seasons` draws the
curve:

```
$ ./bin/scgap episodes      # offline, no API calls, ~305k episodes
$ ./bin/scgap seasons "Game of Thrones"

Game of Thrones (2011)  ·  8 seasons, 73 rated episodes  ·  average 8.63

season  eps   avg  worst  best   curve
     1   10  8.98    8.5   9.6   ███████████████████████████
     …
     4   10  9.26    8.6   9.7   ████████████████████████████
     …
     8    6   6.4     4.0   7.9   █████████

  best season: 4 (9.26)   ·   8.98 ↓ 6.4 over its run (-2.58)
```

The report gains `seasons`, `episodes`, `ep_avg`, `best_season`,
`best_season_avg`, `s1_avg`, `ep_drift` and `ep_climb` columns for shows.

Two different questions, two different numbers:

- **`ep_drift`** — last season minus first. Does it end well?
- **`ep_climb`** — best season minus first. Is it worth pushing past season 1?

They disagree more often than you would think, and the disagreement is the
interesting part. The Office drifts **-0.08** across nine seasons, which reads
as a flat show. It climbs **+0.68**, because season 1 is its third weakest and
season 3 is its peak. Judged on drift you learn nothing; judged on climb you
learn to keep watching.

Sort by `ep_climb` to find slow burns:

```bash
./bin/scgap report --media tv --min-rating 7.5
# then sort the CSV by ep_climb
```

Every CSV starts with a one-line `#` attribution comment; skip it when loading
(`pandas.read_csv(path, comment="#")`, or delete the line in a spreadsheet).

Only episodes of collected shows are stored. The full IMDb dump holds 10M of
them; restricted to shows that pass a real filter it is about 305k, which is
why SQLite remains the right tool here.

## Correcting bad data

Availability data is approximate (see [docs/data-sources.md](docs/data-sources.md)).
When it claims a title is somewhere it is not:

```bash
./bin/scgap flag --media-type movie --tmdb-id 12345 --country US --provider Netflix --note "checked 25 Nov"
./bin/scgap flag --media-type tv --tmdb-id 1396 --country US        # the whole country
```

The flag suppresses that offer from reports without touching the raw data, and
survives every later refresh. It works both ways: flagging a *domestic* offer
puts the title back on your list.

`--media-type` is required because TMDB numbers films and shows separately:
film 1396 and show 1396 are different titles, and the `tmdb_id` and
`media_type` columns of the report tell you which one you have.

## Filters

`filters.json` holds the defaults; any flag overrides them.

| field | meaning |
|---|---|
| `home_country` | ISO code you stream from |
| `from_year` | earliest release year |
| `min_rating` / `min_votes` | IMDb cutoffs |
| `genres` | IMDb genre names; empty means all |
| `media` | `all`, `film`, or `tv` (series + miniseries) |
| `stale_days` | how old a check must be before `weekly` redoes it |

There is an asymmetry worth internalising: **tightening is free, loosening is
not.** Narrowing the filter is a local query over data you already have.
Widening it means collecting again. Collect generously once.

```bash
./bin/streaming-catalog-gap report --min-rating 7.5 --min-votes 10000   # instant, no API calls
./bin/streaming-catalog-gap report --countries US GB                     # only where you have a VPN exit
./bin/streaming-catalog-gap report --media tv                            # series and miniseries only
```

## Commands

| command | |
|---|---|
| `sync` | download and load the IMDb dumps |
| `preview` | count what a filter selects, without collecting |
| `setup` | first run: sync + resolve + collect + report |
| `weekly` | new titles + availability changes + changelog |
| `refresh` | availability only, no dump download |
| `report` | rebuild the CSV from local data |
| `changes --days 30` | what entered or left catalogues |
| `episodes` | load per-episode ratings (no TMDB calls) |
| `seasons <title>` | season-by-season rating curve for one show |
| `flag` | record a divergence you confirmed by hand |
| `status` | database counts |

## Output

`out/unavailable_in_<country>.csv`, one row per title:

| column | |
|---|---|
| `kind` | `film`, `series`, or `miniseries` |
| `media_type` | `movie` or `tv` — TMDB's namespace for the id |
| `title`, `title_local` | IMDb title and the localised TMDB one |
| `year`, `genres`, `runtime_min`, `language` | |
| `imdb_rating`, `imdb_votes` | |
| `home_status` | `unavailable` or `rent/buy only` |
| `country_count` | how many countries stream it |
| `top_services` | the five most common services |
| `where_to_watch` | `US: Netflix, Hulu; GB: Prime Video` |
| `last_checked`, `tmdb_id`, `imdb_url` | |

## Documentation

- [docs/data-sources.md](docs/data-sources.md) — where the data comes from, what
  it costs, how accurate it is, and the attribution the licences require
- [docs/methodology.md](docs/methodology.md) — how the default cutoffs were
  chosen, with the distributions behind them
- [docs/schema.md](docs/schema.md) — database tables and the collection pipeline

## Tests

```bash
python3 -m unittest discover -s tests
```

68 tests over a synthetic catalogue. No API key, no network. Four suites:
`test_report.py` for the gap query and overrides, `test_cli.py` for the
command surface, `test_collect.py` for the write path, `test_migrate.py` for
schema upgrades against a legacy fixture.

Several of these exist because mutation testing found the guards they cover
could be deleted with the whole suite still green.

Five of them cover one specific hazard: TMDB numbers films and shows in
separate sequences, so movie 1396 and tv 1396 are different titles. Every key
in the schema carries `media_type` to keep them apart.

## What is not collected

Episode-level *availability*, because it does not exist: streaming catalogues
are published per show. Episode *ratings* are collected — see above. Excluded
entirely: TV movies
(`tvMovie`), direct-to-video releases, shorts and video games.

Audio and subtitle tracks are not exposed by TMDB either, so whether something
carries Portuguese subtitles remains a manual check.

## Licensing

Read this before running anything.

**Bring your own key.** No credentials ship with this repo. Register at
[themoviedb.org/settings/api](https://www.themoviedb.org/settings/api), pick
the free Developer plan, and put the key in your own `.env`.

**Non-commercial only.** All three data sources are free for personal,
non-commercial use and nothing more:

| source | terms |
|---|---|
| TMDB API | free for non-commercial use; commercial use needs a paid licence |
| JustWatch (availability, via TMDB) | attribution mandatory when displaying |
| IMDb datasets | personal and non-commercial use only |

Monetising something built on this, running ads against it, or training a
model on the data all cross that line and require licences this project does
not grant you.

**Never redistribute the collected database.** `data/` and `out/` are
gitignored for this reason. Holding the data locally for your own use is fine;
publishing it is not yours to do. If you fork this, keep those ignores.

**The MIT licence covers the code only.** It grants you nothing with respect
to the data the code fetches.

Required notices, reproduced verbatim as each source asks:

<a href="https://www.themoviedb.org/"><img src="docs/tmdb-logo.svg" alt="TMDB" height="12"></a>

> This product uses TMDB and the TMDB APIs but is not endorsed, certified, or otherwise approved by TMDB.

> Information courtesy of IMDb (https://www.imdb.com). Used with permission.

Availability data within TMDB is licensed from JustWatch and must be
attributed to them wherever it is displayed. Reports written by this tool
carry all three notices in their first line.

## Support

None. This is a personal project published as-is. Issues and pull requests may
go unanswered indefinitely. Fork it and make it yours.
