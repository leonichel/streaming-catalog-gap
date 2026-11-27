# Streaming Catalog Gap — notes for Claude

Personal catalogue of films and shows that are **not** on any subscription
streaming service in the configured home country, and which countries do have
them. Home country, year range and rating cutoffs live in `filters.json`.

Write code, docs and commit messages in English regardless of the language the
conversation is in.

## Start here

```bash
cd <repo>
./bin/scgap status        # what the database holds right now
```

`bin/streaming-catalog-gap` runs from the checkout; there is no install step and no
third-party dependency. Python 3 standard library only.

The TMDB key is read from `.env` if present (gitignored). `TMDB_API_KEY` in
the environment takes precedence.

## What it answers

Only one question, and the inverse of a normal streaming search: **what good
thing is missing here, and where does it live.** Titles that already stream in
the home country are deliberately excluded by design: JustWatch already
answers that question directly.

Everything after collection is a local SQL query. Report flags never hit the
API, so re-filtering is free and instant:

```bash
./bin/scgap report --media tv --min-rating 8 --countries US GB
./bin/scgap report --genres Comedy Romance --all-genres --original-language en
./bin/scgap seasons "The Office"
```

## Rules that matter

**Tightening is free, loosening is not.** Narrowing a filter queries data you
already hold. Widening it means collecting again. Defaults were chosen
generously for this reason — see `docs/methodology.md` for the distributions.

**Episodes carry no availability.** Streaming catalogues are published per
show. The episode table exists only to judge whether a missing show is worth
chasing, and which season is the good one.

**`ep_drift` and `ep_climb` answer different questions.** Drift is last season
minus first (does it end well). Climb is best season minus first (is it worth
pushing past season 1). The Office drifts -0.08 and climbs +0.68; using drift
alone you would skip it.

**TMDB numbers films and shows separately.** Movie 1396 and tv 1396 are
different titles. Every key carries `media_type`. Five tests guard this.

**The TMDB change feed does not carry providers.** It was measured and
rejected; see `docs/data-sources.md`. Do not rebuild refresh around it.

## Keeping it current

```bash
./bin/scgap weekly        # new titles + availability changes + changelog
```

Incremental by design: re-downloads IMDb dumps only when older than
`stale_days`, resolves only unmapped ids, collects only unseen titles. Roughly
20 minutes. Run it in the background and monitor the log — it is too long for
a foreground call.

When the data claims a title is somewhere it is not:

```bash
./bin/scgap flag --tmdb-id 12345 --country US --provider Netflix
```

Flags survive refreshes and apply both ways — flagging a Brazilian offer puts
a title back on the list.

## Before committing

```bash
python3 -m unittest discover -s tests    # 68 tests, no API key, no network
```

## Never commit

`data/` and `out/` are gitignored and must stay that way. The collected
database is licensed data from TMDB, JustWatch and IMDb — it is fine to hold
locally for personal use, and not fine to redistribute.
